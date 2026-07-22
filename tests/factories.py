"""Model factories for the test suite.

factory_boy builders that kill fixture boilerplate: each factory supplies the
required NOT NULL fields with unique, deterministic defaults so a bare
``FilmFactory()`` always saves cleanly, while any field can be overridden per
call. SubFactory wiring lets a single ``CollectionFilmFactory()`` stand up a
whole Lens -> Collection -> Film chain.
"""

from datetime import date
from decimal import Decimal

import factory
from django.contrib.auth import get_user_model
from django.utils import timezone

from accounts.models import Goal, UserFilm
from catalog.models import Collection, CollectionFilm, Film, Lens


class UserFactory(factory.django.DjangoModelFactory):
    """A member. Pass ``staff=True`` for a console-eligible account."""

    class Meta:
        model = get_user_model()
        skip_postgeneration_save = True

    email = factory.Sequence(lambda n: f"user{n}@example.test")
    is_active = True

    class Params:
        staff = factory.Trait(is_staff=True)

    @classmethod
    def _create(cls, model_class, *args, **kwargs):
        # Route through the custom manager so profile_slug is minted and the
        # password field is left unusable (tests authenticate via force_login).
        return model_class.objects.create_user(**kwargs)


class LensFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Lens
        django_get_or_create = ("slug",)

    name = factory.Sequence(lambda n: f"Lens {n}")
    slug = factory.Sequence(lambda n: f"lens-{n}")
    description = "A lens."


class CollectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Collection

    lens = factory.SubFactory(LensFactory)
    name = factory.Sequence(lambda n: f"Collection {n}")
    slug = factory.Sequence(lambda n: f"collection-{n}")
    description = "A collection."
    is_spine = False


class FilmFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Film

    tmdb_id = factory.Sequence(lambda n: 900000 + n)
    title = factory.Sequence(lambda n: f"Film {n}")
    release_date = date(1960, 1, 1)
    tmdb_synced_at = factory.LazyFunction(timezone.now)


class CollectionFilmFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CollectionFilm

    collection = factory.SubFactory(CollectionFactory)
    film = factory.SubFactory(FilmFactory)


class UserFilmFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = UserFilm

    user = factory.SubFactory(UserFactory)
    film = factory.SubFactory(FilmFactory)
    rating = Decimal("0.5")


class GoalFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Goal

    user = factory.SubFactory(UserFactory)
    collection = factory.SubFactory(CollectionFactory)
