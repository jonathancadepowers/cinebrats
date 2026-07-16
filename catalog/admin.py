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
    list_display = ("title", "director", "country", "release_date", "tmdb_id", "tmdb_synced_at")
    list_filter = ("country",)
    search_fields = ("title", "alternate_title", "director", "country", "tmdb_id")
    date_hierarchy = "release_date"


@admin.register(CollectionFilm)
class CollectionFilmAdmin(admin.ModelAdmin):
    list_display = ("film", "collection", "is_honorable_mention")
    list_filter = ("is_honorable_mention", "collection__lens")
    search_fields = ("film__title", "collection__name")
    autocomplete_fields = ("collection", "film")
