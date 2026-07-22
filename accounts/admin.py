from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Goal, ProfileAnswer, ProfileQuestion, User, UserFilm


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    # Email-keyed user (no username): rework the default UserAdmin accordingly.
    list_display = ("email", "first_name", "last_name", "onboarding_state", "is_staff")
    list_filter = (
        "is_staff",
        "is_superuser",
        "is_active",
        "groups",
        "onboarding_state",
    )
    search_fields = ("email", "first_name", "last_name")
    ordering = ("email",)
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name")}),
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
    list_display = ("user", "film", "rating")
    list_filter = ("rating",)
    search_fields = ("user__email", "film__title")
    autocomplete_fields = ("user", "film")


@admin.register(Goal)
class GoalAdmin(admin.ModelAdmin):
    list_display = ("user", "collection")
    list_filter = ("collection__lens",)
    search_fields = ("user__email", "collection__name")
    autocomplete_fields = ("user", "collection")


@admin.register(ProfileQuestion)
class ProfileQuestionAdmin(admin.ModelAdmin):
    list_display = ("question", "type")
    list_filter = ("type",)
    search_fields = ("question",)


@admin.register(ProfileAnswer)
class ProfileAnswerAdmin(admin.ModelAdmin):
    list_display = ("user", "question", "answer_text", "answer_tmdb_id")
    list_filter = ("question", "question__type")
    search_fields = ("user__email", "question__question", "answer_text")
    autocomplete_fields = ("user", "question")
