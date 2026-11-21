"""The AI Watch Companion: the prompt a Watch Guide hands to a member's own AI
tool, the tool and standing note they choose, and the two places they set them."""

import datetime
import html as html_lib
import json
import re
from urllib.parse import parse_qs, urlparse

import pytest
from django.urls import reverse

from accounts import companion
from tests.factories import CollectionFilmFactory, FilmFactory, UserFactory

pytestmark = pytest.mark.django_db


def _film(**kw):
    kw.setdefault("title", "The Leopard")
    kw.setdefault("release_date", datetime.date(1963, 3, 27))
    film = FilmFactory(**kw)
    CollectionFilmFactory(film=film)
    return film


def _button(client, film):
    """The robot button's attributes, as the page will read them."""
    html = client.get(reverse("watch_guide_fragment", args=[film.tmdb_id])).json()[
        "html"
    ]
    tag = re.search(r"<button[^>]*data-wc-open[^>]*>", html, re.S).group(0)
    return {
        k: html_lib.unescape(v) for k, v in re.findall(r'(data-[a-z-]+)="([^"]*)"', tag)
    }


class TestThePrompt:
    def test_it_names_the_film_and_sets_the_rules(self):
        text = companion.compose(_film())
        assert "The Leopard (1963)" in text
        assert "right now" in text
        assert "things I don't understand" in text
        # The three rules the member asked for.
        assert "No spoilers" in text and "how far into the film I am" in text
        assert "Don't make anything up" in text
        assert "reasonably concise" in text
        assert "About me" not in text

    def test_a_standing_note_is_folded_in_between_the_rules_and_the_sign_off(self):
        text = companion.compose(
            _film(), "I live in Texas.  I am 44.\nI speak English."
        )
        assert (
            "About me, so you can pitch your answers: I live in Texas. I am 44. I speak English."
            in text
        )
        assert (
            text.index("reasonably concise")
            < text.index("About me")
            < text.index("Ready")
        )

    def test_the_parts_the_page_joins_are_the_whole_prompt(self):
        film = _film()
        p = companion.prompt_parts(film)
        assert p["head"] + p["tail"] == companion.compose(film)
        assert p["head"] + p["about"] + "x" + p["tail"] == companion.compose(film, "x")

    def test_a_note_is_bounded(self):
        assert len(companion.clean_note("a" * 5000)) == companion.NOTE_MAX
        assert companion.clean_note(None) == ""

    def test_only_the_title_and_year_identify_the_film(self):
        film = _film(
            director="Luchino Visconti", overview="A prince watches his world end."
        )
        text = companion.compose(film)
        assert "Visconti" not in text
        assert "prince" not in text


class TestTheToolsOnOffer:
    def test_the_five_assistants_in_order(self):
        assert companion.TOOL_KEYS == ("claude", "chatgpt", "gemini", "mistral", "grok")

    @pytest.mark.parametrize(
        ("key", "host", "path"),
        [
            ("claude", "claude.ai", "/new"),
            ("chatgpt", "chatgpt.com", "/"),
            ("mistral", "chat.mistral.ai", "/chat"),
            ("grok", "grok.com", "/"),
        ],
    )
    def test_a_link_carries_the_whole_prompt_intact(self, key, host, path):
        prompt = 'Line one & two?\n"Quoted" — 100% #1'
        url = urlparse(companion.launch_url(key, prompt))
        assert (url.scheme, url.netloc, url.path) == ("https", host, path)
        assert parse_qs(url.query)["q"] == [prompt]

    def test_gemini_takes_no_prompt_in_its_link(self):
        assert (
            companion.launch_url("gemini", "anything")
            == "https://gemini.google.com/app"
        )
        assert companion.tool("gemini")["prefill"] is None

    def test_an_unknown_tool_goes_nowhere(self):
        assert companion.launch_url("hal9000", "x") == ""


class TestTheToolbarButton:
    def test_it_carries_the_prompt_the_tools_and_the_viewers_choices(self, client):
        member = UserFactory(ai_companion_tool="claude", ai_companion_note="I am 44.")
        client.force_login(member)
        film = _film()
        b = _button(client, film)

        assert b["data-film-title"] == "The Leopard"
        assert b["data-head"] + b["data-about"] + "I am 44." + b[
            "data-tail"
        ] == companion.compose(film, "I am 44.")
        assert b["data-tool"] == "claude"
        assert b["data-note"] == "I am 44."
        assert json.loads(b["data-tools"]) == list(companion.TOOLS)
        assert b["data-save-url"] == reverse("ai_companion_save")
        assert int(b["data-note-max"]) == companion.NOTE_MAX

    def test_it_is_not_a_film_modal_trigger(self, client):
        """REGRESSION: the button carried the film's name as ``data-film``,
        which is the shared film modal's own trigger — so clicking the robot
        opened the film modal underneath the companion."""
        client.force_login(UserFactory())
        assert "data-film" not in _button(client, _film())

    def test_a_member_who_has_not_chosen_carries_blanks(self, client):
        client.force_login(UserFactory())
        b = _button(client, _film())
        assert b["data-tool"] == ""
        assert b["data-note"] == ""

    def test_the_cell_is_labelled_and_sits_in_the_facts_row(self, client):
        client.force_login(UserFactory())
        html = client.get(
            reverse("watch_guide_fragment", args=[_film().tmdb_id])
        ).json()["html"]
        row = html.split('class="coll__meta"')[1].split("</details>")[0]
        assert (
            '<span class="cmeta__label">AI Watch Companion</span>'
            in row.split("data-wg-section")[0]
        )

    def test_a_title_with_markup_cannot_break_out_of_the_button(self, client):
        client.force_login(UserFactory(ai_companion_note='"><script>x</script>'))
        film = _film(title='Evil "Film" <b>')
        raw = client.get(reverse("watch_guide_fragment", args=[film.tmdb_id])).json()[
            "html"
        ]
        assert "<script>x</script>" not in raw
        b = _button(client, film)
        assert b["data-film-title"] == 'Evil "Film" <b>'
        assert b["data-note"] == '"><script>x</script>'


class TestSavingFromTheModal:
    url = "/settings/ai-companion/"

    def test_it_stores_the_tool_and_a_tidied_note(self, client):
        member = UserFactory()
        client.force_login(member)
        resp = client.post(
            self.url, {"tool": "grok", "note": "  In Texas.\n\n Aged 44. "}
        )
        assert resp.json() == {
            "ok": True,
            "tool": "grok",
            "custom_url": "",
            "note": "In Texas. Aged 44.",
            "open_in": "",
        }
        member.refresh_from_db()
        assert (member.ai_companion_tool, member.ai_companion_note) == (
            "grok",
            "In Texas. Aged 44.",
        )

    def test_an_unknown_tool_is_refused_and_nothing_changes(self, client):
        member = UserFactory(ai_companion_tool="claude", ai_companion_note="kept")
        client.force_login(member)
        resp = client.post(self.url, {"tool": "hal9000", "note": "new"})
        assert resp.status_code == 400
        assert resp.json()["ok"] is False
        member.refresh_from_db()
        assert (member.ai_companion_tool, member.ai_companion_note) == (
            "claude",
            "kept",
        )

    def test_a_blank_tool_clears_the_choice(self, client):
        member = UserFactory(ai_companion_tool="claude")
        client.force_login(member)
        assert client.post(self.url, {"tool": "", "note": ""}).json()["ok"] is True
        member.refresh_from_db()
        assert member.ai_companion_tool == ""

    def test_it_is_for_members_and_only_by_post(self, client):
        assert client.post(self.url, {"tool": "claude"}).status_code == 302
        client.force_login(UserFactory())
        assert client.get(self.url).status_code == 405

    def test_one_member_cannot_touch_anothers_choice(self, client):
        other = UserFactory(ai_companion_tool="gemini")
        client.force_login(UserFactory())
        client.post(self.url, {"tool": "grok", "note": ""})
        other.refresh_from_db()
        assert other.ai_companion_tool == "gemini"


def _card(**fields):
    """What the page's one Save button posts for the companion card: the
    profile form, the section's sentinel, and its fields."""
    return {"form": "profile", "ai_companion_submitted": "1", **fields}


class TestTheSettingsCard:
    def test_it_is_saved_by_the_pages_one_save_button(self, client):
        """No card on /settings has a Save button of its own."""
        client.force_login(UserFactory())
        page = client.get("/settings/").content.decode()
        card = page.split('id="ai-companion"')[1].split("</section>")[0]
        assert "<form" not in card and 'type="submit"' not in card
        assert (
            '<input type="hidden" name="ai_companion_submitted" value="1" '
            'form="profile-form">' in card
        )
        for name in ("tool", "open_in", "custom_url", "note"):
            assert f'name="ai_companion_{name}" form="profile-form"' in card
        # The one Save button on the page, and the form it submits.
        assert page.count('type="submit" form="profile-form"') == 1
        assert '<form class="set-multi" id="profile-form"' in page

    def test_a_refused_card_says_why_and_is_not_called_saved(self, client):
        member = UserFactory()
        client.force_login(member)
        resp = client.post("/settings/", _card(ai_companion_tool="custom"), follow=True)
        said = [str(m) for m in resp.context["messages"]]
        assert said == ["Enter the web address of your own AI tool."]
        member.refresh_from_db()
        assert member.ai_companion_tool == ""

    def test_it_shows_the_members_choice_and_note(self, client):
        client.force_login(
            UserFactory(ai_companion_tool="mistral", ai_companion_note="I am 44.")
        )
        body = client.get("/settings/").content.decode()
        card = body.split('id="ai-companion"')[1].split("</section>")[0]
        assert "AI Watch Companion" in card
        assert '<option value="mistral" selected>Le Chat (Mistral)</option>' in card
        assert ">I am 44.</textarea>" in card
        for key in companion.TOOL_KEYS:
            assert f'<option value="{key}"' in card

    def test_saving_the_card_stores_it(self, client):
        member = UserFactory()
        client.force_login(member)
        resp = client.post(
            "/settings/",
            _card(ai_companion_tool="chatgpt", ai_companion_note="In Texas."),
        )
        assert resp.status_code == 302
        member.refresh_from_db()
        assert (member.ai_companion_tool, member.ai_companion_note) == (
            "chatgpt",
            "In Texas.",
        )

    def test_saving_another_part_of_settings_leaves_it_alone(self, client):
        """The trap this page has fallen into before: a form that did not carry
        a section wiping it."""
        member = UserFactory(ai_companion_tool="claude", ai_companion_note="kept")
        client.force_login(member)
        client.post("/settings/", {"form": "profile", "bio": "hello"})
        client.post("/settings/", {"form": "webhooks_enabled"})
        member.refresh_from_db()
        assert (member.ai_companion_tool, member.ai_companion_note) == (
            "claude",
            "kept",
        )


class TestTheModalOnTheMemberPage:
    def test_a_member_changes_their_tool_in_settings_a_visitor_in_place(self, client):
        member = UserFactory()
        anon = client.get(f"/{member.profile_slug}/").content.decode()
        assert 'href="/settings/#ai-companion"' not in anon
        assert "data-wc-change" in anon
        client.force_login(member)
        page = client.get(f"/{member.profile_slug}/").content.decode()
        assert '<div class="wcm" data-wc-modal hidden>' in page
        assert 'href="/settings/#ai-companion"' in page
        assert "data-wc-change>" not in page
        # Both steps, and the launch control.
        assert 'data-wc-step="setup"' in page and 'data-wc-step="ready"' in page
        assert "data-wc-launch" in page
        assert "Edit the prompt if you like.</p>" in page
        assert "apply this once" not in page
        assert ">Change My Preferred AI Tool</a>" in page


class TestAMembersOwnTool:
    save = "/settings/ai-companion/"

    @pytest.mark.parametrize(
        ("address", "name", "takes_prompt"),
        [
            ("https://chat.example.com/?q={prompt}", "chat.example.com", True),
            ("https://chat.example.com/new", "chat.example.com", False),
            ("http://localhost:3000/?q={prompt}&model=llama", "localhost", True),
        ],
    )
    def test_an_address_becomes_a_tool_named_by_its_host(
        self, address, name, takes_prompt
    ):
        t = companion.custom_tool(address)
        assert t["key"] == "custom"
        assert t["name"] == name
        assert (t["prefill"] is not None) is takes_prompt
        assert "{prompt}" not in t["home"]

    def test_the_prompt_goes_where_the_address_says(self):
        prompt = 'Line one & two?\n"Quoted" {braces}'
        url = urlparse(
            companion.launch_url(
                "custom", prompt, "http://localhost:3000/?q={prompt}&model=llama"
            )
        )
        assert (url.scheme, url.netloc) == ("http", "localhost:3000")
        assert parse_qs(url.query) == {"q": [prompt], "model": ["llama"]}

    def test_an_address_with_no_placeholder_is_simply_opened(self):
        assert (
            companion.launch_url("custom", "anything", "https://chat.example.com/new")
            == "https://chat.example.com/new"
        )

    @pytest.mark.parametrize(
        "bad",
        [
            "javascript:alert(1)",
            "data:text/html,<script>x</script>",
            "ftp://example.com/",
            "chat.example.com",
            "https://",
            "https://exa mple.com/",
            "https://example.com/" + "a" * 600,
        ],
    )
    def test_anything_but_a_plain_web_address_is_refused(self, client, bad):
        assert companion.custom_tool(bad) is None
        member = UserFactory(ai_companion_tool="claude")
        client.force_login(member)
        resp = client.post(self.save, {"tool": "custom", "custom_url": bad, "note": ""})
        assert resp.status_code == 400
        member.refresh_from_db()
        assert member.ai_companion_tool == "claude"
        assert member.ai_companion_custom_url == ""

    def test_choosing_your_own_tool_needs_its_address(self, client):
        client.force_login(UserFactory())
        resp = client.post(self.save, {"tool": "custom", "custom_url": "", "note": ""})
        assert resp.status_code == 400
        assert "address" in resp.json()["error"]

    def test_saving_one_stores_it_and_the_guide_button_carries_it(self, client):
        member = UserFactory()
        client.force_login(member)
        address = "https://chat.example.com/?q={prompt}"
        resp = client.post(
            self.save, {"tool": "custom", "custom_url": address, "note": ""}
        )
        assert resp.json() == {
            "ok": True,
            "tool": "custom",
            "custom_url": address,
            "note": "",
            "open_in": "",
        }
        member.refresh_from_db()
        assert member.ai_companion_custom_url == address

        b = _button(client, _film())
        assert b["data-tool"] == "custom"
        assert b["data-custom-url"] == address

    def test_the_settings_card_offers_it_and_shows_the_address_only_when_chosen(
        self, client
    ):
        client.force_login(UserFactory())
        card = client.get("/settings/").content.decode().split('id="ai-companion"')[1]
        card = card.split("</section>")[0]
        assert '<option value="custom">My own tool (custom address)</option>' in card
        assert "data-aic-custom hidden" in card

        member = UserFactory(
            ai_companion_tool="custom",
            ai_companion_custom_url="https://chat.example.com/?q={prompt}",
        )
        client.force_login(member)
        card = client.get("/settings/").content.decode().split('id="ai-companion"')[1]
        card = card.split("</section>")[0]
        assert '<option value="custom" selected>' in card
        assert "data-aic-custom>" in card
        assert 'value="https://chat.example.com/?q={prompt}"' in card

    def test_the_settings_card_saves_it_and_refuses_a_bad_one(self, client):
        member = UserFactory()
        client.force_login(member)
        client.post(
            "/settings/",
            _card(
                ai_companion_tool="custom",
                ai_companion_custom_url="https://x.example/?q={prompt}",
            ),
        )
        member.refresh_from_db()
        assert member.ai_companion_tool == "custom"
        client.post(
            "/settings/",
            _card(
                ai_companion_tool="custom",
                ai_companion_custom_url="javascript:alert(1)",
            ),
        )
        member.refresh_from_db()
        assert member.ai_companion_custom_url == "https://x.example/?q={prompt}"

    def test_the_modal_offers_it_too(self, client):
        member = UserFactory()
        client.force_login(member)
        page = client.get(f"/{member.profile_slug}/").content.decode()
        assert "My own tool (custom address)" in page
        assert "data-wc-custom-row" in page
        # The page itself refuses anything that is not http(s) before opening it.
        assert "parsed.protocol !== 'https:' && parsed.protocol !== 'http:'" in page


class TestWebsiteOrDesktopApp:
    """A member can ask for their tool's desktop app instead of its website —
    where the tool has a link that opens the app with the prompt in it."""

    def test_only_claude_has_an_app_link_and_it_carries_the_prompt(self):
        assert companion.APP_TOOL_KEYS == ("claude",)
        prompt = 'Line one & two?\n"Quoted" — 100% #1'
        url = urlparse(companion.app_url("claude", prompt))
        assert (url.scheme, url.netloc, url.path) == ("claude", "claude.ai", "/new")
        assert parse_qs(url.query)["q"] == [prompt]

    @pytest.mark.parametrize("key", ["chatgpt", "gemini", "mistral", "grok", "nope"])
    def test_a_tool_with_no_app_link_has_none(self, key):
        assert companion.app_url(key, "x") == ""

    def test_a_members_own_tool_has_no_app_link(self):
        assert (
            companion.custom_tool("https://chat.example.com/?q={prompt}")["app"] is None
        )

    @pytest.mark.parametrize(
        ("raw", "tool", "stored"),
        [
            ("app", "claude", "app"),
            ("web", "claude", ""),
            ("", "claude", ""),
            ("desktop", "claude", ""),
            ("app", "chatgpt", ""),
            ("app", "custom", ""),
            ("app", "", ""),
        ],
    )
    def test_the_app_is_stored_only_for_a_tool_that_has_one(self, raw, tool, stored):
        assert companion.clean_open_in(raw, tool) == stored

    def test_saving_from_the_modal_stores_it_and_the_button_carries_it(self, client):
        member = UserFactory()
        client.force_login(member)
        resp = client.post(
            reverse("ai_companion_save"), {"tool": "claude", "open_in": "app"}
        )
        assert resp.json()["open_in"] == "app"
        member.refresh_from_db()
        assert member.ai_companion_open_in == "app"
        button = _button(client, _film())
        assert button["data-open-in"] == "app"
        # The page needs each tool's app link to try it.
        apps = {t["key"]: t["app"] for t in json.loads(button["data-tools"])}
        assert apps["claude"] == "claude://claude.ai/new?q={q}"
        assert apps["chatgpt"] is None

    def test_changing_to_a_tool_with_no_app_drops_the_choice(self, client):
        member = UserFactory(ai_companion_tool="claude", ai_companion_open_in="app")
        client.force_login(member)
        client.post(reverse("ai_companion_save"), {"tool": "grok", "open_in": "app"})
        member.refresh_from_db()
        assert (member.ai_companion_tool, member.ai_companion_open_in) == ("grok", "")

    def test_a_save_that_does_not_mention_it_leaves_it_alone(self, client):
        """A page opened before the choice existed posts no ``open_in``."""
        member = UserFactory(ai_companion_tool="claude", ai_companion_open_in="app")
        client.force_login(member)
        client.post(reverse("ai_companion_save"), {"tool": "claude", "note": "hi"})
        member.refresh_from_db()
        assert member.ai_companion_open_in == "app"
        # ...but it still cannot outlive a tool that could honour it.
        client.post(reverse("ai_companion_save"), {"tool": "chatgpt"})
        member.refresh_from_db()
        assert member.ai_companion_open_in == ""

    def test_the_settings_card_asks_only_of_a_tool_with_an_app(self, client):
        member = UserFactory(ai_companion_tool="claude", ai_companion_open_in="app")
        client.force_login(member)
        card = client.get("/settings/").content.decode()
        card = card.split('id="ai-companion"')[1].split("</section>")[0]
        assert '<div class="set-field" data-aic-openin>' in card
        assert '<option value="app" selected>Its desktop app</option>' in card
        assert '<option value="claude" data-app selected>Claude</option>' in card
        assert '<option value="chatgpt">ChatGPT</option>' in card

        member.ai_companion_tool, member.ai_companion_open_in = "chatgpt", ""
        member.save()
        card = client.get("/settings/").content.decode()
        card = card.split('id="ai-companion"')[1].split("</section>")[0]
        assert '<div class="set-field" data-aic-openin hidden>' in card

    def test_a_hidden_row_is_really_hidden(self, client):
        """`.set-field` sets display, which beats a bare `hidden`."""
        client.force_login(UserFactory())
        page = client.get("/settings/").content.decode()
        assert ".aic [data-aic-openin][hidden]{display:none}" in page
        member_page = client.get(
            f"/{UserFactory().profile_slug}/", follow=True
        ).content.decode()
        assert ".wc [data-wc-openin-row][hidden]{display:none}" in member_page

    def test_the_settings_card_saves_it(self, client):
        member = UserFactory()
        client.force_login(member)
        client.post(
            "/settings/",
            _card(ai_companion_tool="claude", ai_companion_open_in="app"),
        )
        member.refresh_from_db()
        assert member.ai_companion_open_in == "app"

    def test_the_modal_asks_too_and_its_button_is_a_real_link(self, client):
        """A link the member taps is what a phone hands to an installed app, so
        the launch control must be an anchor, not a script-opened window."""
        member = UserFactory()
        client.force_login(member)
        page = client.get(f"/{member.profile_slug}/").content.decode()
        assert "data-wc-openin-row hidden" in page
        assert '<option value="app">Its desktop app</option>' in page
        tag = re.search(r"<a[^>]*data-wc-launch[^>]*>", page).group(0)
        assert 'target="_blank"' in tag and 'rel="noopener"' in tag
        # The app is only ever tried on a computer, and has a way back.
        assert "HANDHELD" in page and "Open its website instead" in page


class TestArrivingAtASettingsSection:
    def test_the_page_jumps_to_the_section_and_never_glides(self, client):
        """Following a link to /settings/#section started an animated scroll
        while the page was still arriving, and the controls under it did not
        answer until a reload."""
        client.force_login(UserFactory())
        page = client.get("/settings/").content.decode()
        handler = page.split("function openFromHash()")[1].split("openFromHash();")[0]
        assert "scrollIntoView" in handler
        assert "smooth" not in handler
        assert "behavior: 'instant'" in handler
