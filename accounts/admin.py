from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import (
    Goal,
    LetterboxdConnection,
    LetterboxdImport,
    MagicLinkToken,
    Moment,
    PendingLetterboxdImport,
    SyncNotice,
    TasteAnswer,
    TasteQuestion,
    User,
    UserFilm,
)


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    # Email-keyed user (no username): rework the default UserAdmin accordingly.
    list_display = ("email", "profile_slug", "onboarding_state", "is_staff")
    list_filter = (
        "is_staff",
        "is_superuser",
        "is_active",
        "groups",
        "onboarding_state",
    )
    search_fields = ("email", "profile_slug")
    ordering = ("email",)
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            "Profile",
            {
                "fields": (
                    "profile_slug",
                    "profile_header",
                    "goals_enabled",
                    "onboarding_state",
                    "fav_films",
                )
            },
        ),
        (
            "About Me",
            {
                "fields": (
                    "birth_year",
                    "country",
                    "region",
                    "twitter_handle",
                    "letterboxd_username",
                    "imdb_id",
                    "website_url",
                )
            },
        ),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
        ("Important dates", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",), "fields": ("email", "password1", "password2")}),
    )


@admin.register(UserFilm)
class UserFilmAdmin(admin.ModelAdmin):
    list_display = ("user", "film", "rating", "watch_date", "log_date")
    list_filter = ("rating", "watch_date")
    list_editable = ("watch_date",)
    search_fields = ("user__email", "film__title")
    autocomplete_fields = ("user", "film")


@admin.register(LetterboxdImport)
class LetterboxdImportAdmin(admin.ModelAdmin):
    list_display = ("user", "status", "created_at", "processed", "total", "imported")
    list_filter = ("status",)
    search_fields = ("user__email",)
    autocomplete_fields = ("user",)


@admin.register(PendingLetterboxdImport)
class PendingLetterboxdImportAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "film_count",
        "list_count",
        "claimed_by",
        "claimed_at",
    )
    list_filter = (("claimed_by", admin.EmptyFieldListFilter),)
    search_fields = ("claimed_by__email", "token")
    autocomplete_fields = ("claimed_by",)
    readonly_fields = ("token", "created_at", "claimed_at", "import_row")


@admin.register(LetterboxdConnection)
class LetterboxdConnectionAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "username",
        "status",
        "last_synced_at",
        "films_synced",
        "not_found_runs",
    )
    list_filter = ("status",)
    search_fields = ("username", "user__email")
    raw_id_fields = ("user",)


@admin.register(SyncNotice)
class SyncNoticeAdmin(admin.ModelAdmin):
    list_display = ("user", "films", "points", "created_at", "acknowledged_at")
    raw_id_fields = ("user",)


@admin.register(Goal)
class GoalAdmin(admin.ModelAdmin):
    list_display = ("user", "collection")
    list_filter = ("collection__lens",)
    search_fields = ("user__email", "collection__name")
    autocomplete_fields = ("user", "collection")


@admin.register(TasteQuestion)
class TasteQuestionAdmin(admin.ModelAdmin):
    list_display = ("question", "type", "is_active")
    list_filter = ("type", "is_active")
    search_fields = ("question",)
    list_editable = ("is_active",)


@admin.register(TasteAnswer)
class TasteAnswerAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "question",
        "position",
        "answer_tmdb_id",
        "answer_person_tmdb_id",
    )
    list_filter = ("question", "question__type")
    search_fields = ("user__email", "question__question")
    autocomplete_fields = ("user", "question")


@admin.register(Moment)
class MomentAdmin(admin.ModelAdmin):
    list_display = ("user", "title", "youtube_id", "position")
    search_fields = ("user__email", "title", "youtube_id")
    autocomplete_fields = ("user",)


@admin.register(MagicLinkToken)
class MagicLinkTokenAdmin(admin.ModelAdmin):
    # Read-only audit view of passwordless sign-in links. The raw token is never
    # stored (only its hash), so nothing here can be replayed into a live link.
    list_display = ("email", "created_at", "used_at", "is_expired", "next_url")
    list_filter = ("created_at", "used_at")
    search_fields = ("email",)
    readonly_fields = (
        "email",
        "token_hash",
        "next_url",
        "guest_payload",
        "created_at",
        "used_at",
    )

    @admin.display(boolean=True, description="Expired")
    def is_expired(self, obj):
        return obj.is_expired

    def has_add_permission(self, request):
        return False
