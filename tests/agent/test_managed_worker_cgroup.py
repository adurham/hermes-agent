"""The managed worker adopts its own cgroup, and never lets that fail the turn."""
from __future__ import annotations

import sys
import types

import pytest

from agent import managed_worker


@pytest.fixture()
def worker_cgroup(monkeypatch):
    """A stand-in for ``hermes_cli.worker_cgroup``.

    The real module (a transient-scope adoption over D-Bus) ships with the
    S4-kanban-cron slice; the managed worker imports it lazily and must stay
    fail-soft when it is absent or refuses, which is what these tests pin.
    """
    module = types.ModuleType("hermes_cli.worker_cgroup")
    monkeypatch.setitem(sys.modules, "hermes_cli.worker_cgroup", module)
    return module


def test_adopt_helper_reports_the_scope(worker_cgroup, caplog) -> None:
    worker_cgroup.adopt_worker_cgroup = lambda: {
        "status": "adopted", "unit": "hermes-worker-managed-1-aa.scope",
        "path": "/x/hermes-worker-managed-1-aa.scope",
        "memory_max": 512 * 1024 ** 2, "oom_score_adj": 500,
    }

    with caplog.at_level("INFO", logger=managed_worker.logger.name):
        info = managed_worker._adopt_worker_cgroup()

    assert info["status"] == "adopted"
    assert "hermes-worker-managed-1-aa.scope" in caplog.text


def test_adopt_helper_logs_a_host_refusal_and_keeps_running(worker_cgroup, caplog) -> None:
    worker_cgroup.adopt_worker_cgroup = lambda: {
        "status": "failed", "reason": "Failed to connect to bus",
    }

    with caplog.at_level("WARNING", logger=managed_worker.logger.name):
        info = managed_worker._adopt_worker_cgroup()

    assert info["status"] == "failed"
    assert "NOT isolated" in caplog.text


def test_adopt_helper_swallows_an_unexpected_error(worker_cgroup) -> None:
    def boom():
        raise RuntimeError("busctl exploded")

    worker_cgroup.adopt_worker_cgroup = boom

    info = managed_worker._adopt_worker_cgroup()

    assert info["status"] == "failed"
    assert "busctl exploded" in info["reason"]
