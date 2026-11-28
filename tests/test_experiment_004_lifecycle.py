"""Unit tests for Experiment 004 process lifecycle helpers."""

from __future__ import annotations

import socket

import pytest

from experiments.experiment_004.lifecycle import assert_port_available, choose_available_port


def test_choose_available_port_finds_free_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        preferred = sock.getsockname()[1]
    # preferred itself may now be free again after close.
    port = choose_available_port(preferred, candidates=range(preferred, preferred + 5))
    assert preferred <= port < preferred + 5
    assert_port_available(port)


def test_assert_port_available_detects_listener() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        with pytest.raises(RuntimeError, match="already owned"):
            assert_port_available(port)
