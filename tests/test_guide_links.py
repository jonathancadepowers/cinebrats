"""/guide: external links open in a new tab; internal links don't."""

import pytest

from ops.models import Faq
from ops.templatetags.cb_markdown import markdown_extlinks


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
