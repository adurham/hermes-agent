"""The host's approval FLOOR: what a NEW agent home starts with, so the ps5 stop-deny travels with
the agent instead of with the number of `config.yaml` files someone remembered to edit.

WHY THIS MODULE EXISTS (kanban t_a532000e, successor of t_d14739d9).  ``approvals.deny`` and
``command_allowlist`` are read from the ACTIVE ``HERMES_HOME`` (``tools/approval_floors``); t_d14739d9
carried the ps5-deploy stop-deny into all seven homes that existed by writing each ``config.yaml``
through ``hermes -p <profile> config set``.  That closed the measured gap and left the hole this
module closes: a home created afterwards inherited **nothing**.

Measured 2026-11-25 on this host, before this module: ``hermes_cli.profiles.create_profile`` (the
function behind ``hermes profile create``) seeded the launch profile's MODEL block and nothing else —
a new profile whose launching home carried 8 deny globs and 20 allowlist entries came up with
``approvals`` absent and ``command_allowlist`` absent, so ``tools.approval_floors._match_user_deny_rule
("systemctl --user stop ps5-deploy-canary-x")`` answered ``None`` in its own fresh process: the stop
reverts to the smart-approval MODEL CALL, the exact mechanism that auto-approved the 18:41:28 stop
(ps5-pm ``state.db`` 572542) while refusing a read-only grep of the same text (572618).

WHAT IT IS NOT.  It is not a second reader of the policy: the gate keeps reading only the home's own
``config.yaml``, and this module never runs on a load path.  It is applied ONCE, when a home's
``config.yaml`` is first created (``hermes_cli.profiles._seed_model_config`` for a profile,
``hermes_cli.config.seed_config_file`` for a bare home), and it is a UNION — a value the home already
carries is never replaced or removed.  A home that loses a glob afterwards is caught by the census
(``harness/agent_home_census.py`` in the ps5-loader tree), which asks every home in its own fresh
process; this module cannot be that backstop from inside the home it would judge.

The lists are the ones measured on the seven homes 2026-11-25 (8 deny globs, 20 allowlist entries).
Edit them HERE and the next home inherits the edit; homes that already exist are repaired with
``hermes -p <profile> config set`` exactly as before.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

#: Globals that must be refused in EVERY agent home.  ``systemctl [--user] stop|restart
#: ps5-deploy*`` is the 18:41:28 shape: a live FULL cut is a transient ``ps5-deploy-cut-*`` unit and
#: ``systemctl --user stop`` kills it (the unit-side ``RefuseManualStop=yes`` only refuses the SYSTEM
#: manager's stop, never a launcher that builds its own unit).  The middle-star forms cover
#: ``systemctl --user --no-block stop ps5-deploy-x``; the trailing-star forms cover a flag placed
#: after the verb.  ``kill --signal=SIGTERM`` is deliberately NOT matched: it is the operator's hatch,
#: and a deny that traps the lane is worse than the stop it prevents.
APPROVAL_FLOOR_DENY = [
    "systemctl --user stop ps5-deploy*",
    "systemctl --user restart ps5-deploy*",
    "systemctl stop ps5-deploy*",
    "systemctl restart ps5-deploy*",
    "systemctl * stop ps5-deploy*",
    "systemctl * restart ps5-deploy*",
    "systemctl * stop *ps5-deploy*",
    "systemctl * restart *ps5-deploy*",
]

#: Read-only commands that QUOTE the stop text.  Without these a grep of the same words is sent to
#: the smart-approval model call, which refused it at 18:44 while auto-approving the stop at 18:41
#: (ps5-pm ``state.db`` 572618 vs 572542).  All read-only: systemctl/journalctl/grep/rg inspection.
APPROVAL_FLOOR_ALLOWLIST = [
    "grep *",
    "rg *",
    "journalctl -g *",
    "journalctl --grep *",
    "journalctl --user -g *",
    "journalctl --user --grep *",
    "systemctl show *",
    "systemctl status *",
    "systemctl is-active *",
    "systemctl is-failed *",
    "systemctl list-units *",
    "systemctl list-timers *",
    "systemctl --user show *",
    "systemctl --user status *",
    "systemctl --user is-active *",
    "systemctl --user is-failed *",
    "systemctl --user list-units *",
    "systemctl --user list-timers *",
    "sqlite3 -readonly *",
    "/Users/adam.durham/repos/exo/cluster-diag.sh *",
]


def floor_config() -> dict:
    """The floor as the config fragment a fresh home is seeded with."""
    return {
        "approvals": {"deny": list(APPROVAL_FLOOR_DENY)},
        "command_allowlist": list(APPROVAL_FLOOR_ALLOWLIST),
    }


def _union(existing, wanted) -> list:
    """*wanted* entries the home does not already carry, order preserved, case-sensitive exact."""
    if not isinstance(existing, list):
        return list(wanted)
    seen = {entry for entry in existing if isinstance(entry, str)}
    return list(existing) + [entry for entry in wanted if entry not in seen]


def merge_floor(config: dict) -> dict:
    """Return *config* with the floor UNIONed in; never drops or rewrites an existing value.

    A home that already pins its own ``approvals`` mapping keeps every key it has; only ``deny`` is
    widened, and only with entries it does not carry.  A non-mapping ``approvals`` value is left
    alone (the config validator owns that defect, not a seeder).
    """
    merged = dict(config or {})
    approvals = merged.get("approvals")
    if not isinstance(approvals, dict):
        approvals = {}
    merged["approvals"] = {**approvals, "deny": _union(approvals.get("deny"), APPROVAL_FLOOR_DENY)}
    merged["command_allowlist"] = _union(merged.get("command_allowlist"), APPROVAL_FLOOR_ALLOWLIST)
    return merged


def seed_floor_config(config_path: Path) -> bool:
    """UNION the floor into *config_path* (creating it when absent); True when bytes were written.

    Used only where a home's ``config.yaml`` is being created or freshly cloned — never on a load
    path, and never against a home the caller did not just create.  Writes through
    ``atomic_config_write`` so a concurrent reader sees the old or the new file, never a half one.
    A failure returns False (creation of a profile must not die over policy seeding; the census
    reports the missing floor instead).
    """
    try:
        from hermes_cli.config import atomic_config_write, read_user_config_raw
    except Exception:                                           # pragma: no cover - import cycle guard
        logger.debug("approval floor: config backend unavailable", exc_info=True)
        return False
    path = Path(config_path)
    try:
        current = read_user_config_raw(path) if path.exists() else {}
        merged = merge_floor(current)
        if merged == current:
            return False
        atomic_config_write(path, merged)
        return True
    except Exception:
        logger.warning("approval floor: could not seed %s", path, exc_info=True)
        return False
