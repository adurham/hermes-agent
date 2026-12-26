"""Tests for upstream-sync dependency provisioning helpers (provision.py)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

SYNC_DIR = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import provision
import regress_check as rc
import sync_upstream_release as drv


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
    pool = str(installs / "test-environments")  # pm's shared test environments must survive the sandbox
    assert argv[argv.index(pool) - 1] == "--bind"
    assert ".ssh" not in joined
    assert "TOKEN" not in joined and "SSH_AUTH_SOCK" not in joined
    offline = provision.sandbox_argv(["echo", "hi"], checkout=checkout, home=home, network=False)
    assert offline is not None and "--unshare-net" in offline


def test_the_comparison_and_the_gate_build_their_own_test_environment(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """pm's pooled layout keeps no interpreter under a checkout, and retires the old per-checkout ones."""
    built = tmp_path / "python"
    built.write_text("", encoding="utf-8")
    seen: list[Path] = []
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(provision, "provision_testenv",
                        lambda checkout, **_kw: seen.append(checkout) or {"ok": True, "test_python": str(built)})
    monkeypatch.setattr(rc, "clone_at", lambda _src, dest, _rev: dest.mkdir(parents=True) or "")

    assert rc.base_testenv(tmp_path / "staging", tmp_path / "work", "abc", "v1", tmp_path) == (str(built), "")

    sync = drv.Sync(drv.parse_args(["--repo", str(tmp_path / "staging"), "--state-dir", str(tmp_path / "state")]))
    env, tmp = sync.gate_env("abc", "v1")
    drv.shutil.rmtree(tmp, ignore_errors=True)
    assert env["HERMES_PYTHON"] == env["UPSTREAM_SYNC_TEST_PYTHON"] == str(built)
    assert seen == [tmp_path / "work" / "envbase", sync.repo]


def test_the_comparison_sandbox_gives_the_suite_a_home_outside_the_hermes_tree(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The compared trees live under ~/.hermes, which the suite's real-home guard refuses to touch."""
    home = tmp_path / "home"
    work = home / ".hermes" / "cache" / "regress"
    work.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(rc.shutil, "which", lambda _name: "/usr/bin/bwrap")

    argv = rc.sandbox_argv(["true"], work=work, staging=tmp_path)

    assert not Path(argv[argv.index("HOME") + 1]).is_relative_to(home / ".hermes")
    assert (work / "vartmp" / "home").is_dir()


def test_both_sandboxes_bind_an_install_whose_venv_python_links_into_the_tool_store(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The regression check provisions the test env under its own key; the venv's python is a symlink."""
    home = tmp_path / "home"
    tool = home / ".hermes" / "tools" / "python" / "bin" / "python3"
    venv_python = home / ".hermes" / "installs" / "otherkey" / "venv" / "bin" / "python"
    tool.parent.mkdir(parents=True)
    venv_python.parent.mkdir(parents=True)
    tool.write_text("", encoding="utf-8")
    venv_python.symlink_to(tool)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(drv.shutil, "which", lambda name: f"/usr/bin/{name}")
    sync = drv.Sync(drv.parse_args(["--repo", str(home / "staging"), "--state-dir", str(tmp_path / "state")]))
    argv = sync._sandbox_argv(["true"], {"HERMES_PYTHON": str(venv_python)}, tmp_path / "work")
    assert str(home / ".hermes" / "installs" / "otherkey") in argv
    assert rc.install_dir_of(str(venv_python)) == home / ".hermes" / "installs" / "otherkey"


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
