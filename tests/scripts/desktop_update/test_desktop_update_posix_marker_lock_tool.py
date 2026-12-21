"""marker.sh must choose a lock tool that actually works.

A foreign `flock` on PATH (devkitPro ships one in /opt/devkitpro/tools/bin, which macOS
SIGKILLs on launch) satisfies `command -v flock` while being unable to lock anything:
marker_claim then reads the lock as busy and the Desktop update refuses with exit 2.
"""

from __future__ import annotations

import os
from pathlib import Path
import subprocess

MARKER_SH = Path(__file__).resolve().parents[3] / "scripts" / "desktop-update" / "marker.sh"


def _exe(path: Path, body: str) -> None:
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _tool_choice(tmp_path: Path, fakebin: Path) -> str:
    env = {k: v for k, v in os.environ.items() if k not in ("MARKER_LOCK_TOOL", "MARKER_LOCK_TOOL_FORCED")}
    env["PATH"] = f"{fakebin}:/usr/bin:/bin"
    marker = tmp_path / "home" / ".hermes-update-in-progress"
    marker.parent.mkdir(exist_ok=True)
    script = (f"log() {{ :; }}; MARKER={marker}; INSTALL_ROOT={marker.parent}; "
              f". {MARKER_SH}; marker_lock_tool; printf '%s\\n' \"$MARKER_LOCK_TOOL\"")
    out = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30, check=True)
    return out.stdout.strip()


def test_a_broken_flock_on_path_falls_back_to_perl(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _exe(fakebin / "flock", "exit 137")  # the devkitPro binary, SIGKILLed on launch
    _exe(fakebin / "perl", "exit 0")
    assert _tool_choice(tmp_path, fakebin) == "perl"


def test_a_working_flock_is_still_selected(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _exe(fakebin / "flock", "exit 0")  # answers the util-linux `<file> <command>` probe
    _exe(fakebin / "perl", "exit 0")
    assert _tool_choice(tmp_path, fakebin) == "flock"
