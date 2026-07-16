from django.contrib import admin

from .models import UserScore


@admin.register(UserScore)
class UserScoreAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "total_score",
        "film_points",
        "bonus_points",
        "films_count",
        "collections_completed",
        "updated_at",
    )
    search_fields = ("user__email",)
    readonly_fields = ("updated_at",)
