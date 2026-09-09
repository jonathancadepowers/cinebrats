"""The /settings sections that rewrite their rows wholesale.

Taste, Top Ten and Moments each delete-and-recreate on save, deriving "the
member emptied this" from "no fields arrived". A POST that simply doesn't carry
a section must therefore leave it alone — otherwise saving anything else on the
page silently destroys it. Clearing a section on purpose must still work.
"""

from unittest.mock import patch

import pytest

from accounts.models import Moment, TasteAnswer, TasteQuestion


@pytest.fixture(autouse=True)
def no_tmdb():
    """These sections hydrate their labels from TMDB; the single network
    chokepoint is mocked so the suite stays offline."""
    with patch("catalog.tmdb._get", return_value={}):
        yield


@pytest.fixture
def furnished(member):
    """A member with all three sections filled in."""
    questions = list(TasteQuestion.objects.filter(type=TasteQuestion.Type.FILM)[:6])
    assert len(questions) == 6, "expected the seeded Taste questions"
    TasteAnswer.objects.bulk_create(
        [
            TasteAnswer(user=member, question=q, position=i, answer_tmdb_id=600 + i)
            for i, q in enumerate(questions)
        ]
    )
    member.fav_films = list(range(101, 111))
    member.save(update_fields=["fav_films"])
    Moment.objects.create(
        user=member, position=0, youtube_id="dQw4w9WgXcQ", title="A scene"
    )
    return member


def _state(user):
    user.refresh_from_db()
    return (
        TasteAnswer.objects.filter(user=user).count(),
        len(user.fav_films or []),
        user.moments.count(),
    )


class TestAnUnrelatedSaveLeavesThemAlone:
    def test_saving_only_the_bio_keeps_every_section(self, member_client, furnished):
        """The exact hazard: a profile POST that carries no section fields."""
        assert _state(furnished) == (6, 10, 1)
        r = member_client.post(
            "/settings/", {"form": "profile", "bio": "Just changing my bio."}
        )
        assert r.status_code in (200, 302)
        assert _state(furnished) == (6, 10, 1)
        furnished.refresh_from_db()
        assert furnished.bio == "Just changing my bio."


class TestClearingOnPurposeStillWorks:
    def test_a_submitted_but_empty_section_is_cleared(self, member_client, furnished):
        """Blank fields plus the sentinel means the member emptied it."""
        payload = {"form": "profile", "bio": furnished.bio}
        payload["taste_submitted"] = "1"
        payload["top_ten_submitted"] = "1"
        payload["moments_submitted"] = "1"
        for q in TasteQuestion.objects.all():
            payload[f"tq_{q.id}"] = ""
        for rank in range(1, 11):
            payload[f"fav_{rank}"] = ""
        payload["moment_youtube"] = ""
        payload["moment_title"] = ""
        payload["moment_desc"] = ""
        member_client.post("/settings/", payload)
        assert _state(furnished) == (0, 0, 0)

    def test_a_submitted_section_still_saves_new_answers(self, member_client, member):
        questions = list(TasteQuestion.objects.filter(type=TasteQuestion.Type.FILM)[:6])
        payload = {"form": "profile", "taste_submitted": "1"}
        for i, q in enumerate(questions):
            payload[f"tq_{q.id}"] = str(700 + i)
        member_client.post("/settings/", payload)
        assert TasteAnswer.objects.filter(user=member).count() == 6
