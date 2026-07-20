from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Goal, User, UserFilm


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    # Email-keyed user (no username): rework the default UserAdmin accordingly.
    list_display = ("email", "first_name", "last_name", "onboarding_state", "is_staff")
    list_filter = ("is_staff", "is_superuser", "is_active", "groups", "onboarding_state")
    search_fields = ("email", "first_name", "last_name")
    ordering = ("email",)
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name")}),
        ("Profile", {"fields": (
            "profile_slug", "profile_header", "goals_enabled", "onboarding_state",
            "fav_films", "cinematic_aesthetic",
        )}),
        ("Permissions", {"fields": (
            "is_active", "is_staff", "is_superuser", "groups", "user_permissions",
        )}),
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
