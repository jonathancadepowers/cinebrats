from django.contrib import admin

from .models import Faq, InfraNotification, Log, Setting


@admin.register(InfraNotification)
class InfraNotificationAdmin(admin.ModelAdmin):
    list_display = ("created_at", "level", "source", "title", "status")
    list_filter = ("status", "level", "source")
    search_fields = ("title", "message")
    readonly_fields = ("created_at",)


@admin.register(Setting)
class SettingAdmin(admin.ModelAdmin):
    list_display = ("key", "updated_at")
    search_fields = ("key", "value")
    readonly_fields = ("updated_at",)


@admin.register(Log)
class LogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "source", "result", "message")
    list_filter = ("source", "result")
    search_fields = ("source", "message")
    readonly_fields = ("created_at",)


@admin.register(Faq)
class FaqAdmin(admin.ModelAdmin):
    list_display = ("question", "order")
    list_editable = ("order",)
    search_fields = ("question", "answer")
