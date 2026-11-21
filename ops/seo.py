"""Discovery plumbing: robots.txt and sitemap.xml.

Hand-rolled rather than ``django.contrib.sitemaps`` on purpose. That framework
resolves the host through ``django.contrib.sites``, whose row in every
environment here still reads ``example.com`` — which would publish a sitemap of
URLs pointing at a domain we don't own. Building the URLs from the request
instead is correct in dev, on Heroku, and behind Cloudflare, with nothing to
keep in sync.

Every collection has a page of its own (``/c/<slug>/``) and so has every canon
film (``/f/<tmdb_id>/``, its Watch Guide); all are listed, a film's dated by
when its guide last changed. ``/logger/`` is not: it is a member's tool, and a
logged-out request to it only redirects.
"""

from django.http import Http404, HttpResponse, HttpResponseNotAllowed
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import escape

# The share image for pages with no picture of their own (1200x630).
SITE_SHARE_IMAGE = "img/og-cinebrats.png"


def page_seo(request, page):
    """Title, description, canonical address and share image for the three
    site pages that are not about one film or collection: the homepage (the
    sign-up wizard), /welcome/, /letterboxd/ and /guide/. Each title fits a search result
    whole (60 characters) and each description too (160)."""
    from scoring.scoring import catalog_stats

    if page == "home":
        films = catalog_stats()["film_count"]
        title = "CineBrats: How Much of the Film Canon Have You Seen?"
        description = (
            f"Get your Cinephilia Score: how many of the {films:,} films in our "
            "canon of the greats you've seen. Rate a few, or import your "
            "Letterboxd log. Free."
        )
        path = reverse("home")
    elif page == "welcome":
        title = "Welcome Back to CineBrats"
        description = (
            "Sign back in to keep logging films, chase the collections you've "
            "set as goals and watch your Cinephilia Score climb."
        )
        path = reverse("welcome")
    elif page == "letterboxd":
        films = catalog_stats()["film_count"]
        title = "See Your Cinephilia Score From Your Letterboxd · CineBrats"
        description = (
            f"Bring your Letterboxd log to CineBrats: see how many of {films:,} "
            "essential films you've seen, keep the score current as you log, "
            "and get what to watch next. Free."
        )
        path = reverse("letterboxd_landing")
    else:
        title = "The CineBrats Guide: Scoring, the Canon and Privacy"
        description = (
            "How the Cinephilia Score is counted, what makes the canon, how to "
            "import from Letterboxd, and our privacy policy and terms of use."
        )
        path = reverse("guide")
    return {
        "page_title": title,
        "meta_description": description,
        "canonical_url": request.build_absolute_uri(path),
        "og_image": request.build_absolute_uri(static(SITE_SHARE_IMAGE)),
    }


# Public pages worth crawling, most important first.
_STATIC = (
    ("home", "1.0"),
    ("canon", "0.9"),
    ("letterboxd_landing", "0.8"),
    ("guide", "0.5"),
    ("welcome", "0.5"),
)

# Everything a crawler has no business in. Member profiles are deliberately
# absent from the sitemap too: they're public by default, but a member's page is
# theirs to share, not ours to submit for indexing.
_DISALLOW = (
    "/admin/",
    "/accounts/",
    "/settings/",
    "/community/",
    "/logger/pair/",
    # The member browse tool: same catalog as /canon/, but a heavy, personalised
    # instrument rather than a page worth indexing.
)


# Google Search Console proves we own the site by fetching a file it named for
# us, from the site's root. One entry per verified owner; Google re-checks the
# file from time to time, so an entry is never removed while that owner should
# keep access. The names are not secrets — they are served to anyone.
GOOGLE_VERIFICATION_FILES = frozenset({"googlebb3a3d160fcc543a.html"})


def google_site_verification(request, name):
    """Serve one of Search Console's ownership files, and only the ones Google
    actually gave us: any other ``google….html`` is a 404, so nobody else can
    claim the site by asking for a name of their own."""
    if request.method not in ("GET", "HEAD"):
        return HttpResponseNotAllowed(["GET", "HEAD"])
    if name not in GOOGLE_VERIFICATION_FILES:
        raise Http404("Not a verification file for this site.")
    return HttpResponse(f"google-site-verification: {name}", content_type="text/html")


def robots_txt(request):
    sitemap = request.build_absolute_uri(reverse("sitemap"))
    lines = ["User-agent: *"]
    lines += [f"Disallow: {p}" for p in _DISALLOW]
    lines += ["", f"Sitemap: {sitemap}"]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain")


def _film_entries(request):
    """One entry per canon film's page. A film in no collection, or one a
    campaign took out of the canon, has no page and is not listed."""
    from catalog.models import Film

    rows = (
        Film.objects.filter(orphaned_via_campaign=False, memberships__isnull=False)
        .distinct()
        .order_by("tmdb_id")
        .values_list("tmdb_id", "watch_guide__updated_at")
    )
    out = []
    for tmdb_id, changed in rows:
        entry = {
            "loc": request.build_absolute_uri(
                reverse("watch_guide_page", args=[tmdb_id])
            ),
            "priority": "0.7",
        }
        if changed:
            entry["lastmod"] = changed.date().isoformat()
        out.append(entry)
    return out


def _collection_entries(request):
    """One entry per collection's page."""
    from catalog.models import Collection

    return [
        {
            "loc": request.build_absolute_uri(reverse("collection_page", args=[slug])),
            "priority": "0.8",
        }
        for slug in Collection.objects.order_by("slug").values_list("slug", flat=True)
    ]


def sitemap_xml(request):
    entries = [
        {"loc": request.build_absolute_uri(reverse(name)), "priority": p}
        for name, p in _STATIC
    ]
    entries += _collection_entries(request)
    entries += _film_entries(request)

    out = ['<?xml version="1.0" encoding="UTF-8"?>']
    out.append('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">')
    for e in entries:
        out.append("<url>")
        out.append(f"<loc>{escape(e['loc'])}</loc>")
        if e.get("lastmod"):
            out.append(f"<lastmod>{e['lastmod']}</lastmod>")
        out.append(f"<priority>{e['priority']}</priority>")
        out.append("</url>")
    out.append("</urlset>")
    return HttpResponse("\n".join(out), content_type="application/xml")
