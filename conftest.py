"""Top-level pytest fixtures shared across the whole suite.

Roles (``member``, ``staff``) and pre-authenticated clients (``anon_client``,
``member_client``, ``staff_client``) are the backbone of the access-control
matrix; ``frozen_time`` pins the clock for anything time-sensitive.
"""

import pytest
from django.test import Client

from tests.factories import UserFactory


@pytest.fixture
def member(db):
    """A signed-in-capable, non-staff account."""
    return UserFactory()


@pytest.fixture
def staff(db):
    """A staff account (passes the console's staff_required gate)."""
    return UserFactory(staff=True)


@pytest.fixture
def anon_client():
    return Client()


@pytest.fixture
def member_client(member):
    client = Client()
    client.force_login(member)
    return client


@pytest.fixture
def staff_client(staff):
    client = Client()
    client.force_login(staff)
    return client


@pytest.fixture
def frozen_time():
    """Freeze the clock (UTC) so timestamp-dependent assertions are stable."""
    import time_machine

    with time_machine.travel("2026-01-01 12:00:00+00:00", tick=False) as traveller:
        yield traveller
