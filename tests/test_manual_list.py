"""The manual List builder: the New-Collection checkbox routes to the copy-paste
prompt page, and the JSON upload parses + dispatches an async build."""

import json
from unittest import mock

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from ai.models import Orchestration
from tests.factories import CollectionFactory, LensFactory

INGEST = "siteadmin:collection_manual_ingest"
NEW = "siteadmin:collection_create"


def _valid_json_bytes(name="Noir 101"):
    return json.dumps(
        {
            "name": name,
            "short_description": "The essential noirs.",
            "description": "<p>Body</p>",
            "films": [
                {"title": "Double Indemnity", "year": 1944, "justification": "j"}
            ],
            "sources": [{"name": "BFI", "url": "https://x.test"}],
        }
    ).encode("utf-8")


@pytest.mark.django_db
class TestManualCheckboxRouting:
    def test_manual_list_renders_prompts_without_building(self, staff_client):
        LensFactory(slug="lists", name="Lists")
        resp = staff_client.post(
            reverse(NEW),
            {
                "lens": "lists",
                "lists__name": "Great Noirs",
                "lists__film_count": "12",
                "lists__definition": "The essential noirs.",
                "lists__sources": "- BFI: https://x.test",
                "manual": "on",
            },
        )
        assert resp.status_code == 200
        body = resp.content.decode()
        assert "Prompt 1" in body and "Prompt 2" in body
        assert "Great Noirs" in body  # placeholder was filled
        # Crucially, no AI build was kicked off.
        assert not Orchestration.objects.exists()


@pytest.mark.django_db
class TestManualIngest:
    def test_valid_upload_starts_async_build(self, staff_client):
        LensFactory(slug="lists", name="Lists")
        upload = SimpleUploadedFile(
            "list.json", _valid_json_bytes(), content_type="application/json"
        )
        fake = mock.Mock(pk=777)
        with mock.patch(
            "ai.pipeline.start_manual_ingest_async", return_value=fake
        ) as start:
            resp = staff_client.post(reverse(INGEST), {"json_file": upload})
        assert resp.status_code == 302
        assert "/collections/build/777/" in resp.url
        start.assert_called_once()
        # (lens, name, synth) — the name was parsed from the uploaded file.
        assert start.call_args.args[1] == "Noir 101"

    def test_missing_file_errors_out(self, staff_client):
        resp = staff_client.post(reverse(INGEST), {})
        assert resp.status_code == 302
        assert reverse(NEW) in resp.url

    def test_malformed_json_does_not_build(self, staff_client):
        upload = SimpleUploadedFile(
            "bad.json", b"not json at all", content_type="application/json"
        )
        with mock.patch("ai.pipeline.start_manual_ingest_async") as start:
            resp = staff_client.post(reverse(INGEST), {"json_file": upload})
        assert resp.status_code == 302
        start.assert_not_called()

    def test_missing_name_key_does_not_build(self, staff_client):
        bad = json.dumps({"films": [{"title": "T"}]}).encode("utf-8")
        upload = SimpleUploadedFile("nn.json", bad, content_type="application/json")
        with mock.patch("ai.pipeline.start_manual_ingest_async") as start:
            resp = staff_client.post(reverse(INGEST), {"json_file": upload})
        assert resp.status_code == 302
        start.assert_not_called()

    def test_over_target_count_is_refused(self, staff_client):
        LensFactory(slug="lists", name="Lists")
        two_films = json.dumps(
            {
                "name": "L",
                "short_description": "s",
                "description": "<p>d</p>",
                "films": [
                    {"title": "A", "year": 1960, "justification": "j"},
                    {"title": "B", "year": 1961, "justification": "j"},
                ],
                "sources": [{"name": "BFI", "url": "https://x.test"}],
            }
        ).encode("utf-8")
        upload = SimpleUploadedFile(
            "l.json", two_films, content_type="application/json"
        )
        with mock.patch("ai.pipeline.start_manual_ingest_async") as start:
            resp = staff_client.post(
                reverse(INGEST), {"json_file": upload, "max_films": "1"}
            )
        assert resp.status_code == 302
        start.assert_not_called()  # 2 films > target of 1 → refused, no build

    def test_at_target_count_is_allowed(self, staff_client):
        LensFactory(slug="lists", name="Lists")  # _valid_json_bytes has exactly 1 film
        upload = SimpleUploadedFile(
            "list.json", _valid_json_bytes(), content_type="application/json"
        )
        fake = mock.Mock(pk=9)
        with mock.patch(
            "ai.pipeline.start_manual_ingest_async", return_value=fake
        ) as start:
            resp = staff_client.post(
                reverse(INGEST), {"json_file": upload, "max_films": "1"}
            )
        assert resp.status_code == 302
        assert "/collections/build/9/" in resp.url
        start.assert_called_once()  # count == target → allowed

    def test_ingest_requires_staff(self, member_client):
        upload = SimpleUploadedFile(
            "list.json", _valid_json_bytes(), content_type="application/json"
        )
        resp = member_client.post(reverse(INGEST), {"json_file": upload})
        # non-staff is redirected away (not a 2xx / not a build redirect)
        assert resp.status_code == 302
        assert "/collections/build/" not in resp.url


@pytest.mark.django_db
class TestKillJob:
    def _running_build(self):
        return Orchestration.objects.create(
            description="x", status=Orchestration.Status.CURATING
        )

    def test_kill_button_shows_only_while_running(self, staff_client):
        running = self._running_build()
        body = staff_client.get(
            reverse("siteadmin:collection_build", args=[running.pk])
        ).content.decode()
        assert "Kill job" in body  # button present while the build runs

        done = Orchestration.objects.create(
            description="x", status=Orchestration.Status.FAILED
        )
        body2 = staff_client.get(
            reverse("siteadmin:collection_build", args=[done.pk])
        ).content.decode()
        assert "Kill job" not in body2  # gone once the build is terminal

    def test_post_kill_cancels_the_build(self, staff_client):
        running = self._running_build()
        resp = staff_client.post(
            reverse("siteadmin:collection_build_kill", args=[running.pk])
        )
        assert resp.status_code == 302
        running.refresh_from_db()
        assert running.status == Orchestration.Status.FAILED

    def test_kill_requires_staff(self, member_client):
        running = self._running_build()
        resp = member_client.post(
            reverse("siteadmin:collection_build_kill", args=[running.pk])
        )
        assert resp.status_code == 302  # redirected away, not executed
        running.refresh_from_db()
        assert running.status == Orchestration.Status.CURATING  # untouched


@pytest.mark.django_db
class TestListDefaults:
    def test_list_target_size_defaults_to_25(self):
        from siteadmin.views import CollectionBuildForm

        LensFactory(slug="lists", name="Lists")
        form = CollectionBuildForm()
        assert form.fields["lists__film_count"].initial == "25"


@pytest.mark.django_db
class TestBuildSummaryLinks:
    def test_open_button_links_to_tmdb_not_admin(self, staff_client):
        col = CollectionFactory(name="Noirs")
        orch = Orchestration.objects.create(
            description="x",
            status=Orchestration.Status.COMPLETED,
            result={
                "collection_id": col.pk,
                "collection_name": "Noirs",
                "films": [
                    {
                        "film_id": 42,
                        "title": "Double Indemnity",
                        "year": 1944,
                        "tmdb_id": 993,
                        "created": True,
                    }
                ],
            },
        )
        body = staff_client.get(
            reverse("siteadmin:collection_build", args=[orch.pk])
        ).content.decode()
        # the Open button targets the film on TMDB, in a new tab...
        assert "https://www.themoviedb.org/movie/993" in body
        # ...not the Django-admin change page.
        assert "/django-admin/catalog/film/42/change/" not in body

    def test_open_button_falls_back_to_admin_without_tmdb_id(self, staff_client):
        col = CollectionFactory(name="Legacy")
        orch = Orchestration.objects.create(
            description="x",
            status=Orchestration.Status.COMPLETED,
            result={
                "collection_id": col.pk,
                "collection_name": "Legacy",
                "films": [{"film_id": 7, "title": "Old Row", "year": 1960}],
            },
        )
        body = staff_client.get(
            reverse("siteadmin:collection_build", args=[orch.pk])
        ).content.decode()
        assert "/django-admin/catalog/film/7/change/" in body
