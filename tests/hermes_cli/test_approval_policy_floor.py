"""The host approval floor: a new home starts with the ps5 stop-deny, and a home's own values survive.

Measured defect this pins (kanban t_a532000e, 2026-11-25): ``create_profile`` seeded the launch
profile's MODEL block and nothing else, so a new profile's ``approvals.deny`` was ``[]`` and the
``systemctl --user stop ps5-deploy-*`` decision fell back to the smart-approval model call.
"""
import fnmatch

import yaml

from hermes_cli.approval_policy_floor import (
    APPROVAL_FLOOR_ALLOWLIST,
    APPROVAL_FLOOR_DENY,
    floor_config,
    merge_floor,
    seed_floor_config,
)


def _denies(command):
    return [pattern for pattern in APPROVAL_FLOOR_DENY
            if fnmatch.fnmatchcase(command.lower(), pattern.lower())]


def test_floor_denies_every_stop_form_the_incident_could_arrive_in():
    for command in (
        "systemctl --user stop ps5-deploy-canary-x",
        "systemctl --user stop ps5-deploy-canary-x.service",
        "systemctl stop ps5-deploy-canary-x",
        "systemctl --user restart ps5-deploy-canary-x",
        "systemctl --user --no-block stop ps5-deploy-canary-x",
    ):
        assert _denies(command), command


def test_floor_leaves_the_operator_hatch_reachable():
    # A deny that traps the lane is worse than the stop it prevents: kill --signal=SIGTERM must not
    # match any floor glob.
    assert _denies("systemctl --user kill --signal=SIGTERM ps5-deploy-canary-x") == []


def test_floor_allowlists_a_read_only_grep_of_the_stop_text():
    command = "grep -n 'systemctl --user stop' f"
    assert any(fnmatch.fnmatchcase(command, pattern) for pattern in APPROVAL_FLOOR_ALLOWLIST)


def test_floor_config_is_the_two_keys():
    assert floor_config() == {"approvals": {"deny": list(APPROVAL_FLOOR_DENY)},
                              "command_allowlist": list(APPROVAL_FLOOR_ALLOWLIST)}


def test_merge_is_a_union_that_keeps_the_homes_own_entries():
    mine = {"approvals": {"deny": ["rm -rf /srv/*"], "mode": "smart"},
            "command_allowlist": ["podman *", "grep *"]}
    merged = merge_floor(mine)
    assert merged["approvals"]["mode"] == "smart"
    assert merged["approvals"]["deny"][0] == "rm -rf /srv/*"
    assert set(APPROVAL_FLOOR_DENY) <= set(merged["approvals"]["deny"])
    # Already-carried entries are not duplicated, and order of the home's own list is kept.
    assert merged["command_allowlist"][:2] == ["podman *", "grep *"]
    assert merged["command_allowlist"].count("grep *") == 1
    assert set(APPROVAL_FLOOR_ALLOWLIST) <= set(merged["command_allowlist"])


def test_merge_does_not_mutate_its_input():
    mine = {"approvals": {"deny": ["x"]}}
    merge_floor(mine)
    assert mine == {"approvals": {"deny": ["x"]}}


def test_seed_creates_the_file_then_is_a_no_op(tmp_path):
    path = tmp_path / "config.yaml"
    assert seed_floor_config(path) is True
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert list(APPROVAL_FLOOR_DENY) == written["approvals"]["deny"]
    assert list(APPROVAL_FLOOR_ALLOWLIST) == written["command_allowlist"]
    assert seed_floor_config(path) is False           # second run: the union is a no-op


def test_seed_widens_an_existing_config_without_dropping_its_keys(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({"model": {"default": "m", "provider": "p"},
                                    "approvals": {"mode": "manual", "deny": ["rm -rf /srv/*"]}}),
                    encoding="utf-8")
    assert seed_floor_config(path) is True
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert written["model"] == {"default": "m", "provider": "p"}
    assert written["approvals"]["mode"] == "manual"
    assert written["approvals"]["deny"][0] == "rm -rf /srv/*"
    assert set(APPROVAL_FLOOR_DENY) <= set(written["approvals"]["deny"])
