from django.contrib import admin

from .models import Collection, CollectionFilm, Film, Lens


@admin.register(Lens)
class LensAdmin(admin.ModelAdmin):
    list_display = ("name", "slug")
    prepopulated_fields = {"slug": ("name",)}
    search_fields = ("name",)


@admin.register(Collection)
class CollectionAdmin(admin.ModelAdmin):
    list_display = ("name", "lens", "slug")
    list_filter = ("lens",)
    prepopulated_fields = {"slug": ("name",)}
    search_fields = ("name",)


@admin.register(Film)
class FilmAdmin(admin.ModelAdmin):
    list_display = ("title", "release_date", "tmdb_id", "tmdb_synced_at")
    search_fields = ("title", "tmdb_id")
    date_hierarchy = "release_date"


@admin.register(CollectionFilm)
class CollectionFilmAdmin(admin.ModelAdmin):
    list_display = ("film", "collection")
    list_filter = ("collection__lens",)
    search_fields = ("film__title", "collection__name")
    autocomplete_fields = ("collection", "film")
