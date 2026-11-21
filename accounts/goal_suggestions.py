"""Goals on accept: three suggested goals and one film to watch next.

A member never has to build goals from scratch. We propose:

* two **close** ones — collections the member has started and not finished,
  fewest films left first, then the ones whose films they rated highest, then
  the most points to finish; never more than ``CLOSE_MAX_LEFT`` films away, and
  from two different Lenses when there is a choice;
* one **stretch** — a collection the member has barely begun (at most
  ``STRETCH_MAX_SEEN`` films seen), picked by the existing goal recommender
  (``ai.pairing.recommend_goal_for_user``) with its reason, or, when the model
  is not available (the member's ``ai_uses_per_day`` allowance, no ratings, a
  failure), the one worth the most points to finish, unstarted first. The
  model is slow, so ``offer`` holds that card open (``pending``) and
  ``stretch_pick`` fills it in a second request;
* and **watch this next** — the most valuable unseen film in the first close
  suggestion (oldest first on a tie).

The candidate lists are cached per member for an hour so Swap is instant; Swap
walks further down the same list. Accepting is the ordinary goal toggle.
"""

from django.core.cache import cache
from django.utils import timezone

from catalog.models import Collection, Film
from scoring.scoring import fmt_points, get_canon_index, points_to_finish

from .models import Goal, UserFilm

MAX_GOALS = 3
CLOSE_MAX_LEFT = 8
STRETCH_MAX_SEEN = 2
CACHE_SECONDS = 3600
CLOSE, STRETCH = "close", "stretch"
KINDS = (CLOSE, STRETCH)


def _cache_key(user):
    return f"goal-offer:v1:{user.pk}"


def _excluded_slugs():
    from ai.pairing import _EXCLUDED_REC_SLUGS

    return _EXCLUDED_REC_SLUGS


def _member_state(user):
    rows = list(UserFilm.objects.filter(user=user).values_list("film_id", "rating"))
    seen = {fid for fid, _ in rows}
    ratings = {fid: float(r) for fid, r in rows if r is not None}
    goal_ids = set(
        Goal.objects.filter(user=user).values_list("collection_id", flat=True)
    )
    return seen, ratings, goal_ids


def _eligible(idx, goal_ids):
    """Collection ids a goal may be suggested for: films in it, not already a
    goal, not one of the broad best-of-all-time Lists."""
    excluded = set(
        Collection.objects.filter(slug__in=_excluded_slugs()).values_list(
            "id", flat=True
        )
    )
    return [
        cid
        for cid, films in idx["coll_films"].items()
        if films and cid not in goal_ids and cid not in excluded
    ]


def close_candidates(idx, seen, ratings, goal_ids):
    """Started, unfinished collections at most ``CLOSE_MAX_LEFT`` films away,
    best first: fewest left, then highest average rating of the films seen in
    it, then most points to finish."""
    ranked = []
    for cid in _eligible(idx, goal_ids):
        films = idx["coll_films"][cid]
        had = films & seen
        left = len(films) - len(had)
        if not had or not left or left > CLOSE_MAX_LEFT:
            continue
        rated = [ratings[f] for f in had if f in ratings]
        avg = sum(rated) / len(rated) if rated else -1.0
        ranked.append((left, -avg, -points_to_finish(idx, cid, seen), cid))
    ranked.sort()
    return [cid for *_, cid in ranked]


def _lens_spread(ids, idx):
    """The same list with its second entry, when possible, from a different
    Lens than its first."""
    if len(ids) < 3:
        return ids
    first_lens = idx["coll_lens"].get(ids[0])
    for i, cid in enumerate(ids[1:], start=1):
        if idx["coll_lens"].get(cid) != first_lens:
            return [ids[0], cid] + [x for j, x in enumerate(ids) if j not in (0, i)]
    return ids


def stretch_fallback(idx, seen, goal_ids, skip=()):
    """Barely-begun collections, worth the most to finish first: the ones not
    started at all ahead of the ones with a film or two seen."""
    ranked = []
    for cid in _eligible(idx, goal_ids):
        if cid in skip:
            continue
        had = len(idx["coll_films"][cid] & seen)
        if had > STRETCH_MAX_SEEN:
            continue
        ranked.append((had > 0, -points_to_finish(idx, cid, seen), cid))
    ranked.sort()
    return [cid for *_, cid in ranked]


def _model_stretch(user, pool):
    """The recommender's pick from ``pool`` and its reason, or ``(None, "")``.
    Spends one of the member's AI uses only when the model answers."""
    from ai.pairing import recommend_goal_for_user

    if not pool or user.ai_next_available_at() is not None:
        return None, ""
    try:
        pick = recommend_goal_for_user(user, pool=set(pool))
    except Exception:  # the offer must stand without the model
        return None, ""
    if not pick or pick.get("id") not in pool:
        return None, ""
    user.last_ai_use_at = timezone.now()
    user.save(update_fields=["last_ai_use_at"])
    # Safe HTML already: ai.pairing._format_reason escapes the model's text and
    # bolds the film titles it marked. Never sliced, so no tag is cut in half.
    # A pick the model did not make (pairing pads short answers with the most
    # points to finish) gets no reason: the card's own figures say why.
    return pick["id"], "" if pick.get("padded") else (pick.get("reason") or "")


def _model_available(user, ratings):
    return bool(ratings) and user.ai_next_available_at() is None


def _build(user):
    """The candidate lists, with no model call: the close list, and the
    stretch list in its fallback order. The model's stretch pick is asked for
    separately (``stretch_pick``) so the rest of the offer never waits on it."""
    idx = get_canon_index()
    seen, ratings, goal_ids = _member_state(user)
    close = _lens_spread(close_candidates(idx, seen, ratings, goal_ids), idx)
    return {
        "close": close,
        "stretch": stretch_fallback(idx, seen, goal_ids),
        "reasons": {},
        "used": [],
        "model_pending": _model_available(user, ratings),
    }


def _state(user, *, fresh=False):
    key = _cache_key(user)
    state = None if fresh else cache.get(key)
    if state is None:
        state = _build(user)
    return state


def _save(user, state):
    cache.set(_cache_key(user), state, CACHE_SECONDS)


def forget(user):
    """Drop the cached candidates (a goal was set or removed elsewhere)."""
    cache.delete(_cache_key(user))


def _card(cid, kind, idx, seen, state):
    coll = Collection.objects.select_related("lens").get(pk=cid)
    films = idx["coll_films"].get(cid, set())
    return {
        "id": cid,
        "kind": kind,
        "name": coll.name,
        "slug": coll.slug,
        "lens": coll.lens.name,
        "left": len(films - seen),
        "size": len(films),
        "points": fmt_points(points_to_finish(idx, cid, seen)),
        "reason": state["reasons"].get(str(cid), "") if kind == STRETCH else "",
    }


def next_film(cid, idx, seen):
    """The most valuable film in ``cid`` the member has not seen, oldest first
    on a tie, as the card beneath the goals shows it; ``None`` when none."""
    unseen = idx["coll_films"].get(cid, set()) - seen
    if not unseen:
        return None
    films = Film.objects.filter(id__in=unseen).only(
        "id", "tmdb_id", "title", "release_date", "director", "backdrops", "poster_path"
    )
    film = min(
        films, key=lambda f: (-idx["value"].get(f.id, 0.0), f.release_date, f.id)
    )
    stills = film.backdrop_row
    return {
        "id": film.id,
        "tmdb_id": film.tmdb_id,
        "title": film.title,
        "year": film.release_date.year,
        "director": film.director or "",
        "points": fmt_points(idx["value"].get(film.id, 0.0)),
        "image": stills[0] if stills else film.poster_url,
        "guide_url": f"/f/{film.tmdb_id}/",
        "watch_url": film.watch_url,
    }


def _first_unused(ids, used, goal_ids):
    for cid in ids:
        if cid not in used and cid not in goal_ids:
            return cid
    return None


def offer(user, *, fresh=False):
    """The cards to show (as many as the member has free goal slots, at most
    three: close, close, stretch) and the film beneath them."""
    idx = get_canon_index()
    seen, _ratings, goal_ids = _member_state(user)
    free = MAX_GOALS - len(goal_ids)
    if free <= 0:
        return {"cards": [], "film": None}
    state = _state(user, fresh=fresh)
    # Each showing starts again from the top of the lists; "used" only keeps
    # Swap from offering, within one showing, what it already offered.
    used = set()
    picked = []
    for kind in (CLOSE, CLOSE, STRETCH):
        cid = _first_unused(state[kind], used, goal_ids)
        if cid is None and kind == CLOSE:
            continue  # nobody is close: the stretch list fills in below
        if cid is not None:
            used.add(cid)
            picked.append((cid, kind))
    while len(picked) < 3:
        cid = _first_unused(state[STRETCH], used, goal_ids)
        if cid is None:
            break
        used.add(cid)
        picked.append((cid, STRETCH))
    picked = picked[:free]
    state["used"] = sorted(used)
    _save(user, state)
    cards = [_card(cid, kind, idx, seen, state) for cid, kind in picked]
    if state.get("model_pending"):
        _hold_stretch_open(cards)
    first = next((c for c in cards if not c.get("pending")), None)
    film = next_film(first["id"], idx, seen) if first else None
    return {"cards": cards, "film": film}


def _hold_stretch_open(cards):
    """Hold the first stretch card open for the model's pick (``stretch_pick``);
    the fallback it would show meanwhile is not sent, so it never flickers."""
    for card in cards:
        if card["kind"] == STRETCH:
            card.clear()
            card.update(kind=STRETCH, pending=True)
            return


def stretch_pick(user, exclude=()):
    """The stretch card the offer held open: the model's pick when it answers
    (asked once per cached hour), else the fallback's best, never one of
    ``exclude`` (the cards already showing) or a current goal."""
    idx = get_canon_index()
    seen, _ratings, goal_ids = _member_state(user)
    state = _state(user)
    skip = set(exclude) | goal_ids
    if state.get("model_pending"):
        pool = [c for c in state["stretch"] if c not in skip]
        pick, reason = _model_stretch(user, pool)
        if pick:
            state["stretch"] = [pick] + [c for c in state["stretch"] if c != pick]
            state["reasons"][str(pick)] = reason
        state["model_pending"] = False
    cid = _first_unused(state["stretch"], skip, goal_ids)
    if cid is None:
        _save(user, state)
        return None
    state["used"] = sorted(set(state["used"]) | {cid})
    _save(user, state)
    return _card(cid, STRETCH, idx, seen, state)


def watch_next(user, idx=None):
    """The film to watch next across the member's goals: the most valuable
    unseen film in any of them, oldest first on a tie, with the goal it is
    for; ``None`` with no goals or nothing left to see."""
    idx = idx or get_canon_index()
    seen, _ratings, goal_ids = _member_state(user)
    best = None
    for cid in goal_ids:
        film = next_film(cid, idx, seen)
        if film is None:
            continue
        key = (-idx["value"].get(film["id"], 0.0), film["year"], film["id"])
        if best is None or key < best[0]:
            best = (key, film, cid)
    if best is None:
        return None
    film = dict(best[1])
    film["goal"] = Collection.objects.values_list("name", flat=True).get(pk=best[2])
    return film


def swap(user, kind, replace_id):
    """The next candidate of ``kind`` in place of ``replace_id``, or ``None``
    when that list has run out. The film beneath is recomputed when the first
    card changes, so the caller is handed it too."""
    if kind not in KINDS:
        return None
    idx = get_canon_index()
    seen, _ratings, goal_ids = _member_state(user)
    state = _state(user)
    used = set(state["used"]) | {replace_id}
    cid = _first_unused(state[kind], used, goal_ids)
    if cid is None:
        return None
    used.add(cid)
    state["used"] = sorted(used)
    _save(user, state)
    return {
        "card": _card(cid, kind, idx, seen, state),
        "film": next_film(cid, idx, seen),
    }
