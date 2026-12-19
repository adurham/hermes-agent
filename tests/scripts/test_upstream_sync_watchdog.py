"""Hermetic checks for the upstream-sync watchdog's error alerting.

Runs ``watchdog.sh`` against a throwaway state dir with no Discord credential, no staging repo
and an unreachable heartbeat remote, so every alert it would send is only written to its log.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

WATCHDOG = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync" / "watchdog.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None or shutil.which("bash") is None,
    reason="watchdog.sh needs bash and jq",
)

ERROR_AT = "2026-12-17T02:11:22Z"
LAND_AT = "2026-12-17T02:20:36Z"


def _run_watchdog(tmp_path: Path, state: dict) -> str:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(json.dumps(state))
    env = {
        **os.environ,
        "UPSTREAM_SYNC_STATE_DIR": str(state_dir),
        "UPSTREAM_SYNC_DEPLOY_DIR": str(tmp_path / "deploy"),
        "UPSTREAM_SYNC_REPO": str(tmp_path / "no-repo"),
        "UPSTREAM_SYNC_DISCORD_ENV": str(tmp_path / "no-discord.env"),
        "UPSTREAM_SYNC_DEADMAN_URL": str(tmp_path / "no-deadman.git"),
        "UPSTREAM_SYNC_DEADMAN_KEY": str(tmp_path / "no-key"),
        "UPSTREAM_SYNC_DEADMAN_RUNS_URL": "file:///nonexistent",
        "UPSTREAM_SYNC_DISK_WARN_PCT": "100",
        "HOME": str(tmp_path),
    }
    result = subprocess.run(
        ["bash", str(WATCHDOG)], env=env, capture_output=True, text=True, timeout=120, check=False
    )
    assert result.returncode == 0, result.stderr
    log = state_dir / "watchdog.log"
    return log.read_text() if log.exists() else ""


def _state(**extra: object) -> dict:
    return {"last_run": "2999-01-01T00:00:00Z", "last_success": "2999-01-01T00:00:00Z", "tags": {}, **extra}


def test_old_error_alerts_when_nothing_landed_since(tmp_path: Path) -> None:
    log = _run_watchdog(tmp_path, _state(last_error={"kind": "gate-failed", "tag": "v1.0.6", "at": ERROR_AT}))
    assert "ALERT last_error" in log and "gate-failed" in log


def test_old_error_alerts_when_the_land_predates_it(tmp_path: Path) -> None:
    log = _run_watchdog(
        tmp_path,
        _state(
            last_error={"kind": "gate-failed", "tag": "v1.0.7", "at": "2026-12-18T00:00:00Z"},
            last_land={"tag": "v1.0.6", "sha": "b57b0c4", "at": LAND_AT},
        ),
    )
    assert "ALERT last_error" in log


def test_error_superseded_by_a_later_land_does_not_alert(tmp_path: Path) -> None:
    log = _run_watchdog(
        tmp_path,
        _state(
            last_error={"kind": "gate-failed", "tag": "v1.0.6", "at": ERROR_AT},
            last_land={"tag": "v1.0.6", "sha": "b57b0c4", "at": LAND_AT},
        ),
    )
    assert "ALERT last_error" not in log
