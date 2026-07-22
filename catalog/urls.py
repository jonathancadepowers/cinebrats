from django.urls import path

from . import views

urlpatterns = [
    path("", views.SettingsOverview.as_view(), name="settings_overview"),
    path("lenses/add/", views.LensCreate.as_view(), name="lens_add"),
    path("lenses/<int:pk>/edit/", views.LensUpdate.as_view(), name="lens_edit"),
    path("lenses/<int:pk>/delete/", views.LensDelete.as_view(), name="lens_delete"),
    path("collections/add/", views.CollectionCreate.as_view(), name="collection_add"),
    path(
        "collections/<int:pk>/edit/",
        views.CollectionUpdate.as_view(),
        name="collection_edit",
    ),
    path(
        "collections/<int:pk>/delete/",
        views.CollectionDelete.as_view(),
        name="collection_delete",
    ),
]
