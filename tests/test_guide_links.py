"""/guide: external links open in a new tab; internal links don't."""

import pytest

from ops.models import Faq
from ops.templatetags.cb_markdown import markdown_extlinks
from tests.factories import CollectionFactory


def test_markdown_extlinks_new_tab_for_external_only():
    html = markdown_extlinks("[TMDB](https://www.themoviedb.org/) and [Canon](/canon/)")
    assert 'href="https://www.themoviedb.org/" target="_blank" rel="noopener"' in html
    assert 'href="/canon/">Canon</a>' in html  # internal link untouched (no target)


@pytest.mark.django_db
def test_guide_renders_external_links_in_new_tab(client):
    Faq.objects.create(
        question="Where does data come from?",
        answer="Provided by [TMDB](https://www.themoviedb.org/).",
        order=1,
    )
    body = client.get("/guide/").content.decode()  # /guide is public
    assert 'href="https://www.themoviedb.org/" target="_blank" rel="noopener"' in body


@pytest.mark.django_db
def test_guide_expands_coll_link_token_to_live_name(client):
    # A [[coll:<slug>]] token in a FAQ answer renders as a live-named link, so
    # renaming the collection updates the /guide text automatically.
    CollectionFactory(name="Greatest 250 Films of All Time", slug="gfoat")
    Faq.objects.create(
        question="What's the spine?",
        answer="It's the [[coll:gfoat]] list.",
        order=1,
    )
    body = client.get("/guide/").content.decode()
    assert '<a href="/canon/#/c/gfoat">Greatest 250 Films of All Time</a>' in body
    assert "[[coll:" not in body  # raw token never leaks


@pytest.mark.django_db
class TestFaqUrlFor:
    """``Faq.url_for`` is how the rest of the site links INTO the guide.

    The anchor is a slug minted from the question text, so hardcoding one leaves
    a dead link the day an editor rewords the question — nothing errors, the link
    just stops landing anywhere. Every caller looks it up through here instead.
    """

    def test_it_finds_the_entry_by_a_phrase_in_the_question(self):
        faq = Faq.objects.create(
            question="What is a Cinephilia Score and how is it calculated?",
            answer="It is a sum of square roots.",
        )
        assert Faq.url_for("Cinephilia Score") == f"/guide/#{faq.slug}"

    def test_it_matches_regardless_of_case(self):
        faq = Faq.objects.create(question="What is the CineBrats canon?", answer="x")
        assert Faq.url_for("cinebrats CANON") == f"/guide/#{faq.slug}"

    def test_a_missing_entry_falls_back_to_the_guide_itself(self):
        """A link must still land somewhere useful, never 404."""
        assert Faq.url_for("Nothing Has This Phrase") == "/guide/"

    def test_a_hidden_entry_is_not_linked_to(self):
        """Hidden entries aren't rendered on /guide, so an anchor to one would
        scroll to nothing."""
        Faq.objects.create(question="What is the canon?", answer="x", hidden=True)
        assert Faq.url_for("canon") == "/guide/"
