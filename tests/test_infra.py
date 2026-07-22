"""Guards for the test harness itself — proof the determinism promises hold.

If any of these fail, the rest of the suite's isolation guarantees are void:
a passing test could be silently hitting the real network or a live clock.
"""

import socket

import pytest
from django.utils import timezone
from pytest_socket import SocketConnectBlockedError


@pytest.mark.unit
def test_external_network_is_blocked():
    # pytest-socket (--disable-socket) must refuse a connection to a non-allowed
    # host, so no test can accidentally reach TMDB, allauth, or any live service.
    # An IP literal (a public DNS resolver) skips getaddrinfo — no real lookup.
    with pytest.raises(SocketConnectBlockedError):
        socket.create_connection(("1.1.1.1", 80), timeout=1)


@pytest.mark.unit
def test_frozen_time_pins_the_clock(frozen_time):
    now = timezone.now()
    assert now.year == 2026
    assert now.month == 1
    assert now.day == 1
    # tick=False → the clock does not advance between reads.
    assert timezone.now() == now
