from django.db import migrations

# Inline stroke icons (stroke=currentColor so they inherit the question's ink),
# same family/params as ops/migrations/0057_faq_seed_icons.py.
_SVG = (
    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>'
)
SHIELD = _SVG.format('<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>')
TRASH = _SVG.format(
    '<polyline points="3 6 5 6 21 6"/>'
    '<path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/>'
    '<path d="M10 11v6"/><path d="M14 11v6"/>'
    '<path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/>'
)
DOC = _SVG.format(
    '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>'
    '<polyline points="14 2 14 8 20 8"/>'
    '<line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="16" y2="17"/>'
    '<line x1="8" y1="9" x2="10" y2="9"/>'
)
COPYRIGHT = _SVG.format(
    '<circle cx="12" cy="12" r="10"/><path d="M14.5 9.5a3.5 3.5 0 1 0 0 5"/>'
)


PRIVACY_Q = "What data does CineBrats collect, and how is it handled?"
PRIVACY_A = """\
CineBrats collects as little as it can, and never sells your data. Here's the whole picture.

### What we collect

- **Account basics.** When you sign in with Google or Apple, we receive your name and email address from them. We never see or store a password — sign-in is handled entirely by Google or Apple.
- **Your activity on the site.** The films you log as seen, the Collections you set as goals, and your profile details (your favorites, your "about" text).
- **Basic technical data.** Your IP address and browser type, which our host and CDN process automatically to serve pages and keep the site secure.
- **Anonymous analytics.** We use Umami, a privacy-first, cookieless analytics tool, to count page views and see which features get used. It doesn't track you across other sites and doesn't build an advertising profile.

### How we use it

Only to run the site: to sign you in, save your film logs and Cinephilia Score, show your profile, and understand in aggregate what's working. No advertising, no data brokering.

### Who it's shared with

We don't sell or rent your data. It's handled by the services that make CineBrats run — Google and Apple (sign-in), our hosting and CDN providers (delivery and security), and Umami (analytics). Film data and images come from TMDB, but **your personal data is never sent to TMDB or into any of the site's other tools.**

### Cookies

We use a single, strictly-necessary cookie to keep you signed in. We don't use advertising or tracking cookies — which is why you won't see a cookie-consent banner.

### Your rights

You can ask what we hold about you, correct it, or delete your account and data at any time (see *How do I delete my account?* below). Depending on where you live, you may have additional rights under laws like the GDPR or CCPA — we'll honor them.

### Children

CineBrats isn't directed at children under 13 (or under 16 in the EU and UK), and we don't knowingly collect their data.

Questions about any of this? Email **hello@cinebrats.com**.

*Last updated: July 2026.*"""


DELETE_Q = "How do I delete my account and my data?"
DELETE_A = """\
You're always free to leave.

To delete your account and everything tied to it — your film logs, goals, profile, and score — email **hello@cinebrats.com** from the address you signed up with, and we'll remove it and confirm once it's done. A one-click "delete my account" button is coming to your settings; until it lands, the email route is the way.

Deleting your account erases your personal data from CineBrats. Anonymous, aggregate analytics that can't be traced back to you may remain, since they contain nothing that identifies you."""


TERMS_Q = "What are the terms of using CineBrats?"
TERMS_A = """\
The short version: use CineBrats in good faith, and understand that it's offered as-is by a small, independent project.

- **It's free, and provided "as is."** We work hard to keep the canon accurate and the site running, but we can't guarantee it will always be available, error-free, or complete. Film data comes from third parties and may contain mistakes.
- **Use it fairly.** Don't try to break, overload, scrape, or abuse the site, and don't upload anything unlawful or infringing where the site lets you add content.
- **Your account is yours to keep in order.** You're responsible for what happens under your sign-in. We may suspend or remove accounts that abuse the service.
- **The site and these terms can change.** CineBrats evolves — features, Collections, and these terms along with them. Significant changes will be reflected here.
- **Limitation of liability.** To the fullest extent the law allows, CineBrats and its maker aren't liable for any loss arising from your use of the site.

If anything here is unclear, just ask: **hello@cinebrats.com**."""


IP_Q = "Who owns the films, images, and names shown here — and how do I report a concern?"
IP_A = """\
CineBrats is a guide *to* film history. It doesn't own the films it maps, and it doesn't claim to.

- **The films, posters, and images** belong to their respective studios, distributors, and rights holders. Poster images and film data are provided by **TMDB**; we display them under TMDB's terms, and we are not endorsed by or affiliated with TMDB.
- **Trademarks and names** — studios, publications like *Sight & Sound* or the Criterion Collection, and other services we reference — are the property of their owners. We name them only to identify and discuss the films, which is honest, factual reference. **CineBrats is an independent project and is not affiliated with, endorsed by, or sponsored by any studio, publication, streaming service, or rights holder.**
- **Facts are free; the curation is ours.** That a film exists, who directed it, and when it came out are facts anyone can state. The editorial writing — our Collection descriptions and notes, and the way we've curated and organized the canon — is CineBrats's own work. Our Collections are *informed by* respected lists and critics, never copied from them.

**Are you a rights holder with a concern?** If you believe something on CineBrats infringes your copyright, email **hello@cinebrats.com** with: the work in question, the exact page or item on our site, your contact details, and a statement that you're the owner or authorized to act for them. We take these seriously and will review — and, where appropriate, remove the material — promptly."""


FAQS = [
    {"question": PRIVACY_Q, "answer": PRIVACY_A, "order": 60, "icon": SHIELD},
    {"question": DELETE_Q, "answer": DELETE_A, "order": 65, "icon": TRASH},
    {"question": TERMS_Q, "answer": TERMS_A, "order": 70, "icon": DOC},
    {"question": IP_Q, "answer": IP_A, "order": 75, "icon": COPYRIGHT},
]


def forward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    for f in FAQS:
        Faq.objects.update_or_create(
            question=f["question"],
            defaults={
                "answer": f["answer"],
                "order": f["order"],
                "icon": f["icon"],
            },
        )


def backward(apps, schema_editor):
    Faq = apps.get_model("ops", "Faq")
    Faq.objects.filter(question__in=[f["question"] for f in FAQS]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("ops", "0060_faq_drop_three_lenses"),
    ]

    operations = [
        migrations.RunPython(forward, backward),
    ]
