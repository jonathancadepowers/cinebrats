import hashlib
import random
import re
import secrets
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.validators import (
    MaxValueValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models, transaction
from django.utils import timezone
from django.utils.text import slugify
from django_countries.fields import CountryField

from accounts.avatars import AVATAR_SLUGS
from catalog.models import Collection, Film


def random_avatar():
    """A random avatar slug — the field default, so a new user is assigned a
    random genre-film avatar at sign-up. Module-level for migration serialization."""
    return random.choice(AVATAR_SLUGS)


# Earliest plausible birth year (upper bound / age gating is enforced in the
# settings form, where "now" is available — a model validator can't track it).
MIN_BIRTH_YEAR = 1900

# Social identifiers are stored as bare handles/ids (never full URLs) so a
# domain change (e.g. twitter.com → x.com) is a one-line display change, not a
# data migration. Blank values skip validation (empty strings are not run
# through validators). The public URL is rebuilt on demand via the properties.
TWITTER_HANDLE_RE = RegexValidator(
    r"^[A-Za-z0-9_]{1,15}$", "Enter a Twitter/X handle (letters, numbers, underscore)."
)
LETTERBOXD_USERNAME_RE = RegexValidator(
    r"^[A-Za-z0-9]{1,32}$", "Enter a Letterboxd username (letters and numbers)."
)
IMDB_NAME_ID_RE = RegexValidator(
    r"^nm\d{1,12}$", "Enter an IMDb person id like nm0000093."
)
YOUTUBE_ID_RE = RegexValidator(
    r"^[A-Za-z0-9_-]{11}$", "Enter an 11-character YouTube video id."
)

# Rating bounds — any 2-decimal value in [0, 1] is allowed (continuous slider).
RATING_MIN = Decimal("0")
RATING_MAX = Decimal("1")

# How many favorite films a user may pin on their profile.
MAX_FAV_FILMS = 10

# Slugs that collide with top-level routes — never auto-assign these as a
# profile_slug (the route would shadow the user's public page). Kept in sync
# with cinebrats/urls.py single-segment paths.
RESERVED_SLUGS = {
    "admin",
    "accounts",
    "canon",
    "logger",
    "home",
    "faq",
    "guide",
    "lab",
    "settings",
    "profile",
    "nav",
    "deco",
    "border",
    "goals",
    "films",
    "static",
    "media",
    "timeline",
    "stats",
}


def base_profile_slug(email):
    """The default profile slug: the text before the ``@`` in the email,
    slugified. Falls back to ``cinephile`` if that yields nothing."""
    local = (email or "").split("@")[0]
    return slugify(local) or "cinephile"


# A member-chosen username is stricter than the auto-minted one: no leading or
# trailing dashes, a floor on length so /a/ isn't claimable, and the same
# reserved-route + uniqueness rules the auto-mint obeys.
PROFILE_SLUG_MIN = 3
PROFILE_SLUG_MAX = 30


def validate_profile_slug(raw, *, user=None):
    """Check a member-supplied username. Returns ``(slug, error)`` — ``error`` is
    None when the username is free and usable, otherwise a sentence to show them.

    The returned ``slug`` is the normalized form (what would actually be saved),
    so a caller can echo it back: the UI shows the member exactly the address
    they are about to get rather than silently rewriting it after the fact.
    """
    from django.contrib.auth import get_user_model

    slug = slugify((raw or "").strip())[:PROFILE_SLUG_MAX].strip("-")
    if not slug:
        return "", "Enter a username — letters, numbers and dashes."
    if len(slug) < PROFILE_SLUG_MIN:
        return slug, f"Too short — use at least {PROFILE_SLUG_MIN} characters."
    if slug in RESERVED_SLUGS:
        return slug, "That one is reserved for a CineBrats page."
    taken = get_user_model().objects.filter(profile_slug=slug)
    if user is not None and user.pk:
        taken = taken.exclude(pk=user.pk)
    if taken.exists():
        return slug, "Someone already has that one."
    return slug, None


class UserManager(BaseUserManager):
    """Email-keyed manager. Replaces Django's username-based ``UserManager``
    since CineBrats identifies users by email (no ``username`` field)."""

    use_in_migrations = True

    def _create_user(self, email, password, **extra_fields):
        if not email:
            raise ValueError("Users must have an email address.")
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")
        return self._create_user(email, password, **extra_fields)


class User(AbstractUser):
    """CineBrats user — identified by email, no username.

    Third-party-only sign-in (Google/Apple via allauth); email is the identity
    and login field. The standard ``AbstractUser`` permission/staff fields are
    kept for /admin and allauth. Always reference via settings.AUTH_USER_MODEL /
    get_user_model(), never by importing this class directly elsewhere.
    """

    username = None
    email = models.EmailField("email address", unique=True)
    # Public profile handle — the page lives at /<profile_slug>. Auto-filled
    # from the email local-part on creation; user-editable later in settings.
    profile_slug = models.SlugField(max_length=50, unique=True, blank=True)
    # Ordered list of TMDB movie IDs (index = rank) the user pins as favorites.
    # These are NOT necessarily catalog films — they're raw TMDB ids, hydrated
    # live (with a short server-side cache) at display time, never persisted as
    # metadata here. Capped at MAX_FAV_FILMS in application code.
    fav_films = models.JSONField(default=list, blank=True)
    # The big header on the user's profile page. Empty → the default
    # "A Record of My Cinephilia" is shown. Length-capped to stay a headline.
    profile_header = models.CharField(max_length=60, blank=True, default="")
    # Short freeform bio shown in the About Me card's right column. Empty →
    # hidden. The card is a fixed-height box that clips rather than scrolls, so
    # this is capped to what fits; the card also line-clamps as a hard backstop
    # (the column narrows on small screens, so no character count alone can
    # guarantee the fit). Editable on /settings.
    BIO_MAX = 160
    bio = models.CharField(max_length=BIO_MAX, blank=True, default="")
    # The genre-film icon shown as this user's avatar (top bar, feeds). Stores an
    # avatars.py slug; validated against that set in the settings view. Plain
    # CharField (not choices) so the set can grow without a migration. New users
    # get a random avatar at sign-up (the callable default runs on create).
    avatar = models.CharField(max_length=24, default=random_avatar)

    # --- "About Me" profile card (all optional) --------------------------------
    # Birth year, not age: age is derived at the presentation layer (we show a
    # coarse "40s" decade, never the exact age). Lower-bounded only; the upper
    # bound / minimum-age gate lives in the settings form.
    birth_year = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MinValueValidator(MIN_BIRTH_YEAR)]
    )
    # Location: canonical ISO 3166-1 country (rendered with name + flag) plus a
    # free-text region/state/province that works for every country without a
    # subdivision table to maintain.
    country = CountryField(blank=True)
    region = models.CharField(max_length=100, blank=True, default="")
    # Socials — stored as bare identifiers, not URLs (see module constants).
    twitter_handle = models.CharField(
        max_length=15, blank=True, default="", validators=[TWITTER_HANDLE_RE]
    )
    letterboxd_username = models.CharField(
        max_length=32, blank=True, default="", validators=[LETTERBOXD_USERNAME_RE]
    )
    imdb_id = models.CharField(
        max_length=12, blank=True, default="", validators=[IMDB_NAME_ID_RE]
    )
    # Personal website — a full URL, stored as-is (unlike the handle fields).
    website_url = models.URLField(blank=True, default="")
    # Whether the user participates in Goals. When off, /canon and the profile
    # hide all goals UI/data for this user.
    goals_enabled = models.BooleanField(default=True)
    # Public by default. When True, the public profile (/<slug>), its shareable
    # score card, and its OG unfurl are visible only to the owner — everyone
    # else gets a 404.
    profile_private = models.BooleanField(default=False)
    # Once the user dismisses the persistent "early beta" notice, it stays dismissed
    # for them everywhere (stored here rather than per-browser localStorage).
    beta_notice_dismissed = models.BooleanField(default=False)
    # We drop a first-party `cb_member` cookie on a signed-in member's device so that
    # when they later return LOGGED OUT they land on the marketing homepage (a
    # re-login nudge) instead of the guest Logger. Members can opt out on /settings;
    # when True we never set the cookie and delete it on their next authenticated
    # request. (Functional cookie — see the /settings copy.)
    member_cookie_disabled = models.BooleanField(default=False)
    # AI Watch Companion (see accounts/companion.py): the chat assistant this
    # member opens a film's prompt in — blank until they choose one — and a
    # standing note about themselves that every prompt carries. Neither is ever
    # sent anywhere by CineBrats; they only shape a link the member opens.
    ai_companion_tool = models.CharField(max_length=20, blank=True, default="")
    ai_companion_note = models.TextField(blank=True, default="")
    # The address of an assistant that is not on the list, for a member whose
    # tool is "custom". Validated by companion.clean_custom_url.
    ai_companion_custom_url = models.CharField(max_length=500, blank=True, default="")
    # "app" when the member wants their assistant's desktop app rather than its
    # website; blank means the website (see accounts.companion.clean_open_in).
    ai_companion_open_in = models.CharField(max_length=8, blank=True, default="")
    # Which of the member-page tabs have had their explainer note dismissed.
    # A list of tab keys rather than a column per tab, so adding a tab needs no
    # migration. Empty = every note shows, which is what a new account gets.
    # /settings can empty it again to bring them all back.
    dismissed_tab_notes = models.JSONField(default=list, blank=True)
    # Master switch for outbound film-log webhooks (see the `webhooks` app). OFF
    # for everyone by default — a user must explicitly enable it AND add a URL on
    # /settings before any ping fires. Gates the whole feature at the send choke
    # point, independent of whether any Webhook rows exist.
    webhooks_enabled = models.BooleanField(default=False)
    # The goals email (accounts.mail_goals): the member's own switch (the
    # one-click unsubscribe sets it), when the last one went, the score it
    # printed (so the next can say how far it moved), and when the "you
    # finished everything" one went (sent once until a new goal is set).
    email_opt_out = models.BooleanField(default=False)
    goal_email_sent_at = models.DateTimeField(null=True, blank=True)
    goal_email_score = models.FloatField(null=True, blank=True)
    goal_email_finished_at = models.DateTimeField(null=True, blank=True)
    # The score-moved email (accounts.mail_sync): at most one a day.
    sync_email_sent_at = models.DateTimeField(null=True, blank=True)
    # Refreshed (throttled) on each authenticated request by ops.LastSeenMiddleware
    # so /admin can show who's currently active. Distinct from ``last_login`` (which
    # only stamps at sign-in) — this tracks ongoing presence.
    last_seen_at = models.DateTimeField(null=True, blank=True, db_index=True)
    # New-user onboarding progress — a small integer state machine:
    #   0  brand-new visitor, not signed in, fewer than 10 films logged
    #   1  logged 10+ films, not yet signed in
    #   2  signed in — shows the one-time "Welcome" toast (Canon / Logger links)
    #   3  dismissed the welcome toast (terminal)
    # States 0 and 1 are ANONYMOUS and never live in the DB — they're tracked in a
    # browser cookie (guests have no user row). The DB field therefore only ever
    # holds 2 or 3, and the range is enforced to exactly that: a freshly created
    # account starts at 2 (default) so the welcome toast shows once; dismissing it
    # sets 3. The 2..3 bound is enforced by validators (forms/admin) AND a DB check
    # constraint (see Meta) — so a real account can never be parked in an
    # anonymous-only state.
    onboarding_state = models.PositiveSmallIntegerField(
        default=2, validators=[MinValueValidator(2), MaxValueValidator(3)]
    )

    # --- AI features (rate-limited) --------------------------------------------
    # Last time this user consumed an AI feature (e.g. goal recommendation). Drives
    # the per-user rate limit — the allowance-per-24h is the `ai_uses_per_day`
    # Setting. UTC (see the project time rule). Null = never used.
    last_ai_use_at = models.DateTimeField(null=True, blank=True)

    # --- Taste answers (the /logger onboarding three questions) -----------------
    # Persisted so members can review/edit them and so future AI features can reuse
    # them. Free-text (not choices) so the option sets can evolve without migrations.
    taste_foreign = models.CharField(max_length=20, blank=True, default="")
    taste_oldest_decade = models.CharField(max_length=12, blank=True, default="")
    # The multi-select "Collection types" preference — a list of labels.
    taste_collection_types = models.JSONField(default=list, blank=True)

    def ai_next_available_at(self):
        """When this user may next use an AI feature, or ``None`` if available now.
        Allowance is the ``ai_uses_per_day`` Setting; with a single last-used
        timestamp we enforce it as an evenly-spaced cooldown of 24h / N."""
        if not self.last_ai_use_at:
            return None
        from ops.models import Setting

        try:
            per_day = int(Setting.get("ai_uses_per_day", "1") or 1)
        except (TypeError, ValueError):
            per_day = 1
        per_day = max(1, per_day)
        nxt = self.last_ai_use_at + timezone.timedelta(hours=24) / per_day
        return nxt if nxt > timezone.now() else None

    def ai_available(self):
        return self.ai_next_available_at() is None

    @property
    def age_decade(self):
        """A coarse, privacy-preserving age label like ``"40s"`` derived from
        ``birth_year`` (never the exact age). Empty when no birth year is set."""
        if not self.birth_year:
            return ""
        age = timezone.now().year - self.birth_year
        if age < 0:
            return ""
        return f"{(age // 10) * 10}s"

    @property
    def twitter_url(self):
        return f"https://x.com/{self.twitter_handle}" if self.twitter_handle else ""

    @property
    def letterboxd_url(self):
        return (
            f"https://letterboxd.com/{self.letterboxd_username}/"
            if self.letterboxd_username
            else ""
        )

    @property
    def imdb_url(self):
        return f"https://www.imdb.com/name/{self.imdb_id}/" if self.imdb_id else ""

    class Meta(AbstractUser.Meta):
        constraints = [
            # Only the two logged-in states (2, 3) are valid for a persisted user;
            # 0/1 are anonymous cookie-only states with no DB row.
            models.CheckConstraint(
                check=models.Q(onboarding_state__gte=2)
                & models.Q(onboarding_state__lte=3),
                name="onboarding_state_2_3",
            ),
        ]

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    objects = UserManager()

    def _unique_profile_slug(self, base):
        """``base`` with a numeric suffix appended until it's free (and not a
        reserved route). Excludes self so re-saves don't collide."""
        base = (base or "cinephile")[:50]
        slug, n = base, 2
        Model = type(self)
        while (
            slug in RESERVED_SLUGS
            or Model.objects.exclude(pk=self.pk).filter(profile_slug=slug).exists()
        ):
            suffix = f"-{n}"
            slug = f"{base[: 50 - len(suffix)]}{suffix}"
            n += 1
        return slug

    # A member is known by their USERNAME (``profile_slug``) and nothing else.
    # ``first_name`` / ``last_name`` are inherited columns that are never
    # written (every write path stopped, and a data migration blanked what had
    # been stored), so the stock name accessors answer with the username —
    # anything that still asks for "the member's name" gets the right thing.
    @property
    def display_name(self):
        return self.profile_slug

    def get_full_name(self):
        return self.profile_slug

    def get_short_name(self):
        return self.profile_slug

    def save(self, *args, **kwargs):
        if not self.profile_slug:
            self.profile_slug = self._unique_profile_slug(base_profile_slug(self.email))
        super().save(*args, **kwargs)


class UserFilm(models.Model):
    """A film a user has logged as seen, with an optional resonance rating.

    ``rating`` is a single 0–1 decimal that captures how much the user AGREES
    with the consensus that the film is good/important — deliberately NOT a
    quality score (every film in CineBrats is already widely respected). The
    anchors:

        0.0  Did not resonate or respect      (far left / lowest)
        0.5  Resonated and respected          (dead center)
        1.0  Deep resonance and respect        (far right / highest)

    The UI is a continuous slider from 0 to 1; the user can land on any value to
    two decimals (e.g. 0.11). The DB stores it as ``numeric(3, 2)`` and the
    ``rating_0_1`` check constraint enforces the 0–1 range (Postgres CHECK
    constraints pass on NULL, so this holds even though rating is nullable).
    It's decoupled from the CineBrats score (pure personal expression); "seen"
    is the load-bearing fact that drives scoring/badges elsewhere.

    ``rating`` is normally required — every UI path that lets a member log a
    film themselves collects one. The one exception is a Letterboxd import: a
    film watched but never rated there is still logged (so it counts as seen),
    just with no rating, exactly as if the member had never rated it here.
    Every rating-consuming read site must treat ``None`` as "not yet rated",
    the same way it already treats an unseen film.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="films_seen",
    )
    film = models.ForeignKey(
        Film,
        on_delete=models.CASCADE,
        related_name="seen_by",
    )
    rating = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(1)],
    )
    # WHEN THE MEMBER TOLD US (UTC, per project time rules). Set on insert only.
    # This is the moment the score moved, so it is what the Scoring Timeline and a
    # Collection's "completion date" read — never the watch date, which can be
    # any day in the past.
    log_date = models.DateTimeField(default=timezone.now, editable=False)
    # WHEN THEY ACTUALLY SAW IT — a calendar day, not a timestamp, because that is
    # all anyone can honestly report about a film they watched years ago. Defaults
    # to the day they logged it (every UI path sets it), and is editable forever
    # from the film modal.
    #
    # NULL means "seen, but I don't remember when" — the film still counts as seen
    # and still scores, it just has no place in a chronological diary, so the
    # Activity feed groups those separately. There is no ``backdated`` flag: a
    # backdated film IS one with no watch date.
    watch_date = models.DateField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "film"], name="unique_user_film"),
            models.CheckConstraint(
                check=models.Q(rating__gte=RATING_MIN)
                & models.Q(rating__lte=RATING_MAX),
                name="rating_0_1",
            ),
        ]

    def __str__(self):
        return f"{self.user} saw {self.film}"


class Goal(models.Model):
    """A user's declared intent to become an expert in (complete) a Collection.

    A goal records only the target. Achievement, progress, and "expert" status
    are computed (did the user see every film in the Collection — the same
    computation that grants the Badge), never stored.

    Max 3 goals per user — enforced in application code (the goal-creation
    view), not the database, since a per-user row-count cap can't be expressed
    as a column constraint. To add a 4th, the user must delete one (no
    inactive/archived state).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="goals",
    )
    collection = models.ForeignKey(
        Collection,
        on_delete=models.CASCADE,
        related_name="goals",
    )
    # When the goal was set (UTC).
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    # The fixed 1..MAX_GOALS slot this goal occupies in the "My Goals" strip. A
    # goal holds its slot until released; removing it leaves that slot EMPTY and
    # the others don't shift. A new goal fills the lowest free slot. This has to
    # be stored (not derived) because a deleted goal's gap can't be reconstructed
    # from the surviving goals alone.
    slot = models.PositiveSmallIntegerField(default=1)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "collection"], name="unique_user_goal"
            ),
            models.UniqueConstraint(
                fields=["user", "slot"], name="unique_user_goal_slot"
            ),
        ]

    def __str__(self):
        return f"{self.user} → {self.collection}"


class TasteQuestion(models.Model):
    """A pre-defined question a user may choose to answer on their "Home" page's
    Taste component (e.g. "The single best film I've ever seen").

    ``type`` drives which image renders for the answer, and what the answer points
    at:

        film      — a TMDB film; only the movie id is stored
                    (``TasteAnswer.answer_tmdb_id``) and hydrated live at display
                    time (per the favorites convention — no metadata cached). The
                    film's poster is shown. Any film qualifies, canon or not.
        director  — a TMDB person; only the person id is stored
                    (``TasteAnswer.answer_person_tmdb_id``) and hydrated live. A
                    collage of that director's films' posters is shown.

    Curated editorial data (seed via migration / admin). ``is_active`` gates
    whether a question is available for users to choose. The order questions
    appear on a member's Home page is per-user, not global — set on each
    ``TasteAnswer.position``. Retiring is a hard delete — the FK cascades away
    answers that pointed at it (never the user).
    """

    class Type(models.TextChoices):
        FILM = "film", "Film (poster)"
        DIRECTOR = "director", "Director (poster collage)"

    question = models.CharField(max_length=120)
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.FILM)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["question"]

    def __str__(self):
        return self.question


class TasteAnswer(models.Model):
    """One Taste question a user has chosen to answer on their Home page, plus the
    answer (an "Option B" join — the chosen questions ARE these rows).

    Exactly one of ``answer_tmdb_id`` (a TMDB movie id, for FILM questions) /
    ``answer_person_tmdb_id`` (a TMDB person id, for DIRECTOR questions) is set —
    enforced by a check constraint. Only the id is stored; name/poster/collage are
    hydrated live at display time (favorites convention — no metadata cached).
    ``position`` is the slot (0..4) on the Home page. Max 5 answers per user is
    enforced in application code, not the DB (a per-user row-count cap can't be a
    column constraint — same reasoning as the Goal cap).
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="taste_answers",
    )
    question = models.ForeignKey(
        TasteQuestion,
        on_delete=models.CASCADE,
        related_name="answers",
    )
    position = models.PositiveSmallIntegerField(default=0)
    # TMDB movie id (question.type == FILM). Null for director answers.
    answer_tmdb_id = models.PositiveIntegerField(null=True, blank=True)
    # TMDB person id (question.type == DIRECTOR). Null for film answers.
    answer_person_tmdb_id = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "question"], name="unique_user_taste_question"
            ),
            models.CheckConstraint(
                check=(
                    models.Q(answer_tmdb_id__isnull=False)
                    & models.Q(answer_person_tmdb_id__isnull=True)
                )
                | (
                    models.Q(answer_tmdb_id__isnull=True)
                    & models.Q(answer_person_tmdb_id__isnull=False)
                ),
                name="taste_answer_one_target",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.question}"


class Moment(models.Model):
    """A single "Moment" a user pins to their Home page — a favorite clip: a
    YouTube video plus a title. Free-form, user-authored content (unlike
    TasteQuestion, there is no admin-curated menu to pick from). There is no
    note under the title — the clip and its name are the whole statement.

    Only the YouTube id is stored; the embed/thumbnail URLs are built at display
    time (same store-the-id-hydrate-live convention as favorites/taste answers).
    ``position`` orders the moments on the page (a sanctioned stored display-order
    column). Max ``accounts.views.MAX_MOMENTS`` per user is enforced in application
    code, not the DB — a per-user row-count cap can't be a column constraint (same
    reasoning as the Goal / TasteAnswer caps). Unlike My Top Ten, Moments are
    optional and any count up to the cap is valid.
    """

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="moments",
    )
    youtube_id = models.CharField(max_length=20, validators=[YOUTUBE_ID_RE])
    title = models.CharField(max_length=120)
    position = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position"]

    def __str__(self):
        return f"{self.user} — {self.title}"


class MagicLinkToken(models.Model):
    """A single-use, one-hour passwordless sign-in link.

    The raw token is emailed to the user and is **never stored** — only its
    SHA-256 hash lives in the DB, so a database leak can't be replayed into a
    live link. The row also carries the guest's locally-rated films/goals/taste
    answers (captured at request time) so the sign-in works even when the link
    is opened in a *different* browser than the one they rated in — the payload
    is applied server-side on verify, then re-applied idempotently by the usual
    client-side flush if it happens to be the same browser.

    No password is ever collected; clicking a valid link creates the account (if
    new) and logs the user in. Identity stays the surrogate ``User.id`` — email
    is only the match key / login label (see CLAUDE.md).
    """

    TTL = timedelta(hours=1)

    email = models.EmailField()
    token_hash = models.CharField(max_length=64, unique=True)
    # Where to land after sign-in — validated to a same-host relative path at
    # issue time (open-redirect guard). Defaults to the canon browse page.
    next_url = models.CharField(max_length=255, default="/canon/")
    # {films: {film_id: rating}, goals: [collection_id], paired: bool, answers: {}}
    guest_payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["email", "created_at"])]

    def __str__(self):
        state = "used" if self.used_at else ("expired" if self.is_expired else "active")
        return f"magic link · {self.email} · {state}"

    @staticmethod
    def _hash(raw):
        return hashlib.sha256((raw or "").encode()).hexdigest()

    @property
    def is_expired(self):
        return timezone.now() >= self.created_at + self.TTL

    @classmethod
    def issue(cls, email, *, next_url="/canon/", guest_payload=None):
        """Mint a token for ``email``. Returns ``(instance, raw_token)`` — the raw
        token goes only into the emailed link; the DB keeps just its hash."""
        raw = secrets.token_urlsafe(32)
        obj = cls.objects.create(
            email=(email or "").strip().lower(),
            token_hash=cls._hash(raw),
            next_url=next_url or "/canon/",
            guest_payload=guest_payload or {},
        )
        return obj, raw

    @classmethod
    def peek(cls, raw):
        """Validate a token WITHOUT burning it. Returns the row if it's still
        usable (found, unused, unexpired), else ``None``. Used by the GET confirm
        page so an email scanner's prefetch can't consume the link before the
        human clicks — only ``consume`` (on POST) burns it."""
        if not raw:
            return None
        obj = cls.objects.filter(token_hash=cls._hash(raw)).first()
        if obj is None or obj.used_at is not None or obj.is_expired:
            return None
        return obj

    @classmethod
    def consume(cls, raw):
        """Atomically validate + burn a token. Returns the row on success, else
        ``None`` (unknown / already used / expired). Row-locked so a double click
        can't sign in twice off one link."""
        if not raw:
            return None
        h = cls._hash(raw)
        with transaction.atomic():
            obj = cls.objects.select_for_update().filter(token_hash=h).first()
            if obj is None or obj.used_at is not None or obj.is_expired:
                return None
            obj.used_at = timezone.now()
            obj.save(update_fields=["used_at"])
            return obj


class LetterboxdImport(models.Model):
    """One run of a member's Letterboxd data-export import — progress-tracked
    so ``/settings`` can poll a rich status modal. Runs on a background thread
    (see ``accounts.letterboxd``), the same in-process pattern the AI pipeline
    and auteur tooling use; there is no reaper yet, so a dyno restart mid-run
    kills it (same documented limitation as the auteur tooling).

    A film Letterboxd already has a CineBrats log for is left untouched — the
    CineBrats rating wins (a real skip). A film watched but never rated on
    Letterboxd IS still imported (counted as seen, scored if it's in the
    canon) — just with no rating, rather than a guessed one. Both cases are
    recorded in ``skipped_rows`` (each tagged with a ``reason``) so the member
    can download a CSV afterward — the first to see what was left alone, the
    second as a follow-up list of films worth rating themselves.

    Every list the member CREATED on Letterboxd (found under ``lists/*.csv``
    in the export — never their liked/saved lists) is also turned into a
    matching CineBrats ``tracks.Track``, one per list, films in the same
    order (``is_ranked=True``). Matched by title against the member's
    existing Tracks first, so a re-import reuses rather than duplicates one.
    Best-effort against the ``tracks`` app's per-user/per-track caps — hitting
    one simply stops creating further Tracks/films rather than failing the
    whole import (see ``accounts.letterboxd.run_import``).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="letterboxd_imports",
    )
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    # Live progress for the polling modal.
    step = models.CharField(max_length=120, blank=True, default="")
    total = models.PositiveIntegerField(default=0)
    processed = models.PositiveIntegerField(default=0)
    imported = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)  # already logged in CineBrats
    no_rating = models.PositiveIntegerField(
        default=0
    )  # imported anyway, just with no rating (watched, never rated on Letterboxd)
    unresolved = models.PositiveIntegerField(default=0)  # no TMDB match found

    # Progress for the second phase: turning Letterboxd lists into Tracks.
    lists_total = models.PositiveIntegerField(default=0)  # lists found in the export
    lists_processed = models.PositiveIntegerField(default=0)
    lists_imported = models.PositiveIntegerField(
        default=0
    )  # Tracks created or matched from those lists

    error = models.TextField(blank=True, default="")

    # The star-to-0–1 mapping this run used (``normalize_rating_map``). Kept so
    # the Letterboxd sync can convert ratings the way the member chose to.
    rating_map = models.JSONField(default=dict, blank=True)

    # Every film worth a follow-up look — left out (already logged), or
    # imported with no rating — recorded here (each row tagged with a
    # "reason"). The CSV report is built from this on demand, never stored as
    # a file.
    skipped_rows = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.user} Letterboxd import ({self.status})"


class PendingLetterboxdImport(models.Model):
    """A guest's Letterboxd export, parsed and held until they have an account.

    The ``/onboarding`` wizard lets a visitor upload their export BEFORE signing
    up. The zip is parsed on the spot (``accounts.letterboxd.parse_export`` /
    ``parse_lists``) and the result — every film record and every list, plus
    the rating mapping they chose — is stored here as one JSON ``payload``.
    The archive itself is never kept. The visitor's browser holds only the
    opaque ``token``; when their account is created, ``apply_guest_import``
    claims the row (``accounts.letterboxd.claim_pending``) and feeds the payload
    into the exact same ``run_import`` the ``/settings`` upload uses, so the
    write path is identical either way.

    A row is claimed at most once (row-locked, ``claimed_by`` set), then points
    at the ``LetterboxdImport`` run it became. Unclaimed rows are swept by
    ``purge_pending_letterboxd_imports`` after ``UNCLAIMED_TTL_DAYS``.
    """

    UNCLAIMED_TTL_DAYS = 14

    token = models.CharField(max_length=64, unique=True, editable=False)
    payload = models.JSONField()
    rating_map = models.JSONField(default=dict, blank=True)
    film_count = models.PositiveIntegerField(default=0)
    list_count = models.PositiveIntegerField(default=0)
    # A Letterboxd username the guest connected on /letterboxd/ (its feed was
    # read to check it). Claiming the row connects it (accounts.letterboxd_sync).
    # A row may hold a username and no export at all.
    sync_username = models.CharField(max_length=60, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    claimed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="claimed_letterboxd_imports",
    )
    claimed_at = models.DateTimeField(null=True, blank=True)
    import_row = models.ForeignKey(
        LetterboxdImport,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        state = f"claimed by {self.claimed_by}" if self.claimed_by_id else "unclaimed"
        return f"Pending Letterboxd import ({self.film_count} films, {state})"

    @staticmethod
    def new_token():
        return secrets.token_urlsafe(32)


LETTERBOXD_SYNC_USERNAME_RE = re.compile(r"^[a-z0-9_]{1,60}$")


class LetterboxdConnection(models.Model):
    """A member's Letterboxd username, read once a day through its public diary
    RSS feed (``accounts.letterboxd_sync``) so films logged on Letterboxd are
    logged here on their own. One per member; disconnecting deletes the row.

    ``last_entry_at`` is the publication time of the newest feed entry applied:
    the cursor, so a run only applies what is new. It is the entry's pubDate
    rather than its watched date, since a diary entry can be backdated.
    ``not_found_runs`` counts feed 404s in a row; at ``BROKEN_AFTER`` the row
    turns ``broken`` and is never polled again until the member reconnects."""

    BROKEN_AFTER = 3

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        BROKEN = "broken", "Broken"
        PAUSED = "paused", "Paused"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="letterboxd_connection",
    )
    username = models.CharField(max_length=60)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.ACTIVE
    )
    connected_at = models.DateTimeField(default=timezone.now)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_entry_at = models.DateTimeField(null=True, blank=True)
    last_error = models.CharField(max_length=200, blank=True, default="")
    not_found_runs = models.PositiveSmallIntegerField(default=0)
    films_synced = models.PositiveIntegerField(default=0)
    # The films the most recent run logged here for the first time (Film ids).
    last_run_film_ids = models.JSONField(default=list, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "last_synced_at"])]

    def __str__(self):
        return f"{self.username} ({self.status})"

    @property
    def feed_url(self):
        return f"https://letterboxd.com/{self.username}/rss/"


class SyncNotice(models.Model):
    """The toast a member sees on their next visit after a Letterboxd sync
    logged films and raised their score: "Synced 3 films from Letterboxd.
    +4.12." Sticky until dismissed (``acknowledged_at``). Runs that land
    before it is dismissed add to the same notice rather than stacking."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="sync_notices",
    )
    films = models.PositiveIntegerField(default=0)
    points = models.FloatField(default=0.0)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["user", "acknowledged_at"])]

    def __str__(self):
        return f"{self.user}: {self.films} film(s), +{self.points:.2f}"
