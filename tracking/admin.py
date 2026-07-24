from django.contrib import admin

from .models import TrackerEvent


@admin.register(TrackerEvent)
class TrackerEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "user", "source", "message", "url")
    list_filter = ("source",)
    search_fields = ("user__email", "message", "subject_type")
    date_hierarchy = "created_at"
    readonly_fields = ("created_at",)
