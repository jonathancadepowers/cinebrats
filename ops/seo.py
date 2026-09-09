"""Discovery plumbing: robots.txt and sitemap.xml.

Hand-rolled rather than ``django.contrib.sitemaps`` on purpose. That framework
resolves the host through ``django.contrib.sites``, whose row in every
environment here still reads ``example.com`` — which would publish a sitemap of
URLs pointing at a domain we don't own. Building the URLs from the request
instead is correct in dev, on Heroku, and behind Cloudflare, with nothing to
keep in sync.

There is no standalone page per collection to list here — /canon/ addresses a
collection by URL hash (#/c/<slug>) in its client-side drill-in, and a hash
fragment is never sent to the server, so a crawler has no per-collection URL
to independently index. The sitemap's job is just the handful of real pages.
"""

from django.http import HttpResponse
from django.urls import reverse
from django.utils.html import escape

# Public pages worth crawling, most important first.
_STATIC = ("home", "canon", "guide", "welcome", "logger")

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
    "/canon/browse/",
)


def robots_txt(request):
    sitemap = request.build_absolute_uri(reverse("sitemap"))
    lines = ["User-agent: *"]
    lines += [f"Disallow: {p}" for p in _DISALLOW]
    lines += ["", f"Sitemap: {sitemap}"]
    return HttpResponse("\n".join(lines) + "\n", content_type="text/plain")


def sitemap_xml(request):
    entries = [
        {"loc": request.build_absolute_uri(reverse(name)), "priority": p}
        for name, p in zip(_STATIC, ("1.0", "0.9", "0.5", "0.5", "0.9"))
    ]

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
