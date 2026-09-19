"""A logged-out visitor of a public member page: can view it, but gets none of
the owner's editing affordances. (The old sign-up pitch toast was retired with
the profile page.)"""

import re

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestAnonymousProfileView:
    def test_anon_can_view_a_public_page(self, member, client):
        resp = client.get(reverse("profile", args=[member.profile_slug]))
        assert resp.status_code == 200  # public member pages are anon-viewable
        assert resp.context["is_owner"] is False

    def test_anon_gets_no_editing_affordances(self, member, client):
        # give the page something to render, so "films stay openable" is a real
        # assertion rather than a vacuous one on an empty page
        from tests.factories import CollectionFilmFactory, UserFilmFactory

        cf = CollectionFilmFactory()
        UserFilmFactory(user=member, film=cf.film)
        body = client.get(
            reverse("profile", args=[member.profile_slug])
        ).content.decode()
        # Scripts and stylesheets carry these names as selector strings; only
        # rendered MARKUP tells us whether a control actually exists on the page.
        markup = re.sub(r"<script.*?</script>", "", body, flags=re.S)
        markup = re.sub(r"<style.*?</style>", "", markup, flags=re.S)
        assert "<button" in markup  # sanity: we did not strip the whole page
        # every write control is owner-only
        assert "data-track-new" not in markup  # create a track
        assert '<div class="trk__addrow"' not in markup  # add a film to a track
        assert "data-cp-goal=" not in markup  # set a goal from the canon table
        assert '<table class="gtab"' not in markup  # the goals table itself
        assert "data-trk-settings" not in markup  # per-track settings
        # ...but films are still openable, so a visitor can log for themselves
        assert "data-film" in markup
