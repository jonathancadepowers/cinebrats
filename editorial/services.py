"""Read-side helpers for the public Editorial Voting panel on /community."""

from django.db.models import Count, Q

from catalog.models import Lens

from .models import PANEL_LENS_SLUGS, Poll, Vote


def voting_panel(user):
    """Everything the panel needs. The ballot comes from the **current open
    Poll**: its nominations grouped into the three Lens sections (+ per-poll vote
    counts), which this member has backed this round, the month label, and the
    past (closed) rounds with their winners for the "View Past Results" modal. A
    member gets one vote per Lens type per poll. Counts are public; who voted is
    never exposed here."""
    poll = Poll.current()

    voted_nom_ids, voted_type_slugs, sections = set(), set(), []
    if poll is not None:
        my_votes = list(
            Vote.objects.filter(user=user, poll=poll).select_related("type")
        )
        voted_nom_ids = {v.nomination_id for v in my_votes}
        voted_type_slugs = {v.type.slug for v in my_votes}

        noms = list(
            poll.nominations.filter(type__slug__in=PANEL_LENS_SLUGS)
            .select_related("type")
            .annotate(nvotes=Count("votes", filter=Q(votes__poll=poll)))
            .order_by("-nvotes", "name")
        )
        by_lens = {}
        for n in noms:
            by_lens.setdefault(n.type.slug, []).append(n)
        lenses = {ln.slug: ln for ln in Lens.objects.filter(slug__in=PANEL_LENS_SLUGS)}
        sections = [
            {
                "lens": lenses[slug],
                "noms": by_lens.get(slug, []),
                "voted_here": slug in voted_type_slugs,
            }
            for slug in PANEL_LENS_SLUGS
            if slug in lenses
        ]

    # Past rounds (closed polls) + their per-Lens winners, for the results modal.
    past_polls = [
        {"label": p.label, "results": p.results()}
        for p in Poll.objects.filter(status=Poll.Status.CLOSED).order_by("-month")
    ]
    # Only surface a past round that actually has a winner to show.
    past_polls = [p for p in past_polls if p["results"]]

    return {
        "sections": sections,
        "voted_nom_ids": voted_nom_ids,
        "any_open": bool(sections) and any(s["noms"] for s in sections),
        "voting_month": poll.label if poll else "",
        "past_polls": past_polls,
        "has_past_results": bool(past_polls),
    }
