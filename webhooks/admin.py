from django.contrib import admin

from .models import Webhook


@admin.register(Webhook)
class WebhookAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "user",
        "url",
        "enabled",
        "last_status",
        "failure_count",
        "last_delivered_at",
    )
    list_filter = ("enabled",)
    search_fields = ("url", "user__email")
    readonly_fields = (
        "secret",
        "created_at",
        "last_status",
        "last_error",
        "last_delivered_at",
        "failure_count",
    )
