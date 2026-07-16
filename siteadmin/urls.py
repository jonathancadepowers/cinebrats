from django.urls import path

from . import views

app_name = "siteadmin"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("users/", views.users_list, name="users_list"),
    path("users/<int:pk>/toggle-active/", views.user_toggle_active, name="user_toggle_active"),
    path("users/<int:pk>/delete/", views.user_delete, name="user_delete"),

    path("lenses/", views.lenses_list, name="lenses_list"),
    path("lenses/new/", views.lens_form, name="lens_create"),
    path("lenses/<int:pk>/", views.lens_form, name="lens_edit"),
    path("lenses/<int:pk>/delete/", views.lens_delete, name="lens_delete"),

    path("collections/", views.collections_list, name="collections_list"),
    path("collections/new/", views.collection_form, name="collection_create"),
    path("collections/<int:pk>/", views.collection_form, name="collection_edit"),
    path("collections/<int:pk>/delete/", views.collection_delete, name="collection_delete"),

    path("films/", views.films_list, name="films_list"),
    path("films/add/", views.film_add, name="film_add"),
    path("films/sync/", views.film_sync, name="film_sync"),
    path("films/<int:pk>/refresh/", views.film_refresh, name="film_refresh"),
    path("films/<int:pk>/delete/", views.film_delete, name="film_delete"),
    path("films/<int:pk>/collections/", views.film_collections, name="film_collections"),
    path("films/<int:pk>/collections/add/", views.film_collection_add, name="film_collection_add"),
    path("films/<int:pk>/collections/remove/", views.film_collection_remove, name="film_collection_remove"),
]
