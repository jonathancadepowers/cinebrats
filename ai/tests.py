"""Tests for the ``ai`` app's management commands."""

from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from ai.models import Orchestration
from ai.pipeline import _MAX_BUILD_IDLE

CLEAR = "No active collection builds"


def _make(status, *, updated=None, kind=Orchestration.Kind.COLLECTION_BUILD):
    o = Orchestration.objects.create(kind=kind, status=status, description="x")
    if updated is not None:
        # updated_at is auto_now, so bypass save() with an UPDATE to backdate it.
        Orchestration.objects.filter(pk=o.pk).update(updated_at=updated)
    return o


def _run():
    """Run the gate, returning its stdout. Raises CommandError if it blocks."""
    out = StringIO()
    call_command("active_builds", stdout=out)
    return out.getvalue()


@pytest.mark.django_db
class TestActiveBuildsGate:
    def test_no_builds_is_clear(self):
        assert CLEAR in _run()

    def test_only_terminal_builds_is_clear(self):
        _make(Orchestration.Status.COMPLETED)
        _make(Orchestration.Status.FAILED)
        _make(Orchestration.Status.REJECTED)
        assert CLEAR in _run()  # terminal states never block

    def test_active_build_blocks(self):
        o = _make(Orchestration.Status.CURATING)  # fresh → worker thread alive
        with pytest.raises(CommandError) as exc:
            call_command("active_builds")
        assert f"#{o.pk}" in str(exc.value)
        assert "in flight" in str(exc.value)

    def test_stale_build_is_reaped_not_blocking(self):
        # A non-terminal build whose worker thread is gone (updated_at well past
        # the idle ceiling) must be reaped and NOT block the deploy.
        stale = timezone.now() - timedelta(seconds=_MAX_BUILD_IDLE + 60)
        o = _make(Orchestration.Status.CURATING, updated=stale)
        assert CLEAR in _run()  # reaps the zombie, then clear — no CommandError
        o.refresh_from_db()
        assert o.status == Orchestration.Status.FAILED

    def test_active_build_of_other_kind_does_not_block(self):
        # Only collection builds run on the web-dyno thread the deploy restarts.
        _make(
            Orchestration.Status.CURATING,
            kind=Orchestration.Kind.CONNECTIVITY_TEST,
        )
        assert CLEAR in _run()  # non-build kinds are irrelevant to the gate
