"""Hermetic checks for scripts/fork/upstream_sync/upstream_sync_deploy.py (Mac remote mode).

The MacBook is a remote-mode Hermes.app client: no local desktop-serve on 9119 and no webapp on
9120, the local launchd gateway answers /api/health on an ephemeral port.  The deployer must
verify the gateway it actually runs, not reject every promoted release because 9120 is closed.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync" / "upstream_sync_deploy.py"
OLD = "1" * 40
TAG_SHA = "2" * 40
TARGET = "3" * 40


def _load_module():
    spec = importlib.util.spec_from_file_location("upstream_sync_deploy_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


mod = _load_module()


class _Resp:
    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self) -> _Resp:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


class FakeDeployer(mod.Deployer):
    """The real deployer with its OS commands scripted; state and config files are real."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **opts: object) -> None:
        monkeypatch.setenv("HOME", str(tmp_path))
        args = mod.parse_args(["--mode", str(opts.get("mode", "mac")),
                               "--state-dir", str(tmp_path / "state"),
                               "--repo", str(tmp_path / "repo"),
                               "--hermes", str(tmp_path / "bin" / "hermes"),
                               "--health-settle-seconds", "0",
                               "--health-wait-seconds", "0",
                               "--skip-agent-turn"])
        super().__init__(args)
        self.app_running = bool(opts.get("app_running", True))
        self.head = str(opts.get("head", OLD))
        self.tip = str(opts.get("tip", TARGET))
        self.update_to = str(opts.get("update_to", TARGET))
        self.update_rc = int(opts.get("update_rc", 0))
        self.gateway_pid = 0
        self.gateway_port = 0
        self.gateway_commit = ""
        self.promoted_sha = TAG_SHA
        self.on_update = None
        self.commands: list[list[str]] = []
        self.git_calls: list[list[str]] = []
        self.notes: list[str] = []
        self.overrides: dict[str, object] = {
            "mac_idle": True,
            "check_agent_turn": (True, ""),
            "verify_commit": (True, ""),
            "notify": None,  # filled by _capture_notes
        }
        self._capture_notes()

    def _capture_notes(self) -> None:
        def notify(message: str) -> None:
            self.notes.append(message)
        self.notify = notify  # type: ignore[method-assign]

    def set_gateway(self, pid: int, port: int, commit: str) -> None:
        self.gateway_pid, self.gateway_port, self.gateway_commit = pid, port, commit
        (self.home / ".hermes").mkdir(parents=True, exist_ok=True)
        (self.home / ".hermes" / "gateway_state.json").write_text(
            json.dumps({"pid": pid, "code_sha": commit}), encoding="utf-8")

    def mac_idle(self) -> bool:
        return bool(self.overrides["mac_idle"])

    def check_agent_turn(self) -> tuple[bool, str]:
        return self.overrides["check_agent_turn"]  # type: ignore[return-value]

    def verify_commit(self, sha: str, allowed: Path) -> tuple[bool, str]:
        return self.overrides["verify_commit"]  # type: ignore[return-value]

    def run_cmd(self, argv: list[str], *, timeout: int = 120, cwd: Path | None = None):
        self.commands.append(list(argv))
        name = Path(argv[0]).name
        if name == "pgrep":
            return subprocess.CompletedProcess(argv, 0 if self.app_running else 1, "", "")
        if name == "lsof":
            out = f"p{self.gateway_pid}\n"
            if self.gateway_port:
                out += f"n127.0.0.1:{self.gateway_port}\n"
            return subprocess.CompletedProcess(argv, 0 if self.gateway_port else 1, out, "")
        if name == "hermes":
            sub = argv[1] if len(argv) > 1 else ""
            if sub == "update":
                if self.on_update is not None:
                    self.on_update(self)
                return subprocess.CompletedProcess(argv, self.update_rc, "updated", "")
            if sub == "backup":
                return subprocess.CompletedProcess(argv, 0, "", "")
            if sub == "--version":
                return subprocess.CompletedProcess(argv, 0, f"Hermes Agent v1.0.8+1.g{self.head[:7]}", "")
            if sub == "-z":
                return subprocess.CompletedProcess(argv, 0, "OK", "")
        raise AssertionError(f"unexpected command {argv}")

    def git(self, *args: str, timeout: int = 120):
        self.git_calls.append(list(args))
        a = list(args)
        if "verify-commit" in a or "verify-tag" in a:
            return subprocess.CompletedProcess(a, 0, "", "")
        if a[:1] == ["fetch"]:
            return subprocess.CompletedProcess(a, 0, "", "")
        if a[:1] == ["for-each-ref"]:
            return subprocess.CompletedProcess(a, 0, f"v1.0.8-promoted\t1797900000\t{self.promoted_sha}\n", "")
        if a[:2] == ["rev-list", "--first-parent"]:
            return subprocess.CompletedProcess(a, 0, "", "")
        if a[:1] == ["merge-base"]:
            return subprocess.CompletedProcess(a, 0, "", "")
        if a[:2] == ["rev-parse", "HEAD"]:
            return subprocess.CompletedProcess(a, 0, self.head, "")
        if a[:2] == ["rev-parse", "origin/main"]:
            return subprocess.CompletedProcess(a, 0, self.tip, "")
        if a[:2] == ["branch", "--show-current"]:
            return subprocess.CompletedProcess(a, 0, "main", "")
        return subprocess.CompletedProcess(a, 0, "", "")


def _wire_env(tmp_path: Path, fake: FakeDeployer, monkeypatch: pytest.MonkeyPatch, *, remote: bool = True,
              webapp: bool = False, stamp: str = "") -> Path:
    """Write connection.json, config.yaml, the fake app stamp and the urlopen stub."""
    conn = tmp_path / "Library" / "Application Support" / "Hermes" / "connection.json"
    conn.parent.mkdir(parents=True, exist_ok=True)
    conn.write_text(json.dumps({"mode": "remote" if remote else "local"}), encoding="utf-8")
    cfg = tmp_path / ".hermes" / "config.yaml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(("webapp:\n  enabled: true\n  port: 9120\n" if webapp else "model: x\n"), encoding="utf-8")
    stamp_path = tmp_path / "install-stamp.json"
    stamp_path.write_text(json.dumps({"commit": stamp}), encoding="utf-8")
    monkeypatch.setattr(mod, "MAC_APP_STAMP", str(stamp_path))

    def urlopen(url: str, timeout: float | None = None):
        if fake.gateway_port and f"127.0.0.1:{fake.gateway_port}/api/health" in url:
            return _Resp({"ok": True, "commit": fake.gateway_commit})
        raise OSError(f"Connection refused: {url}")

    monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
    (tmp_path / "bin").mkdir(exist_ok=True)
    (tmp_path / ".ssh").mkdir(exist_ok=True)
    (tmp_path / ".ssh" / "hermes_owner_signing.pub").write_text("ssh-ed25519 AAAA owner\n", encoding="utf-8")
    return stamp_path


def test_remote_mode_mac_expects_no_local_9120_9119(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch)
    _wire_env(tmp_path, fake, monkeypatch, remote=True)
    assert fake.mac_expected_local_ports() == []

    _wire_env(tmp_path, fake, monkeypatch, remote=False)
    assert fake.mac_expected_local_ports() == [9120, 9119]

    _wire_env(tmp_path, fake, monkeypatch, remote=True, webapp=True)
    assert fake.mac_expected_local_ports() == [9120, 9119]


def test_remote_mode_health_probes_the_gateway_ephemeral_port(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch, app_running=True)
    _wire_env(tmp_path, fake, monkeypatch, remote=True)
    fake.set_gateway(1140, 49224, TARGET)
    ok, why = fake.check_health(TARGET)
    assert ok, why
    assert any("lsof" in cmd[0] for cmd in fake.commands)
    probe_ports = [cmd for cmd in fake.commands if Path(cmd[0]).name == "lsof"]
    assert probe_ports and "1140" in probe_ports[0]

    fake.set_gateway(1140, 49224, OLD)
    ok, why = fake.check_health(TARGET)
    assert not ok and "reports" in why

    fake._pre_probe = {"pid": 1140, "ok": True}
    fake.set_gateway(1140, 49224, TARGET)
    ok, why = fake.check_health(TARGET)
    assert not ok and "did not change" in why


def test_remote_mode_health_fails_without_a_gateway_listener(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch, app_running=True)
    _wire_env(tmp_path, fake, monkeypatch, remote=True)
    ok, why = fake.check_health(TARGET)
    assert not ok and "no local gateway listener" in why


def test_gateway_health_waits_for_the_restarted_gateway_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch, app_running=True)
    _wire_env(tmp_path, fake, monkeypatch, remote=True)
    fake.args.health_wait_seconds = 5.0
    fake._pre_probe = {"pid": 1000, "ok": True}
    calls = {"n": 0}
    good = {"pid": 2000, "port": 50001, "ok": True, "commit": TARGET}

    def probe() -> dict:
        calls["n"] += 1
        return {} if calls["n"] < 3 else good

    fake.mac_gateway_probe = probe  # type: ignore[method-assign]
    ok, why = fake.check_health(TARGET)
    assert ok, why
    assert calls["n"] >= 3


def test_health_failure_without_a_pre_update_probe_does_not_reject(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch, app_running=True)
    _wire_env(tmp_path, fake, monkeypatch, remote=True)
    state: dict = {}
    fake._pre_probe = {"pid": 1140, "ok": False, "commit": OLD}
    for _ in range(2):
        assert fake.check_failed(TARGET, "v1.0.8", ["health: no local gateway listener to verify x"], state) == 0
    assert TARGET not in (state.get("rejected") or {})
    assert state["unverified"][TARGET] == 2
    assert any("COULD NOT VERIFY" in note for note in fake.notes)

    fake.check_failed(TARGET, "v1.0.8", ["health: no local gateway listener to verify x"], state)
    assert TARGET in state["rejected"]

    # A probe that answered before the update attributes the failure to the release at once.
    state2: dict = {}
    fake._pre_probe = {"pid": 1140, "ok": True, "commit": OLD}
    fake.check_failed(TARGET, "v1.0.8", ["health: gateway reports old"], state2)
    assert TARGET in state2["rejected"]


@pytest.mark.parametrize(("output", "rejected_at_once"), [
    ("=== 1 failed, 57 passed in 85.80s ===\n=== 1 file with test failures ===", False),
    ("error: could not resolve dependencies", True),
])
def test_a_failing_test_in_the_update_is_retried_and_other_failures_reject(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str, rejected_at_once: bool) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch, update_rc=1)
    real = fake.run_cmd

    def run_cmd(argv: list[str], *, timeout: int = 120, cwd: Path | None = None):
        proc = real(argv, timeout=timeout, cwd=cwd)
        if Path(argv[0]).name == "hermes" and argv[1:2] == ["update"]:
            return subprocess.CompletedProcess(argv, 1, output, "")
        return proc

    monkeypatch.setattr(fake, "run_cmd", run_cmd)
    monkeypatch.setattr(fake, "rollback", lambda *_a: None)
    monkeypatch.setattr(fake, "update_in_progress", lambda: "")
    state: dict = {}

    def attempt() -> None:
        fake.update("v1.0.8", TARGET, TARGET, state, tmp_path / "allowed_signers")

    attempt()
    assert (TARGET in (state.get("rejected") or {})) is rejected_at_once
    attempt()
    attempt()
    assert TARGET in state["rejected"]


def test_deploy_mac_remote_mode_with_app_open_uses_gateway_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch, app_running=True, head=OLD, tip=TARGET, update_to=TARGET)
    stamp = _wire_env(tmp_path, fake, monkeypatch, remote=True, stamp=OLD)
    fake.set_gateway(1000, 50000, OLD)

    def on_update(d: FakeDeployer) -> None:
        d.head = TARGET
        stamp.write_text(json.dumps({"commit": TARGET}), encoding="utf-8")
        d.set_gateway(2000, 50001, TARGET)

    fake.on_update = on_update
    fake.deploy_mac()

    state = json.loads((tmp_path / "state" / "deploy_state_mac.json").read_text(encoding="utf-8"))
    assert state["last_success"]["sha"] == TARGET
    assert "rejected" not in state or TARGET not in state["rejected"]
    assert any("DEPLOYED on mac" in note for note in fake.notes)
    # The old deployer would have probed 9120/9119 and rejected on Connection refused.
    assert not any("9120" in " ".join(cmd) for cmd in fake.commands)


def test_bundle_pending_while_app_open_then_refreshed_when_it_quits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeDeployer(tmp_path, monkeypatch, app_running=True, head=TARGET, tip=TARGET, update_to=TARGET)
    stamp = _wire_env(tmp_path, fake, monkeypatch, remote=True, stamp=OLD)
    fake.set_gateway(2000, 50001, TARGET)

    pending = fake.record_success("v1.0.8", TARGET, TARGET, OLD, {})
    assert pending is True
    assert any("Hermes.app still on" in note for note in fake.notes)
    (tmp_path / "state").mkdir(exist_ok=True)
    state = {"last_success": {"tag": "v1.0.8", "sha": TARGET},
             "bundle_pending": {"sha": TARGET, "tag": "v1.0.8", "at": "2026-12-21T23:00:00Z"}}
    (tmp_path / "state" / "deploy_state_mac.json").write_text(json.dumps(state), encoding="utf-8")

    # Next tick: the app has quit, so the pending bundle is refreshed before the last_success skip.
    fake.app_running = False
    fake.set_gateway(3000, 50002, TARGET)

    def on_update(d: FakeDeployer) -> None:
        stamp.write_text(json.dumps({"commit": TARGET}), encoding="utf-8")
        d.set_gateway(4000, 50003, TARGET)

    fake.on_update = on_update
    fake.deploy_mac()

    state = json.loads((tmp_path / "state" / "deploy_state_mac.json").read_text(encoding="utf-8"))
    assert "bundle_pending" not in state
    assert state["last_success"]["sha"] == TARGET
    assert any("Hermes.app refreshed" in note for note in fake.notes)
    updates = [cmd for cmd in fake.commands if len(cmd) > 1 and Path(cmd[0]).name == "hermes" and cmd[1] == "update"]
    assert updates, "the pending bundle refresh must run hermes update"


def test_promoted_tag_already_deployed_before_tip_moved_is_a_quiet_noop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """v1.0.8-promoted landed at TAG_SHA; untagged commits then moved main to LATER. The next
    30-minute tick must not re-verify and re-post \"already at target\" forever."""
    later = "4" * 40
    fake = FakeDeployer(tmp_path, monkeypatch, app_running=True, head=later, tip=later, update_to=later)
    _wire_env(tmp_path, fake, monkeypatch, remote=True, stamp=later)
    fake.promoted_sha = TAG_SHA
    fake.check_version = lambda target: (True, "")  # type: ignore[method-assign]
    fake.check_health = lambda target: (True, "")  # type: ignore[method-assign]

    fake.deploy_mac()
    state = json.loads((tmp_path / "state" / "deploy_state_mac.json").read_text(encoding="utf-8"))
    assert state["last_success"]["sha"] == later
    assert state["last_success"]["requested_sha"] == TAG_SHA
    assert len(fake.notes) == 1 and "(already at target)" in fake.notes[0]

    # Next tick: same promoted tag, tip still LATER. Must be silent and must not touch anything.
    fake.deploy_mac()
    assert fake.notes == [fake.notes[0]], fake.notes
    updates = [cmd for cmd in fake.commands if len(cmd) > 1 and Path(cmd[0]).name == "hermes" and cmd[1] == "update"]
    assert not updates

    # The guard keys on the requested commit, not only on the deployed tip.
    assert fake.already_handled({"last_success": {"sha": later, "requested_sha": TAG_SHA}}, TAG_SHA)
    assert not fake.already_handled({"last_success": {"sha": later, "requested_sha": TAG_SHA}}, "5" * 40)
    assert fake.already_handled({"rejected": {TAG_SHA: {"tag": "v1.0.8-promoted"}}}, TAG_SHA)
