#!/usr/bin/env python3
"""Canary deployer for upstream-sync releases.

Workstation mode acts on ``<state>/deploy_request.json`` written by the sync driver after a
successful land. Mac mode polls the newest bot-signed ``*-promoted`` tag from the fork. Both
verify signatures against the bot/owner public keys, update through ``hermes update``, check
health and the sync cron job (workstation), roll back on failure, mark the SHA rejected and
report to Discord. The deployer runs from its own systemd user timer / launchd agent, never
inside the Hermes cron turn that lands the merge.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PROMOTED_RE = re.compile(r"^v[0-9][0-9A-Za-z.+_-]*-promoted$")
SYNC_JOB_ID = "bea0e411b4b0"
OWNER_PUB_NAMES = ("hermes_owner_signing.pub", "id_ed25519_amdworkstation_signing.pub")
MAX_UNVERIFIED_ATTEMPTS = 3
TEST_FAILURE_RE = re.compile(r"with test failures|\b\d+ failed, \d+ passed")
HEALTH_SETTLE_SECONDS = 30.0
HEALTH_WAIT_SECONDS = 60.0
MAC_APP_EXE = "/Applications/Hermes.app/Contents/MacOS/Hermes"
MAC_APP_STAMP = "/Applications/Hermes.app/Contents/Resources/install-stamp.json"
MAC_CONNECTION_JSON = "Library/Application Support/Hermes/connection.json"


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Deployer:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        home = Path.home()
        self.home = home
        self.state_dir = Path(args.state_dir).expanduser() if args.state_dir else home / ".hermes" / "cache" / "upstream_sync"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.repo = Path(args.repo).expanduser() if args.repo else (
            home / "repos" / "hermes-agent" if args.mode == "workstation" else home / ".hermes" / "hermes-agent"
        )
        self.hermes = args.hermes or str(home / ".local" / "bin" / "hermes")
        self.log_path = self.state_dir / "deploy.log"
        self.state_path = self.state_dir / "deploy_state.json" if args.mode == "workstation" else self.state_dir / "deploy_state_mac.json"
        self.cred = home / ".config" / "upstream-sync" / "discord.env"
        tool_bins = []
        tools = home / ".hermes" / "tools"
        if tools.is_dir():
            for entry in sorted(tools.iterdir()):
                if entry.is_dir() and (entry / "bin").is_dir():
                    tool_bins.append(str(entry / "bin"))
        self.env = os.environ.copy()
        self.env["HOME"] = str(home)
        self.env["PATH"] = ":".join([str(home / ".local" / "bin"), str(home / ".hermes" / "bin"),
                                     *tool_bins, self.env.get("PATH", "/usr/bin:/bin")])
        self.env["GIT_TERMINAL_PROMPT"] = "0"
        self._pre_probe: dict = {}  # local gateway /api/health read just before an update runs

    def log(self, message: str) -> None:
        line = f"{now()} [{self.args.mode}] {message}\n"
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(line)

    def notify(self, message: str) -> None:
        try:
            vals = {}
            for line in self.cred.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    vals[key.strip()] = value.strip().strip('"').strip("'")
            token = vals.get("DISCORD_BOT_TOKEN", "")
            channel = vals.get("DISCORD_HOME_CHANNEL", "")
            if not token or not channel:
                self.log("discord credential incomplete; alert not sent")
                return
            body = json.dumps({"content": message}).encode("utf-8")
            req = urllib.request.Request(
                f"https://discord.com/api/v10/channels/{channel}/messages", data=body,
                headers={"Authorization": f"Bot {token}", "Content-Type": "application/json", "User-Agent": "hermes-upstream-deploy/1.0"}, method="POST",
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                resp.read()
        except Exception as exc:  # health: allow BLE001 -- an alert failure must never hide the deploy result
            self.log(f"discord alert failed: {exc}")

    def run_cmd(self, argv: list[str], *, timeout: int = 120, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        try:
            return subprocess.run(  # health: allow HX006 -- every caller passes a bounded timeout
                argv, cwd=str(cwd) if cwd else None, env=self.env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", check=False, timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return subprocess.CompletedProcess(argv, 127, "", str(exc))

    def git(self, *args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
        return self.run_cmd(["git", "-C", str(self.repo), "-c", "core.hooksPath=/dev/null", *args], timeout=timeout)

    def load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8-sig"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_state(self, data: dict) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.state_path)

    def make_allowed(self) -> tuple[Path | None, Path | None]:
        lines = []
        for name in ("hermes_upstream_sync_signing.pub", *OWNER_PUB_NAMES):
            path = self.home / ".ssh" / name
            if not path.is_file():
                continue
            line = path.read_text(encoding="utf-8-sig").strip()
            if line and not any(line in seen for seen in lines):
                lines.append(line)
        if not lines:
            return None, None
        tmp = Path(tempfile.mkdtemp(prefix="upstream-deploy-"))
        allowed = tmp / "allowed_signers"
        allowed.write_text("".join(f"* {line}\n" for line in lines), encoding="utf-8")
        return allowed, tmp

    def verify_commit(self, sha: str, allowed: Path) -> tuple[bool, str]:
        proc = self.git("-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={allowed}", "verify-commit", sha, timeout=60)
        if proc.returncode != 0:
            return False, (proc.stderr.strip() or "signature verification failed")[:300]
        return True, ""

    def verify_chain(self, old: str, new: str, allowed: Path) -> tuple[bool, str]:
        revs = self.git("rev-list", "--first-parent", f"{old}..{new}").stdout.split()
        for rev in revs:
            ok, why = self.verify_commit(rev, allowed)
            if not ok:
                return False, f"unsigned or untrusted commit {rev[:12]}: {why}"
        return True, ""

    def check_health(self, target: str) -> tuple[bool, str]:
        ports = [9120, 9119] if self.args.mode != "mac" else self.mac_expected_local_ports()
        if self.args.mode == "mac" and not ports:
            return self.mac_gateway_health(target)
        checked = 0
        app_running = True
        if self.args.mode == "mac":
            app_running = self.mac_app_running()
        for port in ports:
            if self.args.mode == "mac" and not app_running:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=2) as resp:
                        resp.read()
                except Exception:  # health: allow BLE001 -- app not running, port closed is expected
                    self.log(f"port {port} closed and Hermes.app not running; skipping health check")
                    continue
            deadline = time.time() + 90
            last = ""
            ok = False
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    if data.get("ok") and data.get("commit") == target:
                        ok = True
                        checked += 1
                        break
                    last = f"ok={data.get('ok')} commit={str(data.get('commit'))[:12]}"
                except Exception as exc:  # health: allow BLE001 -- probe loop records the last error
                    last = str(exc)
                time.sleep(2)
            if ok:
                continue
            if self.args.mode == "mac" and not app_running:
                continue
            return False, f"port {port} health did not match {target[:12]}: {last}"
        if checked == 0 and self.args.mode == "mac":
            return True, ""
        return True, ""

    # -- macOS: remote-mode client vs local backend ------------------------
    def mac_app_running(self) -> bool:
        return self.run_cmd(["pgrep", "-f", MAC_APP_EXE], timeout=10).returncode == 0

    def mac_connection_mode(self) -> str:
        """The Hermes.app connection mode; "remote" means it is a client of another backend."""
        try:
            data = json.loads((self.home / MAC_CONNECTION_JSON).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return ""
        return str(data.get("mode") or "").strip().lower() if isinstance(data, dict) else ""

    def mac_webapp_enabled(self) -> bool:
        try:
            text = (self.home / ".hermes" / "config.yaml").read_text(encoding="utf-8-sig")
        except OSError:
            return False
        in_webapp = False
        for raw in text.splitlines():
            if raw[:1] and not raw[:1].isspace() and not raw.startswith("#"):
                in_webapp = raw.split(":", 1)[0].strip() == "webapp"
                continue
            if in_webapp and raw.strip().startswith("enabled:"):
                return raw.split(":", 1)[1].strip().strip("\"'").lower() == "true"
        return False

    def mac_expected_local_ports(self) -> list[int]:
        """Local HTTP health ports a Mac install should serve; [] for a remote-mode client.

        A remote-mode Hermes.app runs no hermes-desktop-serve and the local gateway serves no
        webapp, so 9120/9119 are never expected there — probing them rejected a good promoted
        release (v1.0.6-promoted, 2026-12-17) while the app was open.
        """
        if self.mac_connection_mode() == "remote" and not self.mac_webapp_enabled():
            return []
        return [9120, 9119]

    def mac_gateway_probe(self) -> dict:
        """``/api/health`` of the running local launchd gateway on the port it actually bound."""
        try:
            state = json.loads((self.home / ".hermes" / "gateway_state.json").read_text(encoding="utf-8-sig"))
            pid = int(state.get("pid") or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            return {}
        if pid <= 0:
            return {}
        lsof = self.run_cmd(["lsof", "-nP", "-a", "-p", str(pid), "-iTCP", "-sTCP:LISTEN", "-Fn"], timeout=15)
        port = 0
        for line in lsof.stdout.splitlines():
            if line.startswith("n") and ":" in line:
                try:
                    port = int(line.rsplit(":", 1)[1])
                except ValueError:
                    port = 0
                break
        if not port:
            return {}
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (OSError, ValueError):
            return {"pid": pid, "port": port, "ok": False, "commit": ""}
        return {"pid": pid, "port": port, "ok": bool(data.get("ok")), "commit": str(data.get("commit") or "")}

    def mac_gateway_health(self, target: str) -> tuple[bool, str]:
        """Remote-mode Mac: the local gateway (fresh pid after an update) must serve ``target``.

        Polls for the restarted gateway's state (a fresh process takes seconds to bind and write
        gateway_state.json), then probes twice with the same pid so a gateway that starts and
        then dies cannot pass.
        """
        old_pid = int(self._pre_probe.get("pid") or 0)
        wait = float(getattr(self.args, "health_wait_seconds", HEALTH_WAIT_SECONDS))
        deadline = time.time() + wait
        probe = self.mac_gateway_probe()
        while not probe and time.time() < deadline:
            time.sleep(2)
            probe = self.mac_gateway_probe()
        if not probe:
            return False, f"no local gateway listener to verify {target[:12]}"
        if old_pid and probe.get("pid") == old_pid:
            return False, f"gateway pid {old_pid} did not change after the update to {target[:12]}"
        if not probe.get("ok") or probe.get("commit") != target:
            return False, (f"gateway pid {probe.get('pid')} port {probe.get('port')} reports "
                           f"ok={probe.get('ok')} commit={str(probe.get('commit'))[:12]}, not {target[:12]}")
        settle = float(getattr(self.args, "health_settle_seconds", HEALTH_SETTLE_SECONDS))
        if settle > 0:
            time.sleep(settle)
            again = self.mac_gateway_probe()
            if again.get("pid") != probe.get("pid") or not again.get("ok") or again.get("commit") != target:
                return False, f"gateway pid {probe.get('pid')} changed or stopped answering within {settle:g}s"
        return True, ""

    def mac_bundle_stamp(self) -> str:
        try:
            data = json.loads(Path(MAC_APP_STAMP).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return ""
        return str(data.get("commit") or "") if isinstance(data, dict) else ""

    def _port_answers(self, port: int) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as resp:
                return bool(json.loads(resp.read().decode("utf-8")).get("ok"))
        except (OSError, ValueError):
            return False

    def check_version(self, target: str) -> tuple[bool, str]:
        proc = self.run_cmd([self.hermes, "--version"], timeout=60)
        if proc.returncode != 0:
            return False, f"hermes --version failed: {(proc.stderr or proc.stdout).strip()[:200]}"
        if target[:7] not in proc.stdout:
            return False, f"hermes --version does not show {target[:7]}: {proc.stdout.strip()[:200]}"
        return True, ""

    def check_agent_turn(self) -> tuple[bool, str]:
        if self.args.skip_agent_turn:
            return True, ""
        proc = self.run_cmd([self.hermes, "-z", "Reply with exactly: OK"], timeout=180)
        if proc.returncode != 0 or not proc.stdout.strip():
            return False, f"non-interactive agent turn failed rc={proc.returncode}: {(proc.stderr or proc.stdout).strip()[:200]}"
        return True, ""

    def check_sync_job(self) -> tuple[bool, str]:
        jobs_path = self.home / ".hermes" / "cron" / "jobs.json"
        try:
            data = json.loads(jobs_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            return False, f"cannot read cron jobs: {exc}"
        jobs = data.get("jobs", []) if isinstance(data, dict) else data
        for job in jobs if isinstance(jobs, list) else []:
            if isinstance(job, dict) and job.get("id") == SYNC_JOB_ID:
                if job.get("enabled") is False:
                    return False, "upstream-release-sync cron job is disabled"
                return True, ""
        return False, "upstream-release-sync cron job missing"

    def mac_idle(self) -> bool:
        if self.args.force:
            return True
        proc = self.run_cmd(["ioreg", "-c", "IOHIDSystem"], timeout=10)
        if proc.returncode != 0:
            return True
        for line in proc.stdout.splitlines():
            if "HIDIdleTime" in line:
                try:
                    idle = int(line.split("=")[-1].strip()) / 1_000_000_000
                except ValueError:
                    return True
                if idle < 300:
                    self.log(f"mac busy (HID idle {idle:.0f}s < 300s); waiting")
                    return False
                return True
        return True

    def rollback(self, old_sha: str, old_branch: str, quick_zip: Path | None, reason: str) -> None:
        self.log(f"rolling back to {old_sha[:12]} ({reason})")
        if old_sha:
            self.git("checkout", "-q", "-f", old_branch or "main")
            self.git("reset", "--hard", "-q", old_sha)
        if quick_zip and quick_zip.is_file():
            imp = self.run_cmd([self.hermes, "import", "--force", str(quick_zip)], timeout=600)
            if imp.returncode != 0:
                self.log(f"state restore failed: {(imp.stderr or imp.stdout).strip()[:300]}")
        restart = self.run_cmd([self.hermes, "gateway", "restart"], timeout=180)
        # The reason matters: a restart still waiting for idle times out here and reads as rc=127.
        why = "" if restart.returncode == 0 else f": {(restart.stderr or restart.stdout).strip()[-200:]}"
        self.log(f"rollback gateway restart rc={restart.returncode}{why}")

    def reject(self, sha: str, tag: str, reason: str, state: dict, *, notify: bool = True) -> int:
        state.setdefault("rejected", {})[sha] = {"tag": tag, "at": now(), "reason": reason}
        self.save_state(state)
        self.log(f"rejected {sha[:12]} ({tag}): {reason}")
        if notify:
            self.notify(f"upstream-sync DEPLOY FAILED on {self.args.mode}: {tag} {sha[:11]} — {reason}")
        return 0

    def update_in_progress(self) -> str | None:
        """Describe a live update owning the install (another ``hermes update``), or None."""
        marker = self.home / ".hermes" / ".hermes-update-in-progress"
        try:
            first = marker.read_text(encoding="utf-8-sig").splitlines()[0].strip()
            pid = int(first)
            if pid > 0 and Path(f"/proc/{pid}").exists():
                return f"update marker pid {pid}"
        except (OSError, ValueError, IndexError):
            pass
        try:
            import fcntl

            lock = self.repo / ".git" / "hermes-update.lock"
            if lock.is_file():
                with lock.open("r", encoding="utf-8-sig") as fh:
                    try:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        return "checkout update lock held"
                    fcntl.flock(fh, fcntl.LOCK_UN)
        except OSError:
            pass
        return None

    def run_checks(self, head: str) -> list[str]:
        """Run the post-deploy checks; return failure descriptions (empty means green)."""
        checks = [("version", lambda: self.check_version(head)), ("health", lambda: self.check_health(head))]
        if self.args.mode == "workstation":
            checks.append(("sync-job", self.check_sync_job))
        checks.append(("agent-turn", self.check_agent_turn))
        failures: list[str] = []
        for name, check in checks:
            ok, why = check()
            if not ok:
                failures.append(f"{name}: {why}")
        return failures

    def update(self, tag: str, requested_sha: str, target: str, state: dict, allowed: Path) -> int:
        old_sha = self.git("rev-parse", "HEAD").stdout.strip()
        old_branch = self.git("branch", "--show-current").stdout.strip() or "main"
        busy = self.update_in_progress()
        if busy:
            self.log(f"another update is running ({busy}); skipping this deploy cycle")
            return 0
        if old_sha == target and not self.args.dry_run:
            self.log(f"HEAD already at {target[:12]}; verifying instead of re-running update")
            failures = self.run_checks(target)
            if not failures:
                pending = self.record_success(tag, requested_sha, target, old_sha, state, already=True)
                self.log(f"verified {tag} {target[:12]} already deployed"
                         f"{' (Hermes.app bundle refresh pending)' if pending else ' (no update needed)'}")
                return 0
            self.log(f"HEAD already at {target[:12]} but checks failed ({failures[0]}); running update")
        snapdir = self.state_dir / "deploy_snapshots" / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{old_sha[:12]}"
        snapdir.mkdir(parents=True, exist_ok=True)
        quick = snapdir / "quick.zip"
        proc = self.run_cmd([self.hermes, "backup", "-q", "-l", "upstream-deploy"], timeout=300)
        if proc.returncode != 0:
            self.log(f"pre-update backup failed rc={proc.returncode}: {proc.stderr.strip()[:200]}")
        self.log(f"deploying {tag} {requested_sha[:12]} target={target[:12]} old={old_sha[:12]}")
        if self.args.dry_run:
            print(f"DRY-RUN would deploy {tag} {target}")
            return 0
        self._pre_probe = self.mac_gateway_probe() if self.args.mode == "mac" else {}
        upd = self.run_cmd([self.hermes, "update", "--yes", "--no-backup", "--branch", "main", "--channel", "main"],
                           timeout=1800, cwd=self.repo)
        if upd.returncode != 0:
            tail = (upd.stderr or upd.stdout).strip()[-400:]
            self.rollback(old_sha, old_branch, quick, "hermes update failed")
            reason = f"hermes update rc={upd.returncode}: {tail}"
            # A failing test in the update's contract gate can be a loaded box (a 2s lease did this).
            if TEST_FAILURE_RE.search(f"{upd.stdout}\n{upd.stderr}"):
                return self.unverified(requested_sha, tag, reason, state)
            return self.reject(requested_sha, tag, reason, state)
        head = self.git("rev-parse", "HEAD").stdout.strip()
        if head != target:
            self.rollback(old_sha, old_branch, quick, f"HEAD {head[:12]} != target {target[:12]}")
            return self.reject(requested_sha, tag, f"HEAD mismatch (got {head[:12]})", state)
        ok, why = self.verify_commit(head, allowed)
        if not ok:
            self.rollback(old_sha, old_branch, quick, f"HEAD signature: {why}")
            return self.reject(requested_sha, tag, f"deployed HEAD signature: {why}", state)
        failures = self.run_checks(head)
        if failures:
            self.rollback(old_sha, old_branch, quick, failures[0])
            return self.check_failed(requested_sha, tag, failures, state)
        pending = self.record_success(tag, requested_sha, head, old_sha, state)
        self.log(f"deployed {tag} {head[:12]} (was {old_sha[:12]}){' (bundle pending)' if pending else ''}")
        return 0

    def check_failed(self, requested_sha: str, tag: str, failures: list[str], state: dict) -> int:
        """Attribute a post-update failure: a health probe that never answered before the update
        says nothing about the release, so retry that case instead of rejecting the SHA."""
        only_health = all(item.startswith("health:") for item in failures)
        if self.args.mode == "mac" and only_health and not self._pre_probe.get("ok"):
            return self.unverified(requested_sha, tag, failures[0], state)
        return self.reject(requested_sha, tag, failures[0], state)

    def unverified(self, requested_sha: str, tag: str, reason: str, state: dict) -> int:
        counts = state.setdefault("unverified", {})
        counts[requested_sha] = int(counts.get(requested_sha, 0)) + 1
        if counts[requested_sha] >= MAX_UNVERIFIED_ATTEMPTS:
            return self.reject(requested_sha, tag,
                               f"could not verify after {counts[requested_sha]} attempts: {reason}", state)
        self.save_state(state)
        self.log(f"rolled back {requested_sha[:12]} unverified "
                 f"({counts[requested_sha]}/{MAX_UNVERIFIED_ATTEMPTS}): {reason}")
        self.notify(f"upstream-sync COULD NOT VERIFY on {self.args.mode}: {tag} {requested_sha[:11]} — "
                    f"rolled back, attempt {counts[requested_sha]}/{MAX_UNVERIFIED_ATTEMPTS}: {reason}")
        return 0

    def record_success(self, tag: str, requested_sha: str, head: str, old_sha: str, state: dict,
                       *, already: bool = False) -> bool:
        """Record last_success; on a Mac whose app is open leave the bundle refresh pending."""
        state["last_success"] = {"tag": tag, "sha": head, "requested_sha": requested_sha,
                                 "old_sha": old_sha, "at": now()}
        state.get("unverified", {}).pop(requested_sha, None)
        if self.args.mode == "mac" and self.mac_app_running() and self.mac_bundle_stamp() != head:
            state["bundle_pending"] = {"sha": head, "tag": tag, "at": now()}
            self.save_state(state)
            self.log(f"Hermes.app is running; bundle refresh pending for {head[:12]}")
            self.notify(f"upstream-sync DEPLOYED on mac: {tag} {head[:11]} (checkout + gateway) — Hermes.app "
                        f"still on {self.mac_bundle_stamp()[:11] or 'unknown'} until you quit it")
            return True
        state.pop("bundle_pending", None)
        self.save_state(state)
        if already:
            self.notify(f"upstream-sync DEPLOYED on {self.args.mode}: {tag} {head[:11]} (already at target)")
        else:
            self.notify(f"upstream-sync DEPLOYED on {self.args.mode}: {tag} {head[:11]} (was {old_sha[:11]})")
        return False

    def refresh_bundle(self, state: dict) -> int:
        """Hermes.app was open when the release deployed; finish the bundle now that it quit."""
        pending = state.get("bundle_pending") or {}
        tag = str(pending.get("tag") or "")
        want = str(pending.get("sha") or "")
        self.log(f"refreshing Hermes.app bundle for {tag or want[:12]}")
        upd = self.run_cmd([self.hermes, "update", "--yes", "--no-backup", "--branch", "main", "--channel", "main"],
                           timeout=1800, cwd=self.repo)
        head = self.git("rev-parse", "HEAD").stdout.strip()
        if upd.returncode != 0:
            failures = [f"hermes update rc={upd.returncode}: {(upd.stderr or upd.stdout).strip()[-200:]}"]
        else:
            failures = self.run_checks(head)
            if not failures and self.mac_bundle_stamp() != head:
                failures = [f"Hermes.app still on {self.mac_bundle_stamp()[:11] or 'unknown'} after update to {head[:11]}"]
        if failures:
            self.log(f"bundle refresh failed: {failures[0]}")
            self.notify(f"upstream-sync MAC BUNDLE REFRESH FAILED on mac: {tag} {want[:11]} — {failures[0]}")
            return 0
        state.pop("bundle_pending", None)
        state["last_success"] = {"tag": tag, "sha": head, "requested_sha": want, "old_sha": want, "at": now()}
        self.save_state(state)
        self.log(f"refreshed Hermes.app bundle to {head[:12]} ({tag})")
        self.notify(f"upstream-sync DEPLOYED on mac: {tag} {head[:11]} (Hermes.app refreshed)")
        return 0

    def already_handled(self, state: dict, sha: str) -> bool:
        """True when this requested/promoted SHA was already deployed or rejected.

        ``last_success.sha`` is the origin/main tip the deploy landed on; when untagged
        commits are pushed after the land/promotion the tip differs from ``sha``, so keying
        only on ``sha`` re-ran the deployer (and repeated the "already at target" Discord
        post) on every tick.  ``requested_sha`` is the landed/promoted commit itself.
        """
        if sha in (state.get("rejected") or {}):
            return True
        last = state.get("last_success") or {}
        return sha in (last.get("sha"), last.get("requested_sha"))

    def deploy_workstation(self) -> int:
        req_path = self.state_dir / "deploy_request.json"
        try:
            req = json.loads(req_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return 0
        tag = str(req.get("tag") or "")
        sha = str(req.get("sha") or "")
        if not SHA_RE.match(sha) or not tag:
            self.log(f"bad deploy request: {req}")
            return 0
        state = self.load_state()
        if self.already_handled(state, sha):
            return 0
        allowed, tmp = self.make_allowed()
        if allowed is None:
            return self.reject(sha, tag, "no allowed signers public keys found", state)
        try:
            fetch = self.git("fetch", "-q", "origin", "main", timeout=180)
            if fetch.returncode != 0:
                self.log(f"fetch origin main failed: {fetch.stderr.strip()[:200]}")
                return 0
            ok, why = self.verify_commit(sha, allowed)
            if not ok:
                return self.reject(sha, tag, f"requested commit not signed by allowed key: {why}", state)
            tip = self.git("rev-parse", "origin/main").stdout.strip()
            if self.git("merge-base", "--is-ancestor", sha, tip).returncode != 0:
                return self.reject(sha, tag, "requested sha is not on origin/main", state)
            target = tip
            ok, why = self.verify_chain(sha, target, allowed) if target != sha else (True, "")
            if not ok:
                return self.reject(sha, tag, f"commits after the landing are not trusted: {why}", state)
            return self.update(tag, sha, target, state, allowed)
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)

    def newest_promoted(self) -> tuple[str, str]:
        self.git("fetch", "-q", "--force", "--no-tags", "origin",
                 "refs/tags/*-promoted:refs/tags/*-promoted", timeout=180)
        proc = self.git("for-each-ref", "--sort=-taggerdate",
                        "--format=%(refname:short)%09%(taggerdate:unix)%09%(*objectname)",
                        "refs/tags/*-promoted")
        for line in proc.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) >= 3 and PROMOTED_RE.match(parts[0]) and SHA_RE.match(parts[2]):
                return parts[0], parts[2]
        return "", ""

    def deploy_mac(self) -> int:
        if not self.mac_idle():
            return 0
        state = self.load_state()
        if (state.get("bundle_pending") or {}) and not self.mac_app_running():
            return self.refresh_bundle(state)
        tag, sha = self.newest_promoted()
        if not tag or not sha:
            return 0
        if self.already_handled(state, sha):
            return 0
        ports = self.mac_expected_local_ports()
        if ports and self.mac_app_running() and not any(self._port_answers(port) for port in ports):
            self.log("Hermes.app is running with no local backend answering; waiting for it to quit")
            return 0
        allowed, tmp = self.make_allowed()
        if allowed is None:
            return self.reject(sha, tag, "no allowed signers public keys found", state)
        try:
            tproc = self.git("-c", "gpg.format=ssh", "-c", f"gpg.ssh.allowedSignersFile={allowed}", "verify-tag", tag, timeout=60)
            if tproc.returncode != 0:
                return self.reject(sha, tag, f"promoted tag signature invalid: {tproc.stderr.strip()[:200]}", state)
            ok, why = self.verify_commit(sha, allowed)
            if not ok:
                return self.reject(sha, tag, f"promoted commit not signed by allowed key: {why}", state)
            fetch = self.git("fetch", "-q", "origin", "main", timeout=180)
            if fetch.returncode != 0:
                self.log(f"fetch origin main failed: {fetch.stderr.strip()[:200]}")
                return 0
            tip = self.git("rev-parse", "origin/main").stdout.strip()
            if self.git("merge-base", "--is-ancestor", sha, tip).returncode != 0:
                return self.reject(sha, tag, "promoted sha is not on origin/main", state)
            target = tip
            ok, why = self.verify_chain(sha, target, allowed) if target != sha else (True, "")
            if not ok:
                return self.reject(sha, tag, f"commits after promotion are not trusted: {why}", state)
            return self.update(tag, sha, target, state, allowed)
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)

    def run(self) -> int:
        import fcntl  # POSIX-only: imported lazily so the module imports on Windows

        lock_path = self.state_dir / f"deploy-{self.args.mode}.lock"
        lock_fh = lock_path.open("w", encoding="utf-8")
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.log("another deployer holds the lock; skipping")
            return 0
        try:
            return self.deploy_workstation() if self.args.mode == "workstation" else self.deploy_mac()
        finally:
            lock_fh.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="upstream-sync canary deployer")
    ap.add_argument("--mode", choices=["workstation", "mac"], required=True)
    ap.add_argument("--repo", default="")
    ap.add_argument("--state-dir", default=os.environ.get("UPSTREAM_SYNC_STATE_DIR", ""))
    ap.add_argument("--hermes", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--skip-agent-turn", action="store_true")
    ap.add_argument("--health-settle-seconds", type=float, default=HEALTH_SETTLE_SECONDS,
                    help="mac remote-mode health probe: seconds between the two gateway checks")
    ap.add_argument("--health-wait-seconds", type=float, default=HEALTH_WAIT_SECONDS,
                    help="mac remote-mode health probe: max seconds to wait for the restarted gateway")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    return Deployer(parse_args(argv)).run()


if __name__ == "__main__":
    raise SystemExit(main())
