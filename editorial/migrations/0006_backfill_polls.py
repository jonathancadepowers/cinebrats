"""Wrap the existing free-standing votes/nominations into monthly Polls.

For every month that has votes, create a Poll (the current UTC month OPEN, all
earlier ones CLOSED), attach the nominations voted that month, and point each
Vote at its month's poll. The current OPEN poll's live ballot is seeded with
today's OPEN nominations (the old votability rule). Idempotent-ish (get_or_create
+ M2M add); a no-op with no data on a fresh install (it still creates an empty
OPEN poll for the current month so voting has a round to attach to).
"""

from datetime import timezone as dt_timezone

from django.db import migrations
from django.utils import timezone


def backfill(apps, schema_editor):
    Poll = apps.get_model("editorial", "Poll")
    Vote = apps.get_model("editorial", "Vote")
    Nomination = apps.get_model("editorial", "Nomination")

    cur_month = timezone.now().astimezone(dt_timezone.utc).date().replace(day=1)
    open_ids = list(
        Nomination.objects.filter(status="open").values_list("id", flat=True)
    )

    months = set(Vote.objects.values_list("month_start", flat=True).distinct())
    # Stand up a current OPEN round only when there's live content for it (votes
    # this month, or open nominations to seed the ballot) — a truly empty install
    # gets no poll until an admin creates one.
    if open_ids or cur_month in months:
        months.add(cur_month)

    polls = {}
    for m in months:
        poll, _ = Poll.objects.get_or_create(
            month=m, defaults={"status": "open" if m == cur_month else "closed"}
        )
        polls[m] = poll

    # At most one OPEN poll — the current month; everything earlier is a past round.
    if cur_month in polls:
        Poll.objects.exclude(month=cur_month).update(status="closed")
        Poll.objects.filter(month=cur_month).update(status="open")
    else:
        Poll.objects.update(status="closed")

    # Attach each vote's nomination to its month's poll and point the vote at it.
    for v in Vote.objects.select_related("nomination").all():
        poll = polls[v.month_start]
        poll.nominations.add(v.nomination_id)
        if v.poll_id != poll.id:
            v.poll = poll
            v.save(update_fields=["poll"])

    # Seed the live ballot with today's OPEN nominations.
    if cur_month in polls:
        for nid in open_ids:
            polls[cur_month].nominations.add(nid)


def unbackfill(apps, schema_editor):
    Poll = apps.get_model("editorial", "Poll")
    Vote = apps.get_model("editorial", "Vote")
    Vote.objects.update(poll=None)
    Poll.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("editorial", "0005_add_poll")]

    operations = [migrations.RunPython(backfill, unbackfill)]
