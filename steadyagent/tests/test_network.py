"""Criterion 13: the suite runs with network sockets blocked."""

import socket

import no_network
import pytest


def test_c13_sockets_are_blocked_for_the_whole_suite() -> None:
    with pytest.raises(RuntimeError, match="blocked"):
        socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    with pytest.raises(RuntimeError, match="blocked"):
        socket.getaddrinfo("example.invalid", 443)
    assert len(no_network.attempts) == 2
    no_network.attempts.clear()
