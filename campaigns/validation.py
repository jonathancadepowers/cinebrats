"""AI validation for add/replace campaigns — a basic sanity check ("does this film
plausibly belong in this collection?") run on a background thread, mirroring the
collection-build pipeline. Reuses ``ai.Orchestration`` + ``ai.integrations`` so the
run and its LLM exchange are auditable in the admin.

Outcomes:
  ACCEPTED  → open voting (snapshot threshold + deadline) + notify the proposer.
  REJECTED  → VALIDATION_REJECTED + notify the proposer with the reason.
  failure   → the campaign stays VALIDATING (retriable by the reaper) and staff are
              alerted via ops.InfraNotification; the Orchestration is marked FAILED.
"""

import re
import threading

from django.db import close_old_connections, connection, transaction
from django.utils import timezone

from .models import Campaign, CampaignNotification
from .services import open_voting

_DECISION_RE = re.compile(r"\[\[\s*DECISION:\s*(ACCEPTED|REJECTED)\s*\]\]", re.I)
_MAX_TOKENS = 1024
_TIMEOUT = 120


def _fill(body, campaign):
    film_bits = (
        f"{campaign.new_film_title} ({campaign.new_film_year or 'n/a'})\n"
        f"Overview: {campaign.new_film_overview or 'n/a'}"
    )
    return (
        body.replace("{{COLLECTION_NAME}}", campaign.collection.name)
        .replace("{{LENS_NAME}}", campaign.collection.lens.name)
        .replace("{{COLLECTION_DEFINITION}}", campaign.collection.description or "")
        .replace("{{FILM_TITLE}}", campaign.new_film_title or "")
        .replace("{{FILM_YEAR}}", str(campaign.new_film_year or ""))
        .replace("{{FILM_OVERVIEW}}", campaign.new_film_overview or "")
        .replace("{{PROPOSED_FILM}}", film_bits)
    )


def _notify_validation_failure(campaign_pk, exc):
    try:
        from ops.models import InfraNotification

        InfraNotification.push(
            title=f"Campaign validation failed (#{campaign_pk})",
            message=f"{type(exc).__name__}: {exc}",
            source="campaign_validation",
            related_pk=campaign_pk,
        )
    except Exception:  # noqa: S110 — best-effort telemetry; never mask the failure
        pass


def run_validation(campaign_pk):
    """Synchronous core: create/reuse the Orchestration, ask the model, and apply
    the decision. Raises on any failure (caller decides whether to alert/retry)."""
    from ai.integrations import call_and_log
    from ai.models import Orchestration, Prompt

    campaign = Campaign.objects.select_related("collection", "collection__lens").get(
        pk=campaign_pk
    )
    if campaign.status != Campaign.Status.VALIDATING:
        return  # already resolved (e.g. by a prior run)

    prompt = Prompt.objects.get(name="campaign_validation")
    llm = prompt.primary_llm
    if llm is None:
        raise RuntimeError("campaign_validation prompt has no primary LLM set.")

    orch = campaign.orchestration or Orchestration.objects.create(
        kind=Orchestration.Kind.CAMPAIGN_VALIDATION,
        lens=campaign.collection.lens,
        description=f"Campaign #{campaign.pk}: {campaign.get_type_display()} "
        f"“{campaign.new_film_title}” / {campaign.collection.name}",
        status=Orchestration.Status.VALIDATING,
    )
    if campaign.orchestration_id != orch.pk:
        campaign.orchestration = orch
        campaign.save(update_fields=["orchestration", "updated_at"])

    text, _meta = call_and_log(
        orch,
        llm,
        _fill(prompt.body, campaign),
        max_tokens=_MAX_TOKENS,
        timeout=_TIMEOUT,
    )
    match = _DECISION_RE.search(text or "")
    accepted = bool(match) and match.group(1).upper() == "ACCEPTED"
    reason = _DECISION_RE.sub("", text or "").strip()[:2000]

    with transaction.atomic():
        c = Campaign.objects.select_for_update().get(pk=campaign_pk)
        if c.status != Campaign.Status.VALIDATING:
            return
        c.validation_reason = reason
        c.validated_at = timezone.now()
        if accepted:
            c.validation_decision = Campaign.ValidationDecision.ACCEPTED
            c.save(
                update_fields=[
                    "validation_decision",
                    "validation_reason",
                    "validated_at",
                    "updated_at",
                ]
            )
            open_voting(c)
            kind = CampaignNotification.Kind.VALIDATION_ACCEPTED
        else:
            c.validation_decision = Campaign.ValidationDecision.REJECTED
            c.status = Campaign.Status.VALIDATION_REJECTED
            c.save(
                update_fields=[
                    "validation_decision",
                    "validation_reason",
                    "validated_at",
                    "status",
                    "updated_at",
                ]
            )
            kind = CampaignNotification.Kind.VALIDATION_REJECTED
        CampaignNotification.objects.get_or_create(
            user_id=c.proposer_id, campaign=c, kind=kind
        )
        from . import tracking

        tracking.on_validation_result(c, accepted=accepted)  # feed event
        orch.status = (
            Orchestration.Status.COMPLETED
            if accepted
            else Orchestration.Status.REJECTED
        )
        orch.save(update_fields=["status", "updated_at"])


def _run_validation(campaign_pk):
    """Thread body: run validation; on failure alert staff and mark the run FAILED,
    leaving the campaign in VALIDATING for the reaper to retry."""
    close_old_connections()
    try:
        run_validation(campaign_pk)
    except Exception as exc:
        _notify_validation_failure(campaign_pk, exc)
        try:
            from ai.models import Orchestration

            campaign = Campaign.objects.get(pk=campaign_pk)
            if campaign.orchestration_id:
                Orchestration.objects.filter(pk=campaign.orchestration_id).update(
                    status=Orchestration.Status.FAILED,
                    error=f"{type(exc).__name__}: {exc}",
                )
        except Exception:  # noqa: S110 — cleanup is best-effort
            pass
    finally:
        connection.close()


def start_validation_async(campaign):
    """Spawn the validation on a background daemon thread once the current
    transaction commits (so the campaign row is durably visible to the thread)."""

    def _spawn():
        threading.Thread(
            target=_run_validation, args=(campaign.pk,), daemon=True
        ).start()

    transaction.on_commit(_spawn)
