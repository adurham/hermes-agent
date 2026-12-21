"""Deterministic conflict resolvers of the upstream-sync driver."""

from __future__ import annotations

import sys
from pathlib import Path

SYNC_DIR = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import sync_upstream_release as drv


def test_the_state_db_allowlist_merges_by_keeping_both_sides_lines() -> None:
    conflicted = (
        "# Files outside persistence/ allowed to keep raw state.db access: path<TAB>reason.\n"
        "<<<<<<< ours\n"
        "# A new line needs a persistence-owner review.\n"
        "agent/account_usage_google.py\tfork: usage pill\n"
        "=======\n"
        "# A new line needs a persistence-owner review.\n"
        "hermes_cli/backup_sqlite.py\tintegrity check of the emergency snapshot copy\n"
        ">>>>>>> theirs\n"
    )
    assert drv.RESOLVERS["scripts/ci/state_db_access_allowlist.tsv"] == "union_lines"
    resolved = drv.resolve_union_lines(conflicted)
    assert "<<<<<<<" not in resolved and ">>>>>>>" not in resolved and "=======" not in resolved
    assert resolved.splitlines() == [
        "# Files outside persistence/ allowed to keep raw state.db access: path<TAB>reason.",
        "# A new line needs a persistence-owner review.",
        "agent/account_usage_google.py\tfork: usage pill",
        "hermes_cli/backup_sqlite.py\tintegrity check of the emergency snapshot copy",
    ]

