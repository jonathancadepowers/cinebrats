from django.urls import path

from . import views

app_name = "tracks"

urlpatterns = [
    path("search/", views.film_search, name="film_search"),
    path("for-film/<int:film_id>/", views.tracks_for_film, name="tracks_for_film"),
    path("create/", views.track_create, name="track_create"),
    # Not under a slug: this reorders the whole list, not one track.
    path("reorder/", views.tracks_reorder, name="tracks_reorder"),
    path("<slug:slug>/", views.track_detail, name="track_detail"),
    path("<slug:slug>/save/", views.track_save, name="track_save"),
    path("<slug:slug>/delete/", views.track_delete, name="track_delete"),
    path("<slug:slug>/films/add/", views.film_add, name="film_add"),
    path("<slug:slug>/films/remove/", views.film_remove, name="film_remove"),
    path("<slug:slug>/films/move/", views.film_move, name="film_move"),
    path("<slug:slug>/films/reorder/", views.film_reorder, name="film_reorder"),
    path("<slug:slug>/films/check/", views.film_check, name="film_check"),
    path("<slug:slug>/films/note/", views.film_note, name="film_note"),
]
