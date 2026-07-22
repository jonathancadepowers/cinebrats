from django.contrib import admin

from .models import (
    CanonVersion,
    ScoreEvent,
    ScoreEventItem,
    ScoringWeightsVersion,
    UserScore,
)


@admin.register(ScoringWeightsVersion)
class ScoringWeightsVersionAdmin(admin.ModelAdmin):
    list_display = (
        "effective_at",
        "base_z",
        "movement_weight",
        "list_weight",
        "spine_premium",
        "note",
    )
    readonly_fields = ("created_at",)
    ordering = ("-effective_at",)


@admin.register(CanonVersion)
class CanonVersionAdmin(admin.ModelAdmin):
    list_display = ("version", "updated_at")
    readonly_fields = ("version", "updated_at")


@admin.register(UserScore)
class UserScoreAdmin(admin.ModelAdmin):
    list_display = ("user", "total_score", "updated_at")
    search_fields = ("user__email",)
    readonly_fields = ("updated_at",)


class ScoreEventItemInline(admin.TabularInline):
    model = ScoreEventItem
    extra = 0
    raw_id_fields = ("user",)
    readonly_fields = ("user", "points_delta", "total_after", "created_at")


@admin.register(ScoreEvent)
class ScoreEventAdmin(admin.ModelAdmin):
    list_display = ("created_at", "kind", "actor", "film", "collection")
    list_filter = ("kind",)
    search_fields = ("actor__email", "film__title", "collection__name")
    raw_id_fields = ("actor", "film", "collection", "weights_version")
    date_hierarchy = "created_at"
    inlines = (ScoreEventItemInline,)


@admin.register(ScoreEventItem)
class ScoreEventItemAdmin(admin.ModelAdmin):
    list_display = ("user", "event", "points_delta", "total_after", "created_at")
    list_filter = ("event__kind",)
    search_fields = ("user__email",)
    raw_id_fields = ("event", "user")
