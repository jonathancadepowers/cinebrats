from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import Goal, User, UserFilm


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    pass


@admin.register(UserFilm)
class UserFilmAdmin(admin.ModelAdmin):
    list_display = ("user", "film", "quality_rating", "rewatchability_rating")
    list_filter = ("quality_rating", "rewatchability_rating")
    search_fields = ("user__username", "film__title")
    autocomplete_fields = ("user", "film")


@admin.register(Goal)
class GoalAdmin(admin.ModelAdmin):
    list_display = ("user", "collection")
    list_filter = ("collection__lens",)
    search_fields = ("user__username", "collection__name")
    autocomplete_fields = ("user", "collection")
