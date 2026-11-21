"""The periodic-checker rule (analytics.bots.periodic_visitor) flags uptime
monitors as they arrive; this applies the same rule once to the rows stored
before it existed. Four or more signed-out, one-page visitors from one network
landing on the same page inside any three-hour window are flagged as bots,
with their page views. The constants are copied here, not imported, so the
migration says what it did whatever the rule becomes later."""

from collections import defaultdict
from datetime import timedelta

from django.db import migrations
from django.db.models import Count

MIN_VISITORS = 4
WINDOW = timedelta(hours=3)


def _clustered(times):
    """The indices of ``times`` (sorted) that sit in some window holding at
    least MIN_VISITORS of them."""
    hit = set()
    start = 0
    for end in range(len(times)):
        while times[end] - times[start] >= WINDOW:
            start += 1
        if end - start + 1 >= MIN_VISITORS:
            hit.update(range(start, end + 1))
    return hit


def forward(apps, schema_editor):
    Visitor = apps.get_model("analytics", "Visitor")
    PageView = apps.get_model("analytics", "PageView")
    rows = (
        Visitor.objects.filter(is_bot=False, user__isnull=True)
        .exclude(network_hash="")
        .annotate(n=Count("page_views"))
        .filter(n=1)
        .values_list("pk", "network_hash", "first_landing", "first_seen_at")
    )
    groups = defaultdict(list)
    for pk, net, landing, seen in rows:
        groups[(net, landing)].append((seen, pk))
    flag = []
    for members in groups.values():
        if len(members) < MIN_VISITORS:
            continue
        members.sort()
        for i in _clustered([seen for seen, _ in members]):
            flag.append(members[i][1])
    if flag:
        Visitor.objects.filter(pk__in=flag).update(is_bot=True)
        PageView.objects.filter(visitor_id__in=flag).update(is_bot=True)


class Migration(migrations.Migration):
    dependencies = [("analytics", "0003_purge_staff_rows")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
