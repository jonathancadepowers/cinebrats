from django.contrib import admin

from .models import Event, ExcludedNetwork, PageView, Visitor


class _ReadOnly(admin.ModelAdmin):
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Visitor)
class VisitorAdmin(_ReadOnly):
    list_display = (
        "vid",
        "first_seen_at",
        "last_seen_at",
        "first_referrer",
        "first_landing",
        "first_campaign",
        "first_device",
        "first_country",
        "user",
        "is_bot",
    )
    list_filter = ("is_bot", "first_device")
    search_fields = ("vid",)
    raw_id_fields = ("user",)


@admin.register(PageView)
class PageViewAdmin(_ReadOnly):
    list_display = (
        "at",
        "path",
        "status",
        "campaign",
        "referrer_host",
        "device",
        "is_bot",
    )
    list_filter = ("is_bot", "status", "device")
    search_fields = ("visitor__vid", "path")
    raw_id_fields = ("visitor", "user")


@admin.register(Event)
class EventAdmin(_ReadOnly):
    list_display = ("at", "name", "path", "is_bot")
    list_filter = ("is_bot", "name")
    search_fields = ("visitor__vid", "name")
    raw_id_fields = ("visitor", "user")


@admin.register(ExcludedNetwork)
class ExcludedNetworkAdmin(admin.ModelAdmin):
    list_display = ("label", "added_by", "added_at")
    readonly_fields = ("network_hash", "added_by", "added_at")
