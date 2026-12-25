#!/usr/bin/env python3
"""Run ``scripts/pre_push.py`` of the current tree with its per-step time limits scaled up.

The limits are sized for one developer push; the upstream-sync gate runs the hook over a whole
release (v1.1.1: the health ratchet alone took 234s of a 300s step). The checks are untouched.
"""

from __future__ import annotations

import runpy
import subprocess
import sys
from pathlib import Path

SCALE = 4


def main(argv: list[str]) -> None:
    run = subprocess.run

    def patient(*args, **kwargs):
        if kwargs.get("timeout"):
            kwargs["timeout"] *= SCALE
        return run(*args, **kwargs)  # health: allow HX006 -- passes the hook's own timeout, scaled

    subprocess.run = patient
    script = Path("scripts") / "pre_push.py"
    sys.path.insert(0, str(script.parent.resolve()))
    sys.argv = [str(script), *argv]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main(sys.argv[1:])
