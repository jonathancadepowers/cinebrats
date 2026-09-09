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
