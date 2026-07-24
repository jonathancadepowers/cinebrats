"""refresh_tmdb — re-sync Films past the staleness cutoff so cached TMDB data
never exceeds TMDB's 6-month retention cap. sync_film is mocked (no real network).
"""

from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command
from django.utils import timezone

from catalog.tmdb import TMDBError
from ops.models import Log
from tests.factories import FilmFactory

NO_SLEEP = mock.patch(
    "catalog.management.commands.refresh_tmdb.time.sleep", lambda *a: None
)


@pytest.mark.django_db
class TestRefreshTmdb:
    def _film(self, days_old):
        return FilmFactory(tmdb_synced_at=timezone.now() - timedelta(days=days_old))

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_refreshes_only_stale(self, sync_film):
        sync_film.return_value = (None, False)
        stale_a, stale_b = self._film(200), self._film(190)
        fresh = self._film(10)
        call_command("refresh_tmdb", stdout=StringIO())
        called = {c.args[0] for c in sync_film.call_args_list}
        assert called == {stale_a.tmdb_id, stale_b.tmdb_id}
        assert fresh.tmdb_id not in called

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_dry_run_makes_no_calls(self, sync_film):
        self._film(200)
        out = StringIO()
        call_command("refresh_tmdb", "--dry-run", stdout=out)
        sync_film.assert_not_called()
        assert "would be refreshed" in out.getvalue()

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_older_than_days_threshold(self, sync_film):
        sync_film.return_value = (None, False)
        recent = self._film(100)
        old = self._film(200)
        # default cutoff 150d: recent (100d) is fresh, old (200d) is stale
        call_command("refresh_tmdb", stdout=StringIO())
        assert {c.args[0] for c in sync_film.call_args_list} == {old.tmdb_id}
        # lower to 50d: recent (100d) is now stale too
        sync_film.reset_mock()
        call_command("refresh_tmdb", "--older-than-days", "50", stdout=StringIO())
        called = {c.args[0] for c in sync_film.call_args_list}
        assert recent.tmdb_id in called and old.tmdb_id in called

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_one_failure_does_not_abort_the_run(self, sync_film):
        self._film(200)
        self._film(190)
        sync_film.side_effect = [TMDBError("boom"), (None, False)]
        out = StringIO()
        call_command("refresh_tmdb", stdout=out, stderr=StringIO())
        assert sync_film.call_count == 2  # kept going after the first film failed
        assert "could not be refreshed" in out.getvalue()

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_limit_caps_the_run(self, sync_film):
        sync_film.return_value = (None, False)
        for _ in range(4):
            self._film(200)
        call_command("refresh_tmdb", "--limit", "2", stdout=StringIO())
        assert sync_film.call_count == 2

    # --- ops.Log recording, so SCHEDULED (Heroku Scheduler) runs surface in the
    #     /admin Jobs page as a "last run" ---------------------------------------

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_run_records_ops_log(self, sync_film):
        sync_film.return_value = (None, False)
        self._film(200)
        call_command("refresh_tmdb", stdout=StringIO())
        log = Log.objects.filter(source="refresh_tmdb").latest("created_at")
        assert log.result == Log.Result.SUCCESS
        assert "Refreshed 1" in log.message

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_no_stale_films_still_records_the_run(self, sync_film):
        self._film(10)  # fresh — nothing to refresh, but the run still happened
        call_command("refresh_tmdb", stdout=StringIO())
        log = Log.objects.filter(source="refresh_tmdb").latest("created_at")
        assert log.result == Log.Result.SUCCESS
        assert "cache is fresh" in log.message

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_dry_run_records_no_log(self, sync_film):
        self._film(200)
        call_command("refresh_tmdb", "--dry-run", stdout=StringIO())
        assert not Log.objects.filter(source="refresh_tmdb").exists()

    @NO_SLEEP
    @mock.patch("catalog.tmdb.sync_film")
    def test_partial_failure_records_warning(self, sync_film):
        self._film(200)
        self._film(190)
        sync_film.side_effect = [TMDBError("boom"), (None, False)]
        call_command("refresh_tmdb", stdout=StringIO(), stderr=StringIO())
        log = Log.objects.filter(source="refresh_tmdb").latest("created_at")
        assert log.result == Log.Result.WARNING
