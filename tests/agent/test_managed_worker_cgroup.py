"""The managed worker adopts its own cgroup, and never lets that fail the turn.

Port note: the call site these tests exercise (``agent/managed_worker.py:_adopt_worker_cgroup``)
belongs to the S1 slice, not this one. The module-level guard below is a *conditional* skip
(a new file in this tree): it holds only until that attribute exists, then the three tests run
unmodified and unweakened against the real helper.
"""
from __future__ import annotations

import pytest

from agent import managed_worker

pytestmark = pytest.mark.skipif(
    not hasattr(managed_worker, "_adopt_worker_cgroup"),
    reason="agent.managed_worker has no _adopt_worker_cgroup yet (call site owned by S1 slice)",
)


def test_adopt_helper_reports_the_scope(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.setattr("hermes_cli.worker_cgroup.adopt_worker_cgroup",
                        lambda: {"status": "adopted", "unit": "hermes-worker-managed-1-aa.scope",
                                 "path": "/x/hermes-worker-managed-1-aa.scope",
                                 "memory_max": 512 * 1024 ** 2, "oom_score_adj": 500})

    with caplog.at_level("INFO", logger=managed_worker.logger.name):
        info = managed_worker._adopt_worker_cgroup()

    assert info["status"] == "adopted"
    assert "hermes-worker-managed-1-aa.scope" in caplog.text


def test_adopt_helper_logs_a_host_refusal_and_keeps_running(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    monkeypatch.setattr("hermes_cli.worker_cgroup.adopt_worker_cgroup",
                        lambda: {"status": "failed", "reason": "Failed to connect to bus"})

    with caplog.at_level("WARNING", logger=managed_worker.logger.name):
        info = managed_worker._adopt_worker_cgroup()

    assert info["status"] == "failed"
    assert "NOT isolated" in caplog.text


def test_adopt_helper_swallows_an_unexpected_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom():
        raise RuntimeError("busctl exploded")

    monkeypatch.setattr("hermes_cli.worker_cgroup.adopt_worker_cgroup", boom)

    info = managed_worker._adopt_worker_cgroup()

    assert info["status"] == "failed"
    assert "busctl exploded" in info["reason"]
