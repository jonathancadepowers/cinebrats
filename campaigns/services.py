"""Campaign service layer — the state transitions that do real work.

The only heavy one is :func:`enact`, which applies a passed campaign's change to
the canon **through** ``scoring.mutations`` (the single write path), so scores,
the ledger, and the cache all stay consistent. The lighter transitions (withdraw,
expire) are plain status flips and live in the views.

Concurrency/background hardening (row-lock + on_commit spawn + retry) lands with
the auto-enactment path in a later phase; this version guards on status only and
is called synchronously (the admin "Enact" button).
"""

import threading
from datetime import timedelta

from django.db import close_old_connections, connection, transaction
from django.utils import timezone

from .models import Campaign, CampaignNotification, CampaignType


class EnactmentError(Exception):
    """Raised when a campaign can't be enacted (wrong state or missing data)."""


def open_voting(campaign):
    """Move a campaign into VOTING and start its clock: snapshot the required-vote
    threshold and set the deadline from the configured window (so a later settings
    change never moves the goalposts on an in-flight campaign). Used by the create
    view for a remove (no validation) and by the validation job on accept."""
    from ops.models import Setting

    try:
        votes_required = int(Setting.get("campaign_votes_required", "10") or 10)
    except ValueError:
        votes_required = 10
    try:
        window_days = int(Setting.get("campaign_voting_window_days", "90") or 90)
    except ValueError:
        window_days = 90
    now = timezone.now()
    campaign.status = Campaign.Status.VOTING
    campaign.voting_opened_at = now
    campaign.voting_deadline = now + timedelta(days=window_days)
    campaign.votes_required = votes_required
    campaign.save(
        update_fields=[
            "status",
            "voting_opened_at",
            "voting_deadline",
            "votes_required",
            "updated_at",
        ]
    )
    return campaign


def _refuse_short(film):
    """The canon holds features only. A campaign for a short is refused when
    it is made; this is the same rule at the last moment, with a message an
    editor can act on rather than a refusal from deep in the save."""
    if film.is_short:
        raise EnactmentError(
            f"“{film.title}” runs {film.runtime} minutes. The canon holds "
            "feature films only."
        )


def enact(campaign, actor=None):
    """Apply a PASSED campaign's change to its collection and mark it ENACTED.

    Idempotent and convergent: ``add_membership``/``remove_membership`` are no-ops
    if the target state already holds, so re-running (or an admin having edited the
    same film) simply lands the intended end state.

    - **Add/Replace:** resolve the TMDB film (``update_or_create`` by tmdb_id → the
      **same PK** as any prior copy, preserving ratings), rejoin it to the canon
      (clear ``orphaned_via_campaign`` on a re-add), add the membership through the
      scoring service (a ``MEMBERSHIP_ADDED`` event + fan-out lands on affected
      users' Timelines), and decorate the membership as campaign-added.
    - **Remove/Replace:** if the removal orphans the film, flag it
      ``orphaned_via_campaign`` **first** so the single ``MEMBERSHIP_REMOVED``
      fan-out captures the full score drop (√membership **and** base_z). The film is
      **never deleted** — its ``UserFilm`` ratings survive and its PK stays stable.
    """
    if campaign.status != Campaign.Status.PASSED:
        raise EnactmentError("Only a passed campaign can be enacted.")

    # Resolve the TMDB film BEFORE opening the transaction — it's a network call
    # and shouldn't hold a DB transaction open. ``created`` powers the failure
    # cleanup below.
    new_film, created = None, False
    if campaign.type in (CampaignType.ADD, CampaignType.REPLACE):
        if not campaign.new_film_tmdb_id:
            raise EnactmentError("This campaign has no TMDB film to add.")
        from catalog.tmdb import sync_film

        new_film, created = sync_film(campaign.new_film_tmdb_id)
        _refuse_short(new_film)

    if (
        campaign.type in (CampaignType.REMOVE, CampaignType.REPLACE)
        and not campaign.remove_film_id
    ):
        raise EnactmentError("This campaign has no film to remove.")

    try:
        with transaction.atomic():
            from catalog.models import CollectionFilm
            from scoring.mutations import add_membership, remove_membership

            # Row-lock + re-check under the lock: if a concurrent thread (or the
            # cron, or the admin button) already enacted this campaign, no-op.
            campaign = Campaign.objects.select_for_update().get(pk=campaign.pk)
            if campaign.status != Campaign.Status.PASSED:
                return campaign

            collection = campaign.collection

            if new_film is not None:
                # A re-add of a previously-orphaned film rejoins the canon: clear
                # the flag BEFORE add_membership so its fan-out restores full value.
                if new_film.orphaned_via_campaign:
                    new_film.orphaned_via_campaign = False
                    new_film.save(update_fields=["orphaned_via_campaign"])
                add_membership(collection, new_film, actor=actor)
                CollectionFilm.objects.filter(
                    collection=collection, film=new_film
                ).update(added_via_campaign=True, added_via_campaign_ref=campaign.pk)
                campaign.new_film = new_film

            if campaign.type in (CampaignType.REMOVE, CampaignType.REPLACE):
                film = campaign.remove_film
                # If this collection is the film's only membership, the removal
                # orphans it — flag first so the fan-out captures the full drop.
                if film.memberships.count() == 1:
                    film.orphaned_via_campaign = True
                    film.save(update_fields=["orphaned_via_campaign"])
                remove_membership(collection, film, actor=actor)

            campaign.status = Campaign.Status.ENACTED
            campaign.save(update_fields=["status", "new_film", "updated_at"])

            # Notify the proposer + every current voter that it was approved (a
            # sticky toast). unique(user,campaign,kind) dedupes if enact re-runs.
            recipients = {campaign.proposer_id} | set(
                campaign.votes.values_list("user_id", flat=True)
            )
            CampaignNotification.objects.bulk_create(
                [
                    CampaignNotification(
                        user_id=uid,
                        campaign=campaign,
                        kind=CampaignNotification.Kind.APPROVED,
                    )
                    for uid in recipients
                ],
                ignore_conflicts=True,
            )
            from . import tracking

            tracking.on_enacted(campaign)  # feed: proposer + voters
    except Exception:
        # C2: if we created a brand-new film this run but failed to attach it, flag
        # it so it never surfaces as an unflagged orphan (never delete — a later
        # retry reuses the same PK and clears the flag when the add succeeds).
        if created and new_film is not None and not new_film.memberships.exists():
            type(new_film).objects.filter(pk=new_film.pk).update(
                orphaned_via_campaign=True
            )
        raise

    return campaign


def _notify_enact_failure(campaign_pk, exc):
    """Surface a failed enactment to staff via the ops infra feed. Best-effort."""
    try:
        from ops.models import InfraNotification

        InfraNotification.push(
            title=f"Campaign enactment failed (#{campaign_pk})",
            message=f"{type(exc).__name__}: {exc}",
            source="campaign_enact",
            related_pk=campaign_pk,
        )
    except Exception:  # noqa: S110 — telemetry is best-effort; never mask the failure
        pass


def _run_enact(campaign_pk):
    """Thread body: enact one campaign. A failure leaves it PASSED (the txn rolled
    back) for the cron/admin to retry, and is surfaced to staff."""
    close_old_connections()
    try:
        campaign = Campaign.objects.get(pk=campaign_pk)
        enact(campaign)
    except Exception as exc:  # never let a background thread crash unreported
        _notify_enact_failure(campaign_pk, exc)
    finally:
        connection.close()


def enact_campaign_async(campaign):
    """Enact in a background daemon thread once the current transaction commits, so
    the networked/scoring work is off the vote request (mirrors the AI pipeline)."""

    def _spawn():
        threading.Thread(target=_run_enact, args=(campaign.pk,), daemon=True).start()

    transaction.on_commit(_spawn)
