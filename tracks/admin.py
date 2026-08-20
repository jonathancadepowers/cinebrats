from django.contrib import admin

from .models import Track, TrackFilm


class TrackFilmInline(admin.TabularInline):
    model = TrackFilm
    extra = 0
    autocomplete_fields = ("film",)


@admin.register(Track)
class TrackAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "is_ranked", "is_public", "created_at")
    list_filter = ("is_ranked", "is_public")
    search_fields = ("title", "user__email")
    autocomplete_fields = ("user",)
    inlines = [TrackFilmInline]


@admin.register(TrackFilm)
class TrackFilmAdmin(admin.ModelAdmin):
    list_display = ("track", "film", "position")
    search_fields = ("track__title", "film__title")
    autocomplete_fields = ("track", "film")
