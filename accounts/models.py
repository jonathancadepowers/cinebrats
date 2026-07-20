from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

from catalog.models import Collection, Film

# Rating bounds — any 2-decimal value in [0, 1] is allowed (continuous slider).
RATING_MIN = Decimal("0")
RATING_MAX = Decimal("1")

# How many favorite films a user may pin on their profile.
MAX_FAV_FILMS = 10

# Slugs that collide with top-level routes — never auto-assign these as a
# profile_slug (the route would shadow the user's public page). Kept in sync
# with cinebrats/urls.py single-segment paths.
RESERVED_SLUGS = {
    "admin", "accounts", "canon", "logger", "home", "faq", "lab", "settings",
    "profile", "nav", "deco", "border", "goals", "films", "static", "media",
}


def base_profile_slug(email):
    """The default profile slug: the text before the ``@`` in the email,
    slugified. Falls back to ``cinephile`` if that yields nothing."""
    local = (email or "").split("@")[0]
    return slugify(local) or "cinephile"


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
    # A short critic-shorthand description of the user's taste ("My Cinematic
    # Aesthetic"), articulated by an LLM from the user's Top Ten (fav_films).
    cinematic_aesthetic = models.TextField(blank=True, default="")
    # When True, the aesthetic is auto-generated (and regenerated) from the Top
    # Ten. Editing the text on /settings flips this to False (manual mode); the
    # user can toggle it back on, which regenerates immediately.
    cinematic_aesthetic_auto = models.BooleanField(default=True)
    # The big header on the user's profile page. Empty → the default
    # "A Record of My Cinephilia" is shown. Length-capped to stay a headline.
    profile_header = models.CharField(max_length=60, blank=True, default="")
    # Whether the user participates in Goals. When off, /canon and the profile
    # hide all goals UI/data for this user.
    goals_enabled = models.BooleanField(default=True)
    # New-user onboarding progress. An integer state, 0–5 only. A freshly
    # created user starts at 1 (the first onboarding step). Steps: 1 rank films,
    # 2 set goals, 3 explore (profile/settings toast), 4 same toast but closeable
    # (after first own-profile visit), 5 dismissed (toast gone). Range enforced by
    # a validator (forms/admin) and a DB check constraint (see Meta). Adjustable
    # in /settings.
    onboarding_state = models.PositiveSmallIntegerField(
        default=1, validators=[MaxValueValidator(5)]
    )

    def advance_onboarding(self, from_state):
        """Move to the next onboarding step, but only when currently at exactly
        ``from_state`` — so steps advance in order and never regress."""
        if self.onboarding_state == from_state and from_state < 3:
            self.onboarding_state = from_state + 1
            self.save(update_fields=["onboarding_state"])

    class Meta(AbstractUser.Meta):
        constraints = [
            models.CheckConstraint(
                check=models.Q(onboarding_state__gte=0) & models.Q(onboarding_state__lte=5),
                name="onboarding_state_0_5",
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
        while (slug in RESERVED_SLUGS
               or Model.objects.exclude(pk=self.pk).filter(profile_slug=slug).exists()):
            suffix = f"-{n}"
            slug = f"{base[:50 - len(suffix)]}{suffix}"
            n += 1
        return slug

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
    ``rating_0_1`` check constraint enforces the 0–1 range. Rating is required.
    It's decoupled from the CineBrats score (pure personal expression); "seen"
    is the load-bearing fact that drives scoring/badges elsewhere.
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
        validators=[MinValueValidator(0), MaxValueValidator(1)],
    )
    # When the film was first logged (UTC, per project time rules). Set on
    # insert only. A Collection's "completion date" = the latest created_at
    # among its films. Added after launch, so pre-existing rows backfill to the
    # migration time (historical dates are approximate; accurate going forward).
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "film"], name="unique_user_film"),
            models.CheckConstraint(
                check=models.Q(rating__gte=RATING_MIN) & models.Q(rating__lte=RATING_MAX),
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
