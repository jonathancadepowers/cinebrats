from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from analytics.models import Event, PageView, Visitor
from ops.models import Log

KEEP_DAYS = 400


class Command(BaseCommand):
    help = (
        "Delete page views and events older than 400 days, and visitors that "
        "have none left, no member, and were last seen before then. Safe to "
        "run any number of times."
    )

    def handle(self, *args, **options):
        cutoff = timezone.now() - timedelta(days=KEEP_DAYS)
        views, _ = PageView.objects.filter(at__lt=cutoff).delete()
        events, _ = Event.objects.filter(at__lt=cutoff).delete()
        empty = Visitor.objects.filter(
            last_seen_at__lt=cutoff,
            user__isnull=True,
            page_views__isnull=True,
            events__isnull=True,
        ).values("pk")
        visitors, _ = Visitor.objects.filter(pk__in=empty).delete()
        message = (
            f"PRUNED_PAGE_VIEWS={views} PRUNED_EVENTS={events} "
            f"PRUNED_VISITORS={visitors}"
        )
        Log.objects.create(source="prune_analytics", result="success", message=message)
        self.stdout.write(message)
