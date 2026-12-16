#!/usr/bin/env python3
"""Staged, six-hourly sync of the latest stable Hermes upstream release into the fork.

The sync never runs in the live checkout. It stages the merge in its own clone
(default ``~/repos/hermes-agent-upstream-sync``), classifies it, and:

* Tier 0 -- clean merge: in ``report`` mode it says so (repeating daily while
  the tag is unmerged); in ``land`` mode it makes a signed merge commit, runs
  the gate command, pushes the target ref and verifies the remote moved.
  ``--target-ref`` lets a rehearsal push to a throwaway branch.
* Tier 1 -- a conflict in a path with a deterministic resolver (``RESOLVERS``):
  resolved in the staging tree, otherwise treated like Tier 0.
* Tier 2 -- any other conflict, or an incoming diff touching a sensitive path
  (``SENSITIVE_PREFIXES``): leaves the staging tree clean, writes a handoff
  file under ``<state-dir>/handoff/<tag>.md`` and announces it (repeating every
  24h while unresolved).

Output contract (``--no-agent`` cron): silent when there is nothing new. One
line per tag state change, unresolved handoff / clean-ready / error (daily
repeat), and a stale-run watchdog; progress goes to ``<state-dir>/sync.log``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_REPO = Path.home() / "repos" / "hermes-agent-upstream-sync"
DEFAULT_LIVE_REPO = Path.home() / "repos" / "hermes-agent"
DEFAULT_STATE_DIR = Path.home() / ".hermes" / "cache" / "upstream_sync"
DEFAULT_SIGNING_KEY = Path.home() / ".ssh" / "hermes_upstream_sync_signing"
DEFAULT_UPSTREAM = "NousResearch/hermes-agent"
DEFAULT_ORIGIN_URL = "https://github.com/adurham/hermes-agent.git"
COMMIT_NAME = "Hermes Upstream Sync"
COMMIT_EMAIL = "amdnative@gmail.com"
DEFAULT_MIN_AGE_HOURS = 24.0
REALERT_HOURS = 24.0
WATCHDOG_HOURS = 26.0
PUSH_ATTEMPTS = 3

# path -> resolver name. A conflict in a listed path is Tier 1: the land path
# resolves it deterministically. Any other conflict makes the run Tier 2 (handoff).
RESOLVERS: dict[str, str] = {"FORK.md": "fork_log"}

# Incoming upstream changes touching these paths always go to a human, even when
# the merge itself is clean: they change the gate, the fork's own tooling, or CI.
SENSITIVE_PREFIXES = (
    "scripts/fork/",
    "scripts/check",
    "scripts/pre_push.py",
    "hermes_cli/update_contract_gate.py",
    "tests/home_io_guard.py",
    "tests/_fixtures/live_system_guard.py",
    ".github/workflows/",
)

# Default gate: the pinned gate script deployed beside this driver.
DEFAULT_GATE_CMD = f"bash {Path(__file__).resolve().parent / 'gate.sh'}"


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(repo: Path, *args: str, check: bool = False, timeout: int = 120) -> subprocess.CompletedProcess:
    """Run git with hooks disabled: the gate command owns every check explicitly."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args],
        capture_output=True, text=True, check=check, env=env, timeout=timeout,
    )


def upstream_url(upstream: str) -> str:
    return f"https://github.com/{upstream}.git"


def _ts(iso: object) -> float:
    if not isinstance(iso, str):
        return 0.0
    try:
        return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return 0.0


def _semver(tag: str) -> tuple[int, int, int] | None:
    m = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


_ENTRY = re.compile(r"^### ", re.MULTILINE)
_DATE = re.compile(r"^### (\d{4}-\d{2}-\d{2})", re.MULTILINE)


def _entries(block: str) -> dict[str, str]:
    """Map heading-line -> entry text for every `### ` block in *block*."""
    starts = [m.start() for m in _ENTRY.finditer(block)]
    out: dict[str, str] = {}
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(block)
        text = block[start:end]
        out[text.splitlines()[0].strip()] = text
    return out


def _entry_date(entry: str) -> str:
    m = _DATE.match(entry)
    return m.group(1) if m else ""


def resolve_fork_log(text: str) -> str:
    """Resolve FORK.md conflict hunks by unioning both sides' dated `### ` entries, newest first."""
    hunk = re.compile(r"<<<<<<< [^\n]*\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n", re.DOTALL)
    while True:
        m = hunk.search(text)
        if not m:
            return text
        ours, theirs = m.group(1), m.group(2)
        merged = dict(_entries(theirs))
        merged.update(_entries(ours))
        starts = [x.start() for x in _ENTRY.finditer(ours)]
        prefix = ours[: starts[0]] if starts else ours
        ordered = sorted(merged.items(), key=lambda kv: _entry_date(kv[1]), reverse=True)
        body = "".join(v if v.endswith("\n") else v + "\n" for _, v in ordered)
        text = text[: m.start()] + prefix + body + text[m.end() :]


def resolve_conflict(repo: Path, path: str) -> bool:
    name = RESOLVERS.get(path)
    if name == "fork_log":
        file = repo / path
        raw = file.read_text(encoding="utf-8-sig")
        resolved = resolve_fork_log(raw)
        file.write_text(resolved, encoding="utf-8")
        return "<<<<<<<" not in resolved
    return False


class Sync:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.repo = Path(args.repo).expanduser()
        self.live_repo = Path(args.live_repo).expanduser()
        self.state_dir = Path(args.state_dir).expanduser()
        self.state_path = self.state_dir / "state.json"
        self.log_path = self.state_dir / "sync.log"
        self.state: dict = {}
        self._notices = 0

    # -- state / log -----------------------------------------------------
    def load_state(self) -> None:
        try:
            self.state = json.loads(self.state_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("tags", {})
        self.state.setdefault("notified", {})

    def save_state(self) -> None:
        self.state["last_run"] = now()
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(self.state_path)

    def log(self, message: str) -> None:
        try:
            with self.log_path.open("a") as fh:
                fh.write(f"{now()} {message}\n")
        except OSError:
            pass

    def notify(self, key: str, value: str, message: str, *, repeat_hours: float = 0) -> bool:
        """Print ``message`` on a new value, or again after ``repeat_hours`` while unchanged."""
        prev = self.state["notified"].get(key)
        if isinstance(prev, str):  # legacy shape: just the value, never re-alerted before
            prev = {"value": prev, "ts": 0}
        if isinstance(prev, dict) and prev.get("value") == value:
            age = time.time() - float(prev.get("ts") or 0)
            if repeat_hours <= 0 or age < repeat_hours * 3600:
                return False
        self.state["notified"][key] = {"value": value, "ts": int(time.time())}
        print(message, flush=True)
        self._notices += 1
        self.log(f"notify {key}={value}: {message}")
        return True

    def clear_errors(self) -> None:
        for key in list(self.state["notified"]):
            if key.startswith("error:") or key == "watchdog":
                self.state["notified"].pop(key, None)

    def mark_success(self) -> None:
        self.state["last_success"] = now()
        self.clear_errors()

    # -- repo setup ------------------------------------------------------
    def ensure_repo(self) -> bool:
        if not (self.repo / ".git").exists():
            self.repo.parent.mkdir(parents=True, exist_ok=True)
            if (self.live_repo / ".git").exists():
                cmd = ["git", "clone", "--local", "--no-tags", str(self.live_repo), str(self.repo)]
            else:
                cmd = ["git", "clone", "--no-tags", self.args.origin_url, str(self.repo)]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                                  env=dict(os.environ, LC_ALL="C"), timeout=600)
            if proc.returncode != 0:
                self.log(f"bootstrap clone failed: {proc.stderr.strip()}")
                return False
            git(self.repo, "remote", "set-url", "origin", self.args.origin_url)
            self.log(f"bootstrapped staging clone at {self.repo} from {self.live_repo}")
        remotes = git(self.repo, "remote").stdout.split()
        if "origin" not in remotes:
            git(self.repo, "remote", "add", "origin", self.args.origin_url)
        if "upstream" not in remotes:
            git(self.repo, "remote", "add", "upstream", upstream_url(self.args.upstream))
        return True

    def fetch_origin(self) -> bool:
        proc = git(self.repo, "fetch", "--no-tags", "origin", self.args.branch, timeout=180)
        if proc.returncode != 0:
            self.log(f"fetch origin {self.args.branch} failed: {proc.stderr.strip()}")
            return False
        return True

    def check_driver_freshness(self) -> None:
        """Log our own hash and alert (daily) when the deployed driver drifted from origin/main."""
        try:
            own = hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()
        except OSError:
            return
        self.state["driver_sha256"] = own
        path = "scripts/fork/upstream_sync/sync_upstream_release.py"
        proc = git(self.repo, "show", f"origin/{self.args.branch}:{path}", timeout=30)
        if proc.returncode != 0:
            return
        theirs = hashlib.sha256(proc.stdout.encode("utf-8")).hexdigest()
        if theirs != own:
            self.notify(
                "driver-drift", f"{own[:12]}:{theirs[:12]}",
                f"upstream-sync: deployed driver {own[:12]} differs from origin/{self.args.branch} {theirs[:12]} — redeploy with scripts/fork/upstream_sync/deploy.sh",
                repeat_hours=REALERT_HOURS,
            )

    def resolve_tag(self) -> tuple[str, str]:
        """Return (status, tag): status is 'ok', 'wait' (healthy skip) or 'error'."""
        if self.args.tag:
            return "ok", self.args.tag
        try:
            proc = subprocess.run(
                ["gh", "api", f"repos/{self.args.upstream}/releases/latest"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self.log(f"gh api failed: {exc}")
            return "error", ""
        if proc.returncode != 0:
            self.log(f"could not resolve latest release: {proc.stderr.strip()}")
            return "error", ""
        try:
            rel = json.loads(proc.stdout)
        except ValueError as exc:
            self.log(f"releases/latest is not json: {exc}")
            return "error", ""
        tag = (rel.get("tag_name") or "").strip()
        if not tag:
            self.log("releases/latest has no tag_name")
            return "error", ""
        if rel.get("draft") or rel.get("prerelease"):
            self.log(f"{tag}: draft/prerelease — waiting")
            return "wait", tag
        published = _ts(str(rel.get("published_at") or "").replace("+00:00", "Z"))
        if self.args.min_age_hours > 0 and published:
            age_h = (time.time() - published) / 3600
            if age_h < self.args.min_age_hours:
                self.log(f"{tag}: only {age_h:.1f}h old (< {self.args.min_age_hours:g}h soak) — waiting")
                return "wait", tag
        merged_versions = [
            v for r in self.state.get("tags", {}).values()
            if r.get("status") in ("merged", "landed") and (v := _semver(str(r.get("tag", ""))))
        ]
        cand = _semver(tag)
        if cand and merged_versions and cand <= max(merged_versions):
            self.log(f"{tag}: not newer than the last merged release — waiting")
            return "wait", tag
        return "ok", tag

    def ensure_tag(self, tag: str) -> bool:
        if git(self.repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}").returncode == 0:
            return True
        proc = git(
            self.repo, "fetch", "--no-tags", self.args.upstream_url or upstream_url(self.args.upstream),
            f"refs/tags/{tag}:refs/tags/{tag}", timeout=600,
        )
        if proc.returncode != 0:
            self.log(f"fetch tag {tag} failed: {proc.stderr.strip()}")
            return False
        return git(self.repo, "rev-parse", "-q", "--verify", f"refs/tags/{tag}^{{commit}}").returncode == 0

    def clean_staging(self) -> bool:
        for step in (("merge", "--abort"), ("rebase", "--abort"), ("cherry-pick", "--abort"), ("revert", "--abort")):
            git(self.repo, *step)
        steps = [
            ("checkout", "-q", "-f", self.args.branch),
            ("reset", "--hard", "-q", f"origin/{self.args.branch}"),
            ("clean", "-fdq"),
        ]
        for step in steps:
            proc = git(self.repo, *step)
            if proc.returncode != 0:
                self.log(f"staging prep {' '.join(step)} failed: {proc.stderr.strip()}")
                return False
        return True

    # -- classification --------------------------------------------------
    def classify(self, base: str, tag: str) -> tuple[int, list[str]] | None:
        proc = git(self.repo, "merge-tree", "--write-tree", "--name-only", "--no-messages", base, tag, timeout=300)
        if proc.returncode == 0:
            return 0, []
        if proc.returncode != 1:
            self.log(f"merge-tree failed ({proc.returncode}): {proc.stderr.strip()}")
            return None
        lines = [line.strip() for line in proc.stdout.splitlines() if line.strip()]
        conflicts = lines[1:] if len(lines) > 1 else []
        tier = 1 if conflicts and all(path in RESOLVERS for path in conflicts) else 2
        return tier, conflicts

    def sensitive_diff(self, base: str, tag: str) -> list[str]:
        proc = git(self.repo, "diff", "--name-only", base, tag, timeout=120)
        if proc.returncode != 0:
            return []
        hits = []
        for path in proc.stdout.split():
            if any(path == p or path.startswith(p) for p in SENSITIVE_PREFIXES):
                hits.append(path)
        return hits

    # -- alerts / handoff ------------------------------------------------
    def handoff(self, tag: str, sha: str, base: str, conflicts: list[str], sensitive: list[str]) -> Path:
        handoff_dir = self.state_dir / "handoff"
        handoff_dir.mkdir(parents=True, exist_ok=True)
        path = handoff_dir / f"{tag}.md"
        listed = "\n".join(f"- `{c}`" for c in conflicts) or "- (none listed)"
        sens = "\n".join(f"- `{s}`" for s in sensitive) or "- (none)"
        path.write_text(
            f"# Upstream release {tag} needs a hand merge\n\n"
            f"- Tag: `{tag}` (`{sha}`), detected {now()}\n"
            f"- Fork main tip at detection: `{base}`\n"
            f"- Tier: 2 (conflicts outside the deterministic resolver set, or sensitive paths)\n"
            f"- Staging clone: `{self.repo}`\n\n"
            f"## Conflict files\n\n{listed}\n\n"
            f"## Sensitive paths touched by the incoming diff\n\n{sens}\n\n"
            f"## Start\n\n"
            f"```sh\ncd {self.repo}\n"
            f"git checkout {self.args.branch} && git reset --hard origin/{self.args.branch}\n"
            f"git merge --no-ff --no-commit {tag}\n"
            f"```\n\n"
            f"Resolve against the `FORK.md` log entries for each file, run the fork gate\n"
            f"(`bash scripts/fork/upstream_sync/gate.sh`), then commit signed and push.\n",
            encoding="utf-8",
        )
        return path

    # -- landing ---------------------------------------------------------
    def _target_ref(self) -> str:
        return self.args.target_ref or f"refs/heads/{self.args.branch}"

    def _is_rehearsal(self) -> bool:
        return self._target_ref() != f"refs/heads/{self.args.branch}"

    def _ident_args(self, key: Path) -> list[str]:
        return [
            "-c", "commit.gpgsign=true", "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}",
            "-c", f"user.name={COMMIT_NAME}", "-c", f"user.email={COMMIT_EMAIL}",
        ]

    def _merge_and_commit(self, tag: str, key: Path) -> str | None:
        """Merge ``tag`` into the staging checkout and commit signed; None on success, error kind otherwise."""
        ident = self._ident_args(key)
        proc = git(self.repo, *ident, "merge", "--no-ff", "--no-commit", f"refs/tags/{tag}", timeout=600)
        if proc.returncode != 0:
            unmerged = git(self.repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
            if not unmerged or not all(path in RESOLVERS for path in unmerged):
                git(self.repo, "merge", "--abort")
                self.log(f"merge {tag} failed: {proc.stdout.strip()} {proc.stderr.strip()} unmerged={unmerged}")
                return "merge-failed"
            for path in unmerged:
                if not resolve_conflict(self.repo, path):
                    git(self.repo, "merge", "--abort")
                    self.log(f"resolver failed for {path} in {tag}")
                    return "resolve-failed"
                git(self.repo, "add", "--", path)
        proc = git(self.repo, *ident, "commit", "--no-edit", "-m", f"merge upstream release {tag}", timeout=600)
        if proc.returncode != 0:
            git(self.repo, "merge", "--abort")
            self.log(f"merge commit failed for {tag}: {proc.stdout.strip()} {proc.stderr.strip()}")
            return "commit-failed"
        return None

    def land(self, tag: str, base: str) -> str:
        """Merge commit, gate, push (retrying a lost race up to PUSH_ATTEMPTS times).

        Returns 'landed' or an error kind.
        """
        key = Path(self.args.signing_key).expanduser()
        if not key.exists():
            self.log(f"signing key missing: {key}")
            return "signing-key"
        gate_cmd = self.args.gate_cmd or os.environ.get("UPSTREAM_SYNC_GATE_CMD", "") or DEFAULT_GATE_CMD
        target_ref = self._target_ref()
        cur_base = base
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            err = self._merge_and_commit(tag, key)
            if err:
                return err
            env = dict(
                os.environ,
                UPSTREAM_SYNC_GATE_BASE=cur_base,
                UPSTREAM_SYNC_GATE_BRANCH=self.args.branch,
                UPSTREAM_SYNC_GATE_TAG=tag,
            )
            # --gate-cmd is an operator-configured command line; split it, never hand it to a shell.
            proc = subprocess.run(shlex.split(gate_cmd), cwd=self.repo, env=env, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", check=False, timeout=3600)
            if proc.returncode != 0:
                git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
                self.log(f"gate failed for {tag}: {proc.stdout[-2000:]} {proc.stderr[-2000:]}")
                return "gate-failed"
            proc = git(self.repo, "push", "origin", f"HEAD:{target_ref}", timeout=900)
            if proc.returncode == 0:
                head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
                remote = git(self.repo, "ls-remote", "origin", target_ref, timeout=120).stdout.split()
                if remote and remote[0] == head:
                    self.log(f"landed {tag} at {head[:12]} -> {target_ref} (attempt {attempt})")
                    return "landed"
                self.log(f"push verify failed: HEAD={head} remote={remote[:1]} ref={target_ref}")
                return "push-verify"
            detail = proc.stderr.strip()
            raced = any(s in detail.lower() for s in ("non-fast-forward", "fetch first", "rejected", "failed to push"))
            if raced and attempt < PUSH_ATTEMPTS:
                self.log(f"push rejected on attempt {attempt}; refetching and re-gating")
                if not self.fetch_origin():
                    return "fetch-origin"
                cur_base = git(self.repo, "rev-parse", f"origin/{self.args.branch}").stdout.strip()
                if not cur_base:
                    return "resolve-commit"
                if not self.clean_staging():
                    return "staging-prep"
                continue
            git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
            self.log(f"push failed for {tag}: {detail}")
            return "push-failed"
        return "push-failed"

    # -- main flow -------------------------------------------------------
    def run(self) -> int:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        import fcntl  # POSIX-only: imported lazily so the module imports on Windows

        lock_fh = (self.state_dir / "lock").open("w", encoding="utf-8")
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.log("another run holds the lock; skipping")
            return 0
        self.load_state()
        try:
            return self._run()
        finally:
            self.save_state()
            lock_fh.close()

    def _error(self, kind: str, tag: str = "") -> int:
        self.state["last_error"] = {"kind": kind, "tag": tag, "at": now()}
        self.notify(
            f"error:{kind}", tag or "latest",
            f"upstream-sync: {kind} for {tag or 'latest release'} — see {self.log_path}",
            repeat_hours=REALERT_HOURS,
        )
        return 0

    def _run(self) -> int:
        last_ok = self.state.get("last_success")
        if last_ok and time.time() - _ts(str(last_ok)) > WATCHDOG_HOURS * 3600:
            self.notify(
                "watchdog", "stale",
                f"upstream-sync: no successful run since {last_ok} — see {self.log_path}",
                repeat_hours=REALERT_HOURS,
            )
        if not self.ensure_repo():
            return self._error("bootstrap")
        if not self.fetch_origin():
            return self._error("fetch-origin")
        self.check_driver_freshness()
        status, tag = self.resolve_tag()
        if status == "wait":
            self.mark_success()
            return 0
        if status == "error" or not tag:
            return self._error("resolve-tag")
        if not self.ensure_tag(tag):
            return self._error("fetch-tag", tag)
        sha = git(self.repo, "rev-parse", f"refs/tags/{tag}^{{commit}}").stdout.strip()
        base = git(self.repo, "rev-parse", f"origin/{self.args.branch}").stdout.strip()
        if not sha or not base:
            return self._error("resolve-commit", tag)

        record = self.state["tags"].setdefault(tag, {})
        prior_sha = record.get("sha")
        if prior_sha and prior_sha != sha:
            self.log(f"{tag}: tag moved {prior_sha[:12]} -> {sha[:12]}; refusing to continue")
            return self._error("tag-moved", tag)
        record.update({"sha": sha, "tag": tag})
        if git(self.repo, "merge-base", "--is-ancestor", sha, base).returncode == 0:
            record.update({"status": "merged", "updated": now()})
            self.log(f"{tag} already merged in origin/{self.args.branch}")
            self.mark_success()
            return 0

        if not self.clean_staging():
            return self._error("staging-prep", tag)
        result = self.classify(base, sha)
        if result is None:
            return self._error("merge-tree", tag)
        tier, conflicts = result
        sensitive = self.sensitive_diff(base, sha) if (not self._is_rehearsal() and not self.args.allow_sensitive) else []
        if sensitive and tier < 2:
            tier = 2
        status = "clean" if tier == 0 else "handoff"
        first_sighting = record.get("status") != status or record.get("sha") != sha
        record.update({
            "status": status, "tier": tier, "conflicts": conflicts, "sensitive": sensitive,
            "base": base, "updated": now(), "mode": self.args.mode,
        })

        if tier == 2:
            handoff_path = self.handoff(tag, sha, base, conflicts, sensitive)
            record["handoff"] = str(handoff_path)
            if sensitive and not conflicts:
                why = f"touches sensitive path(s): {', '.join(sensitive[:4])}{' …' if len(sensitive) > 4 else ''}"
            else:
                why = (
                    f"needs a hand merge — {len(conflicts)} conflict(s): {', '.join(conflicts[:6])}"
                    f"{' …' if len(conflicts) > 6 else ''}"
                )
            self.notify(
                f"tag:{tag}", "handoff",
                f"upstream-sync: {tag} {why} (handoff: {handoff_path})",
                repeat_hours=REALERT_HOURS,
            )
            if first_sighting:
                self.log(f"{tag}: tier 2 handoff, conflicts={conflicts} sensitive={sensitive}")
            self.mark_success()
            return 0

        if self.args.mode == "land":
            outcome = self.land(tag, base)
            if outcome == "landed":
                record.update({"status": "landed", "updated": now()})
                self.state["notified"].pop(f"tag:{tag}", None)
                self.notify(f"tag:{tag}", "landed",
                            f"upstream-sync: merged {tag} ({sha[:11]}) into {self._target_ref()} and pushed")
                self.mark_success()
                return 0
            record["last_error"] = outcome
            return self._error(outcome, tag)

        self.notify(
            f"tag:{tag}", "clean",
            f"upstream-sync: {tag} is a clean merge into {self.args.branch} — ready to land (report-only; run --mode land with a gate)",
            repeat_hours=REALERT_HOURS,
        )
        if first_sighting:
            self.log(f"{tag}: tier {tier} clean merge into {base}")
        self.mark_success()
        return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mode", choices=["report", "land"], default=os.environ.get("UPSTREAM_SYNC_MODE", "report"))
    parser.add_argument("--repo", default=os.environ.get("UPSTREAM_SYNC_REPO", str(DEFAULT_REPO)))
    parser.add_argument("--live-repo", default=os.environ.get("UPSTREAM_SYNC_LIVE_REPO", str(DEFAULT_LIVE_REPO)))
    parser.add_argument("--state-dir", default=os.environ.get("UPSTREAM_SYNC_STATE_DIR", str(DEFAULT_STATE_DIR)))
    parser.add_argument("--upstream", default=os.environ.get("UPSTREAM_SYNC_UPSTREAM", DEFAULT_UPSTREAM))
    parser.add_argument("--upstream-url", default=os.environ.get("UPSTREAM_SYNC_UPSTREAM_URL", ""))
    parser.add_argument("--origin-url", default=os.environ.get("UPSTREAM_SYNC_ORIGIN_URL", DEFAULT_ORIGIN_URL))
    parser.add_argument("--branch", default="main")
    parser.add_argument("--target-ref", default="", help="Ref to push in land mode (default refs/heads/<branch>; any other ref is a rehearsal).")
    parser.add_argument("--allow-sensitive", action="store_true", help="Ignore SENSITIVE_PREFIXES (rehearsals only).")
    parser.add_argument("--min-age-hours", type=float,
                        default=float(os.environ.get("UPSTREAM_SYNC_MIN_AGE_HOURS", DEFAULT_MIN_AGE_HOURS)),
                        help="Only act on a release published at least this many hours ago (0 disables the soak).")
    parser.add_argument("--tag", default="", help="Override the releases/latest lookup (tests, re-runs).")
    parser.add_argument("--signing-key", default=os.environ.get("UPSTREAM_SYNC_SIGNING_KEY", str(DEFAULT_SIGNING_KEY)))
    parser.add_argument("--gate-cmd", default="", help="Shell command run in the staging tree; exit 0 = green.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    sync = Sync(args)
    try:
        return sync.run()
    except Exception as exc:  # a cron script must report, not traceback silently
        sync.log(f"unexpected error: {exc!r}")
        print(f"upstream-sync: unexpected error: {exc!r} (log: {sync.log_path})", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
