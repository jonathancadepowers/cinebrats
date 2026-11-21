from django.urls import path

from . import analytics_views, views

app_name = "siteadmin"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("config-health/", views.config_health, name="config_health"),
    path("links/", views.links_list, name="links_list"),
    path("cookies/", views.cookies_page, name="cookies"),
    path("cookies/exclude/", views.cookies_exclude, name="cookies_exclude"),
    path("cookies/enable/", views.cookies_enable, name="cookies_enable"),
    path(
        "analytics/visitors/",
        analytics_views.analytics_visitors,
        name="analytics_visitors",
    ),
    path(
        "analytics/funnel/", analytics_views.analytics_funnel, name="analytics_funnel"
    ),
    path(
        "analytics/cohorts/",
        analytics_views.analytics_cohorts,
        name="analytics_cohorts",
    ),
    path(
        "analytics/member/<int:pk>/",
        analytics_views.analytics_member,
        name="analytics_member",
    ),
    path(
        "analytics/visitor/<str:vid>/",
        analytics_views.analytics_visitor,
        name="analytics_visitor",
    ),
    # Umami's session list, kept (unlinked) until Umami is removed.
    path("analytics/umami/", views.analytics_visitors, name="analytics_umami"),
    path(
        "analytics/visitors/data/",
        views.analytics_visitors_data,
        name="analytics_visitors_data",
    ),
    path(
        "analytics/visitors/<uuid:session_id>/activity/",
        views.analytics_session_activity,
        name="analytics_session_activity",
    ),
    path("users/", views.users_list, name="users_list"),
    path(
        "users/<int:pk>/toggle-active/",
        views.user_toggle_active,
        name="user_toggle_active",
    ),
    path("users/<int:pk>/delete/", views.user_delete, name="user_delete"),
    path(
        "taste-questions/",
        views.taste_questions_list,
        name="taste_questions_list",
    ),
    path(
        "taste-questions/new/",
        views.taste_question_form,
        name="taste_question_create",
    ),
    path(
        "taste-questions/<int:pk>/",
        views.taste_question_form,
        name="taste_question_edit",
    ),
    path(
        "taste-questions/<int:pk>/delete/",
        views.taste_question_delete,
        name="taste_question_delete",
    ),
    path("lenses/", views.lenses_list, name="lenses_list"),
    path("lenses/new/", views.lens_form, name="lens_create"),
    path("lenses/<int:pk>/", views.lens_form, name="lens_edit"),
    path("lenses/<int:pk>/delete/", views.lens_delete, name="lens_delete"),
    path("collections/", views.collections_list, name="collections_list"),
    path("collections/new/", views.collection_new, name="collection_create"),
    path(
        "collections/manual/ingest/",
        views.collection_manual_ingest,
        name="collection_manual_ingest",
    ),
    path(
        "collections/build/<int:pk>/", views.collection_build, name="collection_build"
    ),
    path(
        "collections/build/<int:pk>/status/",
        views.collection_build_status,
        name="collection_build_status",
    ),
    path(
        "collections/build/<int:pk>/kill/",
        views.collection_build_kill,
        name="collection_build_kill",
    ),
    path("collections/<int:pk>/", views.collection_form, name="collection_edit"),
    path(
        "collections/<int:pk>/delete/",
        views.collection_delete,
        name="collection_delete",
    ),
    path("films/", views.films_list, name="films_list"),
    path("films/add/", views.film_add, name="film_add"),
    path("films/sync/", views.film_sync, name="film_sync"),
    path("films/<int:pk>/refresh/", views.film_refresh, name="film_refresh"),
    path("films/<int:pk>/delete/", views.film_delete, name="film_delete"),
    path(
        "films/<int:pk>/collections/", views.film_collections, name="film_collections"
    ),
    path(
        "films/<int:pk>/collections/add/",
        views.film_collection_add,
        name="film_collection_add",
    ),
    path(
        "films/<int:pk>/collections/remove/",
        views.film_collection_remove,
        name="film_collection_remove",
    ),
    path("llms/", views.llms_list, name="llms_list"),
    path("llms/new/", views.llm_form, name="llm_create"),
    path("llms/<int:pk>/", views.llm_form, name="llm_edit"),
    path("llms/<int:pk>/test/", views.llm_test, name="llm_test"),
    path("llms/<int:pk>/delete/", views.llm_delete, name="llm_delete"),
    path("prompts/", views.prompts_list, name="prompts_list"),
    path("prompts/new/", views.prompt_form, name="prompt_create"),
    path("prompts/<int:pk>/", views.prompt_form, name="prompt_edit"),
    path("prompts/<int:pk>/delete/", views.prompt_delete, name="prompt_delete"),
    path("exchanges/", views.exchanges_list, name="exchanges_list"),
    path("exchanges/<int:pk>/", views.exchange_detail, name="exchange_detail"),
    path("scoring/", views.scoring_weights, name="scoring_weights"),
    path("jobs/", views.jobs_list, name="jobs_list"),
    path("jobs/<str:name>/run/", views.job_run, name="job_run"),
    path("settings/", views.settings_list, name="settings_list"),
    path("settings/new/", views.setting_form, name="setting_create"),
    path("settings/<int:pk>/", views.setting_form, name="setting_edit"),
    path("settings/<int:pk>/delete/", views.setting_delete, name="setting_delete"),
    path("banners/", views.hero_images_list, name="hero_images_list"),
    path("banners/new/", views.hero_image_form, name="hero_image_create"),
    path("banners/<int:pk>/", views.hero_image_form, name="hero_image_edit"),
    path("banners/<int:pk>/delete/", views.hero_image_delete, name="hero_image_delete"),
    path("guide/", views.faqs_list, name="faqs_list"),
    path("guide/new/", views.faq_form, name="faq_create"),
    path("guide/<int:pk>/", views.faq_form, name="faq_edit"),
    path("guide/<int:pk>/delete/", views.faq_delete, name="faq_delete"),
    # Editorial voting — nominations (reusable candidates) + monthly polls
    path("nominations/", views.nominations_list, name="nominations_list"),
    path("nominations/new/", views.nomination_form, name="nomination_create"),
    path("nominations/<int:pk>/", views.nomination_form, name="nomination_edit"),
    path(
        "nominations/<int:pk>/votes/", views.nomination_votes, name="nomination_votes"
    ),
    path(
        "nominations/<int:pk>/delete/",
        views.nomination_delete,
        name="nomination_delete",
    ),
    path("polls/new/", views.poll_form, name="poll_create"),
    path("polls/<int:pk>/", views.poll_form, name="poll_edit"),
    path("polls/<int:pk>/toggle/", views.poll_toggle, name="poll_toggle"),
    path("polls/<int:pk>/results/", views.poll_results, name="poll_results"),
    path("polls/<int:pk>/delete/", views.poll_delete, name="poll_delete"),
    # Infra notifications (operational alerts, e.g. failed AI jobs)
    path("infra/", views.infra_notifications, name="infra_notifications"),
    path(
        "infra/<int:pk>/toggle/",
        views.infra_notification_toggle,
        name="infra_notification_toggle",
    ),
    # Campaigns (community collection-change requests)
    path("campaigns/", views.campaigns_list, name="campaigns_list"),
    path("campaigns/<int:pk>/", views.campaign_detail, name="campaign_detail"),
    path("campaigns/<int:pk>/enact/", views.campaign_enact, name="campaign_enact"),
    path(
        "campaigns/<int:pk>/withdraw/",
        views.campaign_withdraw,
        name="campaign_withdraw",
    ),
    path("campaigns/<int:pk>/expire/", views.campaign_expire, name="campaign_expire"),
    path("campaigns/<int:pk>/delete/", views.campaign_delete, name="campaign_delete"),
    # Campaign reasons (the justification catalog)
    path(
        "campaign-reasons/",
        views.campaign_reasons_list,
        name="campaign_reasons_list",
    ),
    path(
        "campaign-reasons/new/",
        views.campaign_reason_form,
        name="campaign_reason_create",
    ),
    path(
        "campaign-reasons/reorder/",
        views.campaign_reason_reorder,
        name="campaign_reason_reorder",
    ),
    path(
        "campaign-reasons/<int:pk>/",
        views.campaign_reason_form,
        name="campaign_reason_edit",
    ),
    path(
        "campaign-reasons/<int:pk>/toggle/",
        views.campaign_reason_toggle,
        name="campaign_reason_toggle",
    ),
    path(
        "campaign-reasons/<int:pk>/delete/",
        views.campaign_reason_delete,
        name="campaign_reason_delete",
    ),
    # Auteur sources (Substack research) — entered from the Collections list
    path(
        "auteur-sources/<int:pk>/",
        views.auteur_sources_detail,
        name="auteur_sources_detail",
    ),
    path(
        "auteur-sources/<int:pk>/find/",
        views.auteur_sources_find,
        name="auteur_sources_find",
    ),
    path(
        "auteur-sources/<int:pk>/status/",
        views.auteur_sources_status,
        name="auteur_sources_status",
    ),
    path(
        "auteur-sources/<int:pk>/add/",
        views.auteur_source_add,
        name="auteur_source_add",
    ),
    path(
        "auteur-source/<int:pk>/action/",
        views.auteur_source_action,
        name="auteur_source_action",
    ),
    # Step 2 — build the article
    path(
        "auteur-sources/<int:pk>/article/generate/",
        views.auteur_article_generate,
        name="auteur_article_generate",
    ),
    path(
        "auteur-sources/<int:pk>/article/status/",
        views.auteur_article_status,
        name="auteur_article_status",
    ),
    path(
        "auteur-sources/<int:pk>/article/save/",
        views.auteur_article_save,
        name="auteur_article_save",
    ),
]
