"""Tests for upstream-sync dependency provisioning helpers (provision.py)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SYNC_DIR = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import provision


def test_dependency_change_triggers() -> None:
    assert provision.python_deps_changed(frozenset({"uv.lock"}))
    assert provision.python_deps_changed(frozenset({"pm/environments.py"}))
    assert provision.python_deps_changed(frozenset({"pyproject.toml"}))
    assert provision.python_deps_changed(frozenset({"setup.py"}))
    assert not provision.python_deps_changed(frozenset({"gateway/session.py", "apps/desktop/package.json"}))
    assert provision.node_deps_changed(frozenset({"pnpm-lock.yaml"}))
    assert provision.node_deps_changed(frozenset({"pnpm-workspace.yaml"}))
    assert provision.node_deps_changed(frozenset({"apps/desktop/package.json"}))
    assert not provision.node_deps_changed(frozenset({"uv.lock", "pyproject.toml"}))


def test_parse_shell_exports_handles_both_quoting_styles() -> None:
    text = ("export PATH='/usr/bin:/bin'\nexport __HERMES_TEST_PYTHON=/x/venv/bin/python\n"
            'export NAME="a b"\nNOT AN EXPORT\n')
    parsed = provision.parse_shell_exports(text)
    assert parsed["PATH"] == "/usr/bin:/bin"
    assert parsed["__HERMES_TEST_PYTHON"] == "/x/venv/bin/python"
    assert parsed["NAME"] == "a b"


def test_sandbox_argv_has_an_empty_home_binds_and_never_copies_the_callers_env(tmp_path: Path) -> None:
    home = tmp_path / "home"
    checkout = home / "state" / "merged"
    installs = home / ".hermes" / "installs"
    tools = home / ".hermes" / "tools"
    checkout.mkdir(parents=True)
    installs.mkdir(parents=True)
    tools.mkdir(parents=True)
    argv = provision.sandbox_argv(["echo", "hi"], checkout=checkout, home=home, network=True, tools_rw=True)
    assert argv is not None
    joined = " ".join(argv)
    assert "--unshare-net" not in argv
    assert "--tmpfs" in argv and str(home) in argv
    assert "--clearenv" in argv
    assert str(checkout) in argv and str(tools) in argv
    key = provision.install_key(checkout)
    assert str(installs / key) in argv
    assert ".ssh" not in joined
    assert "TOKEN" not in joined and "SSH_AUTH_SOCK" not in joined
    offline = provision.sandbox_argv(["echo", "hi"], checkout=checkout, home=home, network=False)
    assert offline is not None and "--unshare-net" in offline


def test_gc_keeps_the_newest_two_candidates_and_never_deletes_a_foreign_dir(tmp_path: Path) -> None:
    home = tmp_path / "home"
    state = tmp_path / "state"
    installs = home / ".hermes" / "installs"
    installs.mkdir(parents=True)
    state.mkdir()
    for i in range(4):
        key = f"key{i}"
        checkout = state / "regress" / f"rid{i}" / "merged"
        (installs / key / "inputs").mkdir(parents=True)
        (installs / key / "inputs" / ".project-root").write_text(str(checkout), encoding="utf-8")
        provision.register_provisioned(state, key=key, checkout=str(checkout), tag=f"v1.0.{i}")
    foreign_checkout = tmp_path / "elsewhere" / "checkout"
    (installs / "foreign" / "inputs").mkdir(parents=True)
    (installs / "foreign" / "inputs" / ".project-root").write_text(str(foreign_checkout), encoding="utf-8")
    entries = provision.load_provisioned(state)
    # Make the registry order deterministic by timestamp text.
    for i, entry in enumerate(sorted(entries, key=lambda e: e["key"])):
        entry["at"] = f"2026-12-2{i}T00:00:00Z"
    (state / "provisioned.json").write_text(json.dumps(entries), encoding="utf-8")
    removed = provision.gc_installs(state, home=home)
    assert sorted(removed) == ["key0", "key1"]
    assert (installs / "key2").is_dir() and (installs / "key3").is_dir()
    assert (installs / "foreign").is_dir()  # not a checkout under the state dir: untouched
    assert [e["key"] for e in provision.load_provisioned(state)] == ["key2", "key3"] or \
        {e["key"] for e in provision.load_provisioned(state)} == {"key2", "key3"}


def test_provision_testenv_refuses_a_checkout_without_setup_script(tmp_path: Path) -> None:
    res = provision.provision_testenv(tmp_path / "empty-checkout", home=tmp_path / "home")
    assert res["ok"] is False and "setup-hermes.sh" in res["error"]
