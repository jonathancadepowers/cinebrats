from django.contrib import admin

from .models import (
    Collection,
    CollectionFilm,
    Film,
    HeroImage,
    Lens,
    WatchGuide,
    WatchGuideDecline,
)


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
    list_display = (
        "title",
        "director",
        "country",
        "release_date",
        "tmdb_id",
        "tmdb_synced_at",
    )
    list_filter = ("country",)
    search_fields = ("title", "alternate_title", "director", "country", "tmdb_id")
    date_hierarchy = "release_date"


@admin.register(CollectionFilm)
class CollectionFilmAdmin(admin.ModelAdmin):
    list_display = ("film", "collection")
    list_filter = ("collection__lens",)
    search_fields = ("film__title", "collection__name")
    autocomplete_fields = ("collection", "film")


@admin.register(HeroImage)
class HeroImageAdmin(admin.ModelAdmin):
    list_display = ("__str__", "is_active", "focus", "created_at")
    list_filter = ("is_active",)
    search_fields = ("credit", "alt")


@admin.register(WatchGuide)
class WatchGuideAdmin(admin.ModelAdmin):
    list_display = ("film", "written_by", "updated_at")
    search_fields = ("film__title",)
    autocomplete_fields = ("film",)
    readonly_fields = ("created_at", "updated_at")


@admin.register(WatchGuideDecline)
class WatchGuideDeclineAdmin(admin.ModelAdmin):
    list_display = ("film", "declined_at", "reason")
    search_fields = ("film__title",)
    autocomplete_fields = ("film",)
