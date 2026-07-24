from django.urls import path

from . import views

app_name = "campaigns"

urlpatterns = [
    path("panel/", views.campaign_panel, name="panel"),
    path("search/", views.campaign_search, name="search"),
    path("create/", views.campaign_create, name="create"),
    path("vote/", views.campaign_vote, name="vote"),
    path("unvote/", views.campaign_unvote, name="unvote"),
    path("notifications/", views.campaign_notifications, name="notifications"),
    path(
        "notifications/<int:pk>/ack/",
        views.campaign_notification_ack,
        name="notification_ack",
    ),
]
