"""
URL configuration for cinebrats project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path, re_path
from django.views.generic import RedirectView, TemplateView

from accounts.letterboxd_views import (
    letterboxd_guest_connect,
    letterboxd_landing,
    letterboxd_notice_ack,
    letterboxd_welcome_status,
)
from accounts.magiclink import magic_link_request, magic_link_verify
from accounts.mail_views import email_resubscribe, email_unsubscribe
from accounts.onboarding import (
    onboarding,
    onboarding_letterboxd_discard,
    onboarding_letterboxd_stash,
    onboarding_movie_search,
    onboarding_pair,
    onboarding_person_search,
    onboarding_pick_meta,
)
from accounts.views import (
    account_settings,
    activity_log_group,
    activity_watched_group,
    ai_companion_save,
    allauth_page,
    beta_notice_dismiss,
    community,
    favorites_clear,
    favorites_search,
    favorites_set,
    film_modal_data,
    film_modal_data_by_tmdb,
    letterboxd_connect,
    letterboxd_disconnect,
    letterboxd_import_preview,
    letterboxd_import_start,
    letterboxd_import_status,
    member_page,
    moment_youtube_title,
    moments_save,
    my_profile,
    onboarding_dismiss,
    person_imdb,
    person_search,
    profile_card,
    profile_card_instagram,
    profile_timeline,
    profile_watch_guides,
    tab_note_dismiss,
    taste_answer_set,
    top_ten_save,
    tracking_group_feed,
    username_check,
    viz_dots,
    viz_dubois,
    viz_timeline,
)
from analytics.views import analytics_event
from catalog.views import (
    CanonView,
    DecoDemoView,
    HomeView,
    LabView,
    LoggerView,
    NavDemoView,
    canon_search,
    collection_films,
    collection_fragment,
    collection_page,
    goal_suggest,
    goal_suggest_stretch,
    goal_suggest_swap,
    guest_import,
    log_film,
    logger_add_film,
    logger_bulk,
    logger_canon_sample,
    logger_films,
    logger_logged,
    logger_new_releases,
    logger_search,
    logger_tracks,
    recommend_goal,
    set_watch_date,
    toggle_goal,
    top_search,
    unlog_film,
    watch_guide_fragment,
    watch_guide_page,
    watch_guide_random,
)
from editorial.views import cast_vote as editorial_cast_vote
from editorial.views import revoke_vote as editorial_revoke_vote
from ops.seo import google_site_verification, robots_txt, sitemap_xml
from ops.stats import member_count
from ops.views import FaqListView, apple_domain_association
from webhooks.views import (
    webhook_add,
    webhook_delete,
    webhook_test,
    webhook_toggle,
)

# Throwaway border-style comparison pages (remove once a style is chosen).
_border_demo = "border_demo/page.html"

urlpatterns = [
    # The onboarding wizard's opening letter IS the front door: root renders it
    # for a logged-out visitor (see accounts.onboarding.onboarding, which
    # redirects a signed-in visitor straight to their own page). The old guest
    # rate-10-films/AI-pairing Logger homepage is retired — /logger/ is now a
    # signed-in-only tool (below). The Canon stays publicly browsable at
    # /canon/. The old marketing landing is preserved (not deleted) at
    # /welcome/, used for a returning-but-signed-out visitor.
    path("", onboarding, name="home"),
    path("welcome/", HomeView.as_view(), name="welcome"),
    # The five-step sign-up wizard (Taste, Top Ten, Profile, Letterboxd, Canon
    # goals) — public, entirely guest-mode until the account-creation moment.
    path("onboarding/", onboarding, name="onboarding"),
    path(
        "onboarding/search/movies/",
        onboarding_movie_search,
        name="onboarding_movie_search",
    ),
    path(
        "onboarding/search/people/",
        onboarding_person_search,
        name="onboarding_person_search",
    ),
    path("onboarding/pair/", onboarding_pair, name="onboarding_pair"),
    path("onboarding/pick-meta/", onboarding_pick_meta, name="onboarding_pick_meta"),
    path(
        "onboarding/letterboxd/stash/",
        onboarding_letterboxd_stash,
        name="onboarding_letterboxd_stash",
    ),
    path(
        "onboarding/letterboxd/discard/",
        onboarding_letterboxd_discard,
        name="onboarding_letterboxd_discard",
    ),
    # Discovery: crawlers find the collection pages through the sitemap (see ops/seo.py).
    path("robots.txt", robots_txt, name="robots"),
    # Search Console's ownership file, at the site root where Google looks.
    re_path(
        r"^(?P<name>google[0-9a-f]+\.html)$",
        google_site_verification,
        name="google_site_verification",
    ),
    path("sitemap.xml", sitemap_xml, name="sitemap"),
    # The site's own analytics: product events posted by the page's script.
    path("a/e/", analytics_event, name="analytics_event"),
    # Public, no account needed: the number of registered members and nothing else.
    path("stats/members.json", member_count, name="member_count"),
    # Sign in with Apple domain verification (served from an env var).
    path(
        ".well-known/apple-developer-domain-association.txt",
        apple_domain_association,
        name="apple_domain_association",
    ),
    # The public, no-account introduction to the canon. Owns /canon/ because
    # it is the page meant to be found, linked and indexed.
    path("canon/", CanonView.as_view(), name="canon"),
    # The member browse/goals tool that used to own /canon/.
    # A collection's public page is "c/<slug>/" (below). Alongside it: the drill-in's
    # own fragment fetch, the campaign-refresh JSON endpoint, and the card
    # grid's poster-filler sample.
    path(
        "c/<slug:collection_slug>/films/",
        collection_films,
        name="collection_films",
    ),
    # A collection as a page of its own, open to anyone (the fragment below is
    # the drill-ins' copy of the same body).
    path("c/<slug:collection_slug>/", collection_page, name="collection_page"),
    path(
        "c/<slug:collection_slug>/fragment/",
        collection_fragment,
        name="collection_fragment",
    ),
    # A film's Watch Guide, mounted by the member page's drill-in at
    # #/f/<tmdb_id>.
    # A film's Watch Guide as a page of its own, open to anyone (the fragment
    # below is the member drill-in's copy of the same body).
    # "Recommend a Movie": a random canon film's Watch Guide.
    path("f/random/", watch_guide_random, name="watch_guide_random"),
    path("f/<int:tmdb_id>/", watch_guide_page, name="watch_guide_page"),
    path(
        "f/<int:tmdb_id>/fragment/",
        watch_guide_fragment,
        name="watch_guide_fragment",
    ),
    # /logger/ is now a signed-in-only batch-logging tool — the old anonymous
    # rate-10-films/AI-pairing homepage flow lived here and is retired (see the
    # "" route above). Login is enforced by ops.middleware.LoginRequiredMiddleware
    # (these names were dropped from its PUBLIC_URL_NAMES), same as every other
    # member-only page — not a per-view decorator here.
    path("logger/", LoggerView.as_view(), name="logger"),
    path("logger/films/", logger_films, name="logger_films"),
    path("logger/logged/", logger_logged, name="logger_logged"),
    # Edit mode's multi-select: one set of corrections applied to many rows.
    path("logger/bulk/", logger_bulk, name="logger_bulk"),
    path("logger/tracks/", logger_tracks, name="logger_tracks"),
    # Single Film mode: search all of TMDB, then ingest the pick so it can be
    # logged like any canon film.
    path("logger/search/", logger_search, name="logger_search"),
    path("logger/add/", logger_add_film, name="logger_add_film"),
    # The two rows under the Single Film search box: new releases (TMDB) and a
    # random handful from the canon (local).
    path("logger/new/", logger_new_releases, name="logger_new_releases"),
    path("logger/canon-sample/", logger_canon_sample, name="logger_canon_sample"),
    # /logger2 moved to /logger — redirect any lingering links (public so a
    # logged-out visitor's bookmark still lands on the new page)
    path(
        "logger2/",
        RedirectView.as_view(url="/logger/", permanent=True),
        name="logger2",
    ),
    path("profile/", my_profile, name="my_profile"),
    path("favorites/search/", favorites_search, name="favorites_search"),
    path("favorites/set/", favorites_set, name="favorites_set"),
    path("favorites/clear/", favorites_clear, name="favorites_clear"),
    path("settings/username-check/", username_check, name="username_check"),
    path("settings/person-search/", person_search, name="person_search"),
    # The member page's Taste-tab editors (per-question pencil · Top Ten modal
    # · Moments modal). Same validation as the /settings sections.
    path("settings/taste/answer/", taste_answer_set, name="taste_answer_set"),
    path("settings/ai-companion/", ai_companion_save, name="ai_companion_save"),
    path("settings/top-ten/", top_ten_save, name="top_ten_save"),
    path("settings/moments/", moments_save, name="moments_save"),
    path(
        "settings/moments/youtube-title/",
        moment_youtube_title,
        name="moment_youtube_title",
    ),
    path("settings/person-imdb/", person_imdb, name="person_imdb"),
    path("goals/<int:collection_id>/toggle/", toggle_goal, name="toggle_goal"),
    path("goals/suggest/", goal_suggest, name="goal_suggest"),
    path("letterboxd/", letterboxd_landing, name="letterboxd_landing"),
    path("email/unsubscribe/<str:token>/", email_unsubscribe, name="email_unsubscribe"),
    path("email/resubscribe/<str:token>/", email_resubscribe, name="email_resubscribe"),
    path(
        "letterboxd/connect/",
        letterboxd_guest_connect,
        name="letterboxd_guest_connect",
    ),
    path(
        "letterboxd/notices/<int:pk>/ack/",
        letterboxd_notice_ack,
        name="letterboxd_notice_ack",
    ),
    path(
        "letterboxd/welcome/status/",
        letterboxd_welcome_status,
        name="letterboxd_welcome_status",
    ),
    path("goals/suggest/swap/", goal_suggest_swap, name="goal_suggest_swap"),
    path("goals/suggest/stretch/", goal_suggest_stretch, name="goal_suggest_stretch"),
    path("films/<int:film_id>/log/", log_film, name="log_film"),
    path("films/<int:film_id>/unlog/", unlog_film, name="unlog_film"),
    path(
        "films/<int:film_id>/watch-date/",
        set_watch_date,
        name="set_watch_date",
    ),
    # Post-sign-in flush of a guest's browser-saved ratings/goals.
    path("guest/import/", guest_import, name="guest_import"),
    path("canon/recommend-goal/", recommend_goal, name="recommend_goal"),
    path("canon/search/", canon_search, name="canon_search"),
    # The top bar's search. Distinct from canon/search/ above, which is the
    # /canon page's own film finder: this one answers with collections AND
    # films, reaches past the canon into TMDB, and is member-only.
    path("search/", top_search, name="top_search"),
    path("guide/", FaqListView.as_view(), name="guide"),
    path("community/", community, name="community"),
    path("campaigns/", include("campaigns.urls")),
    path("tracks/", include("tracks.urls")),
    path("community/vote/", editorial_cast_vote, name="editorial_vote"),
    path("community/vote/revoke/", editorial_revoke_vote, name="editorial_revoke"),
    path("lab/", LabView.as_view(), name="lab"),
    path("nav/<slug:pattern>/", NavDemoView.as_view()),
    path("deco/<slug:deco>/", DecoDemoView.as_view()),
    path(
        "border/warm/",
        TemplateView.as_view(
            template_name=_border_demo,
            extra_context={
                "idx": 1,
                "style_name": "Warm gray hairline",
                "frame_css": "--frame:1px solid rgba(23,20,13,.30);",
                "blurb": "A quiet, thin warm-gray line. Recedes into the design instead of fighting it.",
            },
        ),
    ),
    path(
        "border/gold/",
        TemplateView.as_view(
            template_name=_border_demo,
            extra_context={
                "idx": 2,
                "style_name": "Gold rule",
                "frame_css": "--frame:1.5px solid #b98d33;",
                "blurb": "The brand gold, slightly heavier. Warm and intentional — the border becomes part of the brand.",
            },
        ),
    ),
    path(
        "border/double/",
        TemplateView.as_view(
            template_name=_border_demo,
            extra_context={
                "idx": 3,
                "style_name": "Ink double-rule",
                "frame_css": "--frame:3px double rgba(23,20,13,.34);",
                "blurb": "Two fine warm hairlines stacked. A classic Swiss / letterpress move — structural, editorial.",
            },
        ),
    ),
    path("timeline/<slug:slug>/", profile_timeline, name="profile_timeline"),
    path("settings/", account_settings, name="account_settings"),
    path(
        "settings/letterboxd/import/",
        letterboxd_import_start,
        name="letterboxd_import_start",
    ),
    path(
        "settings/letterboxd/preview/",
        letterboxd_import_preview,
        name="letterboxd_import_preview",
    ),
    path(
        "settings/letterboxd/import/<int:pk>/status/",
        letterboxd_import_status,
        name="letterboxd_import_status",
    ),
    path(
        "settings/letterboxd/connect/",
        letterboxd_connect,
        name="letterboxd_connect",
    ),
    path(
        "settings/letterboxd/disconnect/",
        letterboxd_disconnect,
        name="letterboxd_disconnect",
    ),
    path("settings/webhooks/add/", webhook_add, name="webhook_add"),
    path("settings/webhooks/<int:pk>/delete/", webhook_delete, name="webhook_delete"),
    path("settings/webhooks/<int:pk>/toggle/", webhook_toggle, name="webhook_toggle"),
    path("settings/webhooks/<int:pk>/test/", webhook_test, name="webhook_test"),
    path(
        "settings/tracking/<slug:key>/",
        tracking_group_feed,
        name="tracking_group_feed",
    ),
    path("onboarding/dismiss/", onboarding_dismiss, name="onboarding_dismiss"),
    path("tab-note/dismiss/", tab_note_dismiss, name="tab_note_dismiss"),
    path("beta-notice/dismiss/", beta_notice_dismiss, name="beta_notice_dismiss"),
    # editorial Lens/Collection CRUD (moved off /settings/ so that's the user
    # account-settings page); its named URLs are unchanged.
    # staff-only admin console (its own Bootstrap UI); Django's built-in admin
    # moved to /django-admin/ so this can live at /admin/.
    path("admin/", include("siteadmin.urls")),
    # Passwordless email sign-in (magic links) — must precede the allauth include
    # so these specific paths win. Under /accounts/ so they're already public
    # (ops.middleware PUBLIC_PREFIXES) and exempt from the returning-member bounce.
    path("accounts/email/", magic_link_request, name="magic_link_request"),
    path(
        "accounts/email/verify/<str:token>/",
        magic_link_verify,
        name="magic_link_verify",
    ),
    # allauth's stock pages, reachable by GET but never a place to land: sent
    # on (accounts.views.allauth_page). Logging out keeps its POST.
    *[
        path(route, allauth_page)
        for route in (
            "accounts/login/",
            "accounts/logout/",
            "accounts/inactive/",
            "accounts/signup/",
            "accounts/reauthenticate/",
            "accounts/confirm-email/",
            "accounts/password/change/",
            "accounts/password/set/",
            "accounts/password/reset/",
            "accounts/password/reset/done/",
            "accounts/password/reset/key/done/",
            "accounts/3rdparty/",
            "accounts/social/connections/",
        )
    ],
    *[
        path(route, allauth_page, {"say": "Sign-in cancelled."})
        for route in (
            "accounts/3rdparty/login/cancelled/",
            "accounts/social/login/cancelled/",
        )
    ],
    *[
        path(route, allauth_page, {"say": "That sign-in didn't go through. Try again."})
        for route in (
            "accounts/3rdparty/login/error/",
            "accounts/social/login/error/",
        )
    ],
    path("accounts/", include("allauth.urls")),
    path("django-admin/", admin.site.urls),
    # Shareable score card (OG:image). Two segments, so it wins over the
    # single-segment profile catch-all below regardless of order — kept above it
    # for clarity.
    path("<slug:slug>/card.png", profile_card, name="profile_card"),
    path(
        "<slug:slug>/watch-guides.json",
        profile_watch_guides,
        name="profile_watch_guides",
    ),
    path(
        "<slug:slug>/activity-log-group/",
        activity_log_group,
        name="activity_log_group",
    ),
    path(
        "<slug:slug>/activity-watched-group/",
        activity_watched_group,
        name="activity_watched_group",
    ),
    path(
        "<slug:slug>/card-instagram.png",
        profile_card_instagram,
        name="profile_card_instagram",
    ),
    # The member page moved to /<slug>/ (see below). Old bookmarks land on the
    # signed-in member's own page rather than 404ing.
    path(
        "home-preview/",
        RedirectView.as_view(pattern_name="my_profile", permanent=True),
        name="home_preview",
    ),
    # Per-film payload for the shared modal — an id in, the full data-* set out,
    # so pages can carry ids only and hydrate on first click.
    path("film/<int:film_id>/data/", film_modal_data, name="film_modal_data"),
    # Same payload by TMDB id — Taste answers and My Top Ten store only that.
    path(
        "film/tmdb/<int:tmdb_id>/data/",
        film_modal_data_by_tmdb,
        name="film_modal_data_by_tmdb",
    ),
    # DESIGN MOCKUPS: three data-visualization studies (fake seeded data).
    path("viz/collections/", viz_dubois, name="viz_dubois"),
    path("viz/dots/", viz_dots, name="viz_dots"),
    path("viz/timeline/", viz_timeline, name="viz_timeline"),
    # Public profile at /<slug>. MUST stay last: it's a root-level catch-all,
    # so every named route above wins first. Reserved slugs (accounts.models
    # .RESERVED_SLUGS) are never auto-assigned, so a user can't claim one.
    path("<slug:slug>/", member_page, name="profile"),
]

# Serve user-uploaded media in development. In production media should live on
# cloud object storage (see MEDIA settings note); this dev helper is a no-op
# when DEBUG is off. Media paths are multi-segment, so they never collide with
# the single-segment /<slug>/ profile catch-all above.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
