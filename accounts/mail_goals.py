"""The goals email, every two weeks (piece 4 of docs/growth/letterboxd-flow.md).

One email every 14 days to each member with at least one goal and an address:
their goals with progress, and three films to watch next — the most valuable
unseen film of each goal (filled from the top goal when there are fewer than
three), each with a line from its Watch Guide, the guide and where to watch it.

Who gets one (``due``): a member with goals and an email who has not opted
out (``User.email_opt_out``, set by the one-click unsubscribe). The first is
14 days after they connected Letterboxd, imported, or set their first goal;
each after it 14 days after the last (``User.goal_email_sent_at``), and never
within 13. A member whose goals hold nothing left to see gets "You finished
everything" once (``goal_email_finished_at``), then nothing until a new goal.

Sent by ``send_goal_emails`` (daily, 14:00 UTC). Every link to the site
carries ``?ref=email-goals`` so the analytics app credits the email.
"""

from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from catalog.models import Film, WatchGuide

from .models import Goal, LetterboxdConnection, LetterboxdImport, UserFilm

REF = "email-goals"
EVERY = timedelta(days=14)
NEVER_WITHIN = timedelta(days=13)
FILMS = 3
NEAR = 3  # a goal this close to done names the subject
_SALT = "cinebrats.email-unsubscribe"


def unsubscribe_token(user):
    return signing.Signer(salt=_SALT).sign(str(user.pk))


def user_for_token(token):
    """The member a signed unsubscribe token names, or ``None``."""
    from django.contrib.auth import get_user_model

    try:
        pk = signing.Signer(salt=_SALT).unsign(token)
    except signing.BadSignature:
        return None
    return get_user_model().objects.filter(pk=pk).first()


def site_link(path, ref=REF):
    """An absolute address on the site, credited to this email."""
    path, _, fragment = path.partition("#")
    sep = "&" if "?" in path else "?"
    tail = f"#{fragment}" if fragment else ""
    return f"{settings.SITE_URL}{path}{sep}ref={ref}{tail}"


def _anchor(user):
    """When the member's two weeks start, before any email has gone: the
    first Letterboxd connection or import, else the first goal they set."""
    times = []
    conn = LetterboxdConnection.objects.filter(user=user).values_list(
        "connected_at", flat=True
    )
    times += list(conn)
    first_import = (
        LetterboxdImport.objects.filter(user=user)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )
    if first_import:
        times.append(first_import)
    if times:
        return min(times)
    return (
        Goal.objects.filter(user=user)
        .order_by("created_at")
        .values_list("created_at", flat=True)
        .first()
    )


def due(user, now=None):
    """Whether ``user`` should get the goals email today."""
    now = now or timezone.now()
    if user.email_opt_out or not user.email or not user.is_active:
        return False
    if not Goal.objects.filter(user=user).exists():
        return False
    last = user.goal_email_sent_at
    if last is not None:
        return now - last >= NEVER_WITHIN and now.date() >= (last + EVERY).date()
    start = _anchor(user)
    return start is not None and now.date() >= (start + EVERY).date()


def _directors(raw):
    return " & ".join(d.strip() for d in (raw or "").split(",") if d.strip())


def _guide_line(film):
    from catalog.templatetags.watch_guide import wiki_plain

    guide = WatchGuide.objects.filter(film=film).first()
    points = guide.points("case") if guide else []
    return str(wiki_plain(points[0][0])) if points else ""


def _own_collection(goal_name, director):
    """Whether the goal is the director's own collection ("Paul Thomas
    Anderson"), so "for <goal>" after the director's name would stutter."""
    name = (goal_name or "").casefold()
    return bool(director) and all(
        d.strip().casefold() in name for d in director.split("&") if d.strip()
    )


def film_row(film, goal_name, idx, ref=REF):
    """One film as the emails show it: still, title, year, director, the
    goal it is for, its points, its Watch Guide's first claim and two links."""
    from scoring.scoring import fmt_points

    stills = film.backdrop_row
    director = _directors(film.director)
    return {
        "title": film.title,
        "year": film.release_date.year,
        "director": director,
        "line": _guide_line(film),
        "goal": "" if _own_collection(goal_name, director) else goal_name,
        "points": fmt_points(idx["value"].get(film.id, 0.0)),
        "image": stills[0] if stills else "",
        "guide_url": site_link(f"/f/{film.tmdb_id}/", ref),
        "watch_url": film.watch_url,
    }


def _goals(user, idx, seen):
    rows = []
    for g in (
        Goal.objects.filter(user=user).select_related("collection").order_by("slot")
    ):
        films = idx["coll_films"].get(g.collection_id, set())
        unseen = films - seen
        size = len(films)
        rows.append(
            {
                "id": g.collection_id,
                "name": g.collection.name,
                "size": size,
                "seen": size - len(unseen),
                "left": len(unseen),
                "pct": round(100 * (size - len(unseen)) / size) if size else 0,
                "unseen": unseen,
                "url": site_link(f"/c/{g.collection.slug}/"),
            }
        )
    return rows


def _ranked_unseen(goal, idx, films_by_id):
    return sorted(
        (films_by_id[f] for f in goal["unseen"] if f in films_by_id),
        key=lambda f: (-idx["value"].get(f.id, 0.0), f.release_date, f.id),
    )


def pick_films(goals, idx):
    """Up to ``FILMS``: the best unseen film of each goal in slot order, then
    more from the top goal, then from the others, never one twice."""
    ids = set().union(*(g["unseen"] for g in goals)) if goals else set()
    films_by_id = {f.id: f for f in Film.objects.filter(id__in=ids)}
    ranked = [(g, _ranked_unseen(g, idx, films_by_id)) for g in goals]
    chosen, out = set(), []

    def take(goal, films):
        for f in films:
            if f.id not in chosen:
                chosen.add(f.id)
                out.append((f, goal["name"]))
                return True
        return False

    for goal, films in ranked:
        if len(out) < FILMS:
            take(goal, films)
    for goal, films in ranked:
        while len(out) < FILMS:
            if not take(goal, films):
                break
    return [film_row(f, name, idx) for f, name in out]


def _score_line(user, score, canon_films, logged):
    """The score line, in three parts so the number can be a link: the first
    email gives the score its context, later ones how far it moved."""
    from scoring.scoring import fmt_points

    parts = {"before": "Your Cinephilia Score is ", "num": fmt_points(score)}
    if user.goal_email_score is None:
        parts["after"] = (
            f", with {canon_films:,} of your {logged:,} "
            f"film{'' if logged == 1 else 's'} in the canon."
        )
        return parts
    delta = score - user.goal_email_score
    if delta >= 0.005:
        parts["after"] = f", up {fmt_points(delta)} since the last email."
    elif delta <= -0.005:
        parts["after"] = f", down {fmt_points(-delta)} since the last email."
    else:
        parts["after"] = ", where it was two weeks ago."
    return parts


def preheader(titles, tail):
    """The line a mail client shows under the subject: the films, then
    ``tail`` ("picked from your goals.")."""
    if not titles:
        return ""
    joined = (
        titles[0] if len(titles) == 1 else ", ".join(titles[:-1]) + " and " + titles[-1]
    )
    return f"{joined}, {tail}"


def footer(user, ref, why):
    """What every one of these emails ends with."""
    return {
        "email": user.email,
        "why": why,
        "unsubscribe_url": site_link(
            reverse("email_unsubscribe", args=[unsubscribe_token(user)]), ref
        ),
        "settings_url": site_link("/settings/#nit-picky", ref),
    }


def _subject(goals):
    near = [g for g in goals if 0 < g["left"] <= NEAR]
    if near:
        g = min(near, key=lambda g: (g["left"], g["name"]))
        films = "film" if g["left"] == 1 else "films"
        return f"You're {g['left']} {films} from finishing {g['name']}"
    return "Three films for the next two weeks"


def build(user):
    """The email ``user`` would get now, or ``None`` when there is nothing to
    send: ``{kind, subject, html, text, films, score}``, kind ``films`` or
    ``finished``."""
    from scoring.scoring import get_canon_index, user_score

    idx = get_canon_index()
    seen = set(UserFilm.objects.filter(user=user).values_list("film_id", flat=True))
    goals = _goals(user, idx, seen)
    if not goals:
        return None
    score, _pct = user_score(user)
    canon_films = sum(1 for f in seen if f in idx["canon_film_ids"])
    if all(g["left"] == 0 for g in goals):
        newest = max(
            Goal.objects.filter(user=user).values_list("created_at", flat=True)
        )
        if user.goal_email_finished_at and user.goal_email_finished_at > newest:
            return None
        kind, subject, films = "finished", "You finished everything", []
    else:
        kind, subject, films = "films", _subject(goals), pick_films(goals, idx)
    page_url = site_link(f"/{user.profile_slug}/#canon")
    ctx = {
        "kind": kind,
        "username": user.profile_slug,
        "score": _score_line(user, score, canon_films, len(seen)),
        "goals": goals,
        "films": films,
        "page_url": page_url,
        "goals_url": page_url,
        "home_url": site_link("/"),
        "preheader": (
            preheader([f["title"] for f in films], "picked from your goals.")
            if films
            else "Every film in every goal you set: seen."
        ),
        **footer(
            user,
            REF,
            "You get this every two weeks because you set goals on CineBrats.",
        ),
    }
    return {
        "kind": kind,
        "subject": subject,
        "html": render_to_string("email/goals.html", ctx),
        "text": render_to_string("email/goals.txt", ctx),
        "films": films,
        "score": score,
        "unsubscribe_url": ctx["unsubscribe_url"],
    }


def _record(user, built, now):
    from tracking.models import TrackerEvent

    user.goal_email_sent_at = now
    user.goal_email_score = built["score"]
    fields = ["goal_email_sent_at", "goal_email_score"]
    if built["kind"] == "finished":
        user.goal_email_finished_at = now
        fields.append("goal_email_finished_at")
        message = format_html("We sent you a note: you finished every goal you set.")
    else:
        titles = [format_html("<b>{}</b>", f["title"]) for f in built["films"]]
        message = format_html(
            "We sent you {} to watch: {}.", _count_words(len(titles)), _and(titles)
        )
    user.save(update_fields=fields)
    TrackerEvent.emit(user, TrackerEvent.Source.GOAL_EMAIL, message, "/profile/#canon")


def _and(parts):
    """ "A, B and C" from pieces of safe HTML (each already escaped)."""
    if len(parts) <= 1:
        return parts[0] if parts else ""
    head = format_html_join(", ", "{}", ((p,) for p in parts[:-1]))
    return format_html("{} and {}", head, parts[-1])


def _count_words(n):
    return {1: "one film", 2: "two films", 3: "three films"}.get(n, f"{n} films")


def deliver(user, subject, text, html, unsubscribe_url):
    """Send one of CineBrats' emails to ``user``, with the mail client's own
    one-click unsubscribe (RFC 8058). Raises on a send failure."""
    msg = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
        headers={
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    msg.attach_alternative(html, "text/html")
    msg.send(fail_silently=False)


def send(user, built, now=None):
    """Send what ``build`` made and record it. Raises on a send failure, so
    the caller can count it and leave the member to be tried next run."""
    now = now or timezone.now()
    deliver(
        user, built["subject"], built["text"], built["html"], built["unsubscribe_url"]
    )
    _record(user, built, now)
