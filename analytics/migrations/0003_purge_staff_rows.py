"""Staff traffic is no longer recorded (analytics.recording.tracking_off), so the
rows recorded before that rule are removed: every visitor linked to a staff
account (its page views and events go with it), and any page view or event
recorded while a staff account was signed in."""

from django.db import migrations


def forward(apps, schema_editor):
    Visitor = apps.get_model("analytics", "Visitor")
    PageView = apps.get_model("analytics", "PageView")
    Event = apps.get_model("analytics", "Event")
    PageView.objects.filter(user__is_staff=True).delete()
    Event.objects.filter(user__is_staff=True).delete()
    Visitor.objects.filter(user__is_staff=True).delete()


class Migration(migrations.Migration):
    dependencies = [("analytics", "0002_excluded_network")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
