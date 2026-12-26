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
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import lockfile_check
import provision

DEFAULT_REPO = Path.home() / "repos" / "hermes-agent-upstream-sync"
DEFAULT_LIVE_REPO = Path.home() / "repos" / "hermes-agent"
DEFAULT_STATE_DIR = Path.home() / ".hermes" / "cache" / "upstream_sync"
DEFAULT_SIGNING_KEY = Path.home() / ".ssh" / "hermes_upstream_sync_signing"
DEFAULT_LANDING_HELPER = Path("/usr/local/sbin/upstream-sync-land")
DEFAULT_UPSTREAM = "NousResearch/hermes-agent"
DEFAULT_ORIGIN_URL = "https://github.com/adurham/hermes-agent.git"
COMMIT_NAME = "Hermes Upstream Sync"
COMMIT_EMAIL = "amdnative@gmail.com"
REALERT_HOURS = 24.0
WATCHDOG_HOURS = 26.0
PUSH_ATTEMPTS = 3
LAND_GAP_HOURS = 24.0
MAX_WAIT_HOURS = 240.0  # 10 days: stop waiting for a newer hotfix after this
SOAK_HOURS_BY_BUMP = {"patch": 72.0, "minor": 7 * 24.0, "major": 14 * 24.0}
# Once the regression gate has graduated the soak no longer has to stand in for tests.
SOAK_HOURS_GATED = {"patch": 24.0, "minor": 48.0, "major": 7 * 24.0}
MAX_WAIT_HOURS_GATED = 48.0
RESOLUTION_WAIT_HOURS = 12.0  # a land waits this long for the resolver on the current base before a human is told
LINE_OWN_MIN_HOURS = 24.0  # the newest tag itself must have been sighted this long, whatever its line's age
REGRESS_GRADUATE_TAGS = 2  # this many newest reported releases must be clean before the gate enforces
REGRESS_MIN_PASS_RATIO = float(os.environ.get("UPSTREAM_SYNC_REGRESS_MIN_PASS_RATIO", "0.9"))
REGRESS_MAX_ATTEMPTS = 3  # error/incomplete reports retried this many times, then an owner ack is needed
GATE_TIMEOUT_SECONDS = 3600
MAX_GATE_ATTEMPTS_PER_TRIPLE = 2
PROMOTE_HOURS = float(os.environ.get("UPSTREAM_SYNC_PROMOTE_HOURS", "4"))
REGRESS_RETRY_HOURS = 12.0  # a regression check that died without a report is retried after this
PROVISION_ALERT_HOURS = 24.0  # a provisioning failure is retried silently until it persists this long
REGRESS_KEEP_DAYS = 14.0

# path -> resolver name. A conflict in a listed path is Tier 1: the land path
# resolves it deterministically. Any other conflict makes the run Tier 2 (handoff).
# Paths with a deterministic conflict resolver. ``union_lines`` keeps every distinct line of both sides
# (ours first): the state.db allowlist is a list of exceptions each side adds to, never edits.
RESOLVERS: dict[str, str] = {
    "FORK.md": "fork_log",
    "scripts/ci/state_db_access_allowlist.tsv": "union_lines",
}

# Incoming upstream changes touching these paths always go to a human, even when
# the merge itself is clean: they are the fork's own gate and tooling, which upstream never
# authors, so a change is an anomaly -> hold and alert. Upstream-authored guard scripts
# (scripts/check*, scripts/pre_push.py, lefthook.yml) are NOT here: a release that edits them is
# normal, and gate.sh's candidate_guards.sh stage checks the merged copies instead.
SENSITIVE_PREFIXES = (
    "scripts/fork/",
    "hermes_cli/update_contract_gate.py",
)

# CI config: never take upstream's changes automatically. The merge restores the
# pre-merge .github tree, asserts no diff, and reports the deferred delta.
PRESERVE_PREFIXES = (".github/",)

# Default gate: the pinned gate script deployed beside this driver.
DEFAULT_GATE_CMD = f"bash {Path(__file__).resolve().parent / 'gate.sh'}"


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(repo: Path, *args: str, check: bool = False, timeout: int = 120) -> subprocess.CompletedProcess:
    """Run git with hooks disabled: the gate command owns every check explicitly."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", str(Path.home())),
        "LANG": "C",
        "LC_ALL": "C",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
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


def _lines_apart(base: tuple[int, int, int], cand: tuple[int, int, int]) -> int:
    """How many release lines (minor/major) separate *base* from *cand*."""
    if cand[0] == base[0]:
        return max(0, cand[1] - base[1])
    if cand[0] == base[0] + 1 and cand[1] == 0:
        return 1
    return 99


def _bump_kind(base: tuple[int, int, int] | None, cand: tuple[int, int, int]) -> str:
    if base is None or cand[0] != base[0]:
        return "major"
    if cand[1] != base[1]:
        return "minor"
    return "patch"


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


def resolve_union_lines(text: str) -> str:
    """Resolve conflict hunks of a line-list file by keeping each distinct line, ours before theirs."""
    hunk = re.compile(r"<<<<<<< [^\n]*\n(.*?)=======\n(.*?)>>>>>>> [^\n]*\n", re.DOTALL)
    while True:
        m = hunk.search(text)
        if not m:
            return text
        seen: set[str] = set()
        kept: list[str] = []
        for line in (m.group(1) + m.group(2)).splitlines(keepends=True):
            key = line.rstrip("\r\n")
            if key in seen:
                continue
            seen.add(key)
            kept.append(line if line.endswith("\n") else line + "\n")
        text = text[: m.start()] + "".join(kept) + text[m.end() :]


def resolve_conflict(repo: Path, path: str) -> bool:
    name = RESOLVERS.get(path)
    if name == "union_lines":
        file = repo / path
        resolved = resolve_union_lines(file.read_text(encoding="utf-8-sig"))
        file.write_text(resolved, encoding="utf-8")
        return "<<<<<<<" not in resolved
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
            if self.args.mode == "land" and not self._is_rehearsal():
                self.disarm("deployed driver drifted from origin/main")

    def _releases(self) -> list[dict] | None:
        try:
            proc = subprocess.run(
                ["gh", "api", f"repos/{self.args.upstream}/releases?per_page=50"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self.log(f"gh api releases failed: {exc}")
            return None
        if proc.returncode != 0:
            self.log(f"could not list releases: {proc.stderr.strip()}")
            return None
        try:
            data = json.loads(proc.stdout)
        except ValueError as exc:
            self.log(f"releases list is not json: {exc}")
            return None
        if not isinstance(data, list):
            self.log("releases list is not a JSON array")
            return None
        return data

    def _merged_max(self) -> tuple[int, int, int] | None:
        versions = [
            v for r in self.state.get("tags", {}).values()
            if r.get("status") in ("merged", "landed") and (v := _semver(str(r.get("tag", ""))))
        ]
        return max(versions) if versions else None

    def resolve_tag(self) -> tuple[str, str]:
        """Return (status, tag): status is 'ok', 'wait' (healthy skip) or 'error'.

        Automatic eligibility: stable semver releases only (no draft/prerelease), newer
        than the last merged/landed release, crossing at most one minor line per land.
        Soak is counted later from the first sighting of the (tag, SHA) pair.
        """
        if self.args.tag:
            return "ok", self.args.tag
        rels = self._releases()
        if rels is None:
            return "error", ""
        stable: list[tuple[tuple[int, int, int], str]] = []
        releases_seen = self.state.setdefault("releases", {})
        for rel in rels:
            tag = str(rel.get("tag_name") or "").strip()
            ver = _semver(tag)
            if not tag or ver is None:
                continue
            if rel.get("draft") or rel.get("prerelease"):
                continue
            releases_seen.setdefault(tag, {}).setdefault("first_seen", now())
            stable.append((ver, tag))
        if not stable:
            self.log("no stable semver release found")
            return "wait", ""
        stable.sort()
        merged_max = self._merged_max()
        if merged_max is None:
            # First ever sync: take the newest stable release (soak still applies).
            return "ok", stable[-1][1]
        newer = [(v, t) for v, t in stable if v > merged_max]
        if not newer:
            self.log("no release newer than the last merged one — waiting")
            return "wait", ""

        def line_ok(ver: tuple[int, int, int]) -> bool:
            return _lines_apart(merged_max, ver) <= 1

        eligible = [(v, t) for v, t in newer if line_ok(v)]
        if not eligible:
            # Ignore non-release date tags (e.g. v2026.9.24); only alert on a plausible jump.
            near = [(v, t) for v, t in newer if _lines_apart(merged_max, v) <= 2]
            if near:
                self.notify(
                    "line-jump", near[-1][1],
                    f"upstream-sync: {near[-1][1]} is more than one release line past {merged_max} — waiting for an intermediate release",
                    repeat_hours=REALERT_HOURS,
                )
            else:
                self.log("no release within one line of the last merged one — waiting")
            return "wait", ""
        cand_v, cand_t = eligible[-1]

        # Hotfix rule: wait for a newer eligible release first seen within 72h, capped at
        # 10 days since the candidate was first seen.
        cand_seen = _ts(releases_seen.get(cand_t, {}).get("first_seen", now()))
        cand_age_h = (time.time() - cand_seen) / 3600 if cand_seen else 0.0
        for ver, tag in eligible:
            if ver <= cand_v:
                continue
            seen = _ts(releases_seen.get(tag, {}).get("first_seen", now()))
            newer_age_h = (time.time() - seen) / 3600 if seen else 0.0
            cap_h = MAX_WAIT_HOURS_GATED if self._gate_enforced() else MAX_WAIT_HOURS
            if newer_age_h < 72.0 and cand_age_h < cap_h:
                self.log(f"{cand_t}: newer {tag} sighted {newer_age_h:.1f}h ago (<72h) — waiting (cap {cap_h / 24:.0f}d)")
                return "wait", ""
        return "ok", cand_t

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

    # -- safety latches / verification ----------------------------------
    def _manifest_path(self) -> Path:
        if self.args.manifest:
            return Path(self.args.manifest).expanduser()
        return Path(__file__).resolve().parent / "MANIFEST.sha256"

    def _armed_path(self) -> Path:
        if self.args.armed_file:
            return Path(self.args.armed_file).expanduser()
        return Path(__file__).resolve().parent / "ARMED"

    def disarm(self, reason: str) -> None:
        armed = self._armed_path()
        try:
            if armed.exists():
                armed.unlink()
        except OSError:
            pass
        self.log(f"DISARMED: {reason}")
        self.notify(
            "disarmed", reason,
            f"upstream-sync: DISARMED ({reason}) — land mode falls back to report-only until re-armed",
            repeat_hours=REALERT_HOURS,
        )

    def armed_state(self) -> tuple[bool, str]:
        manifest = self._manifest_path()
        armed = self._armed_path()
        if not manifest.exists():
            return False, "MANIFEST.sha256 missing"
        if not armed.exists():
            return False, "ARMED missing"
        want = hashlib.sha256(manifest.read_bytes()).hexdigest()
        try:
            got = armed.read_text(encoding="utf-8-sig").strip()
        except OSError:
            return False, "ARMED unreadable"
        if got != want:
            self.disarm("ARMED does not match MANIFEST.sha256")
            return False, "ARMED stale for this manifest"
        return True, "armed"

    def verify_first_parent(self, base: str, head: str, key: Path) -> str | None:
        """The new first-parent commits must be signed by the bot key and descend from base."""
        if git(self.repo, "merge-base", "--is-ancestor", base, head).returncode != 0:
            return "base-ancestry"
        pub = Path(str(key) + ".pub")
        if not pub.exists():
            return "signing-pub-missing"
        tmpdir = Path(tempfile.mkdtemp(prefix="upsync-signers-"))
        try:
            allowed = tmpdir / "allowed_signers"
            pub_line = pub.read_text(encoding="utf-8-sig").strip()
            allowed.write_text(f"* {pub_line}\n", encoding="utf-8")
            revs = git(self.repo, "rev-list", "--first-parent", f"{base}..{head}").stdout.split()
            if not revs:
                return "no-commit"
            for rev in revs:
                proc = git(self.repo, "-c", f"gpg.ssh.allowedSignersFile={allowed}", "verify-commit", rev, timeout=60)
                if proc.returncode != 0:
                    self.log(f"verify-commit failed for {rev[:12]}: {proc.stderr.strip()}")
                    return "unsigned-commit"
            return None
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def github_verified(self, head: str) -> str | None:
        """When origin is GitHub, confirm GitHub reports the pushed commit verified."""
        m = re.search(r"github\.com[:/]([^/]+)/([^/.]+)", self.args.origin_url)
        if not m:
            return None  # local bare origin (tests/rehearsal)
        repo = f"{m.group(1)}/{m.group(2)}"
        try:
            proc = subprocess.run(
                ["gh", "api", f"repos/{repo}/commits/{head}", "--jq", ".commit.verification.verified"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self.log(f"github verification unavailable: {exc}")
            return "github-verify-unavailable"
        if proc.returncode != 0:
            self.log(f"github verification failed: {proc.stderr.strip()}")
            return "github-verify-unavailable"
        if proc.stdout.strip().lower() != "true":
            return "github-unverified"
        return None

    def preserve_paths(self, base: str, tag: str) -> list[str]:
        proc = git(self.repo, "diff", "--name-only", base, tag, "--", *PRESERVE_PREFIXES, timeout=120)
        return sorted(path for path in proc.stdout.splitlines() if path.strip())

    def restore_from_base(self, base: str, paths: list[str]) -> bool:
        for path in paths:
            if git(self.repo, "cat-file", "-e", f"{base}:{path}").returncode == 0:
                proc = git(self.repo, "checkout", base, "--", path)
            else:
                proc = git(self.repo, "rm", "-f", "-q", "--ignore-unmatch", "--", path)
            if proc.returncode != 0:
                self.log(f"restore {path} from {base[:12]} failed: {proc.stderr.strip()}")
                return False
            git(self.repo, "add", "--", path)
        return True

    def gate_env(self, base: str, tag: str, merged_python: str = "") -> tuple[dict[str, str], Path]:
        tmp = Path(tempfile.mkdtemp(prefix="upstream-sync-gate-", dir="/var/tmp"))
        home = tmp / "home"
        hermes = tmp / "hermes"
        tdir = tmp / "tmp"
        xdg = tmp / "xdg"
        for d in (home, hermes, tdir, xdg / "config", xdg / "cache", xdg / "data", xdg / "state"):
            d.mkdir(parents=True, exist_ok=True)
        real_home = Path(os.environ.get("HOME", str(Path.home())))
        tool_bins: list[str] = []
        tools = real_home / ".hermes" / "tools"
        if tools.is_dir():
            for entry in sorted(tools.iterdir()):
                if entry.is_dir() and (entry / "bin").is_dir():
                    tool_bins.append(str(entry / "bin"))
        js_bins = provision.js_tool_dirs(self.repo, real_home)
        existing_path = os.environ.get("PATH", "/usr/bin:/bin")
        path_value = ":".join([*js_bins, existing_path, *tool_bins])
        env = {
            "PATH": path_value,
            "HOME": str(home),
            "HERMES_HOME": str(hermes),
            "TMPDIR": str(tdir),
            "TMP": str(tdir),
            "TEMP": str(tdir),
            "XDG_CONFIG_HOME": str(xdg / "config"),
            "XDG_CACHE_HOME": str(xdg / "cache"),
            "XDG_DATA_HOME": str(xdg / "data"),
            "XDG_STATE_HOME": str(xdg / "state"),
            "LANG": "C",
            "LC_ALL": "C",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
            "UPSTREAM_SYNC_FOREMAN_PLUGIN": str(real_home / ".hermes" / "plugins" / "foreman"),
            "UPSTREAM_SYNC_GATE_BASE": base,
            "UPSTREAM_SYNC_GATE_BRANCH": self.args.branch,
            "UPSTREAM_SYNC_GATE_TAG": tag,
        }
        if merged_python and Path(merged_python).is_file():
            # A dependency-changing merge runs its gate on the environment provisioned for the
            # merged tree. Leaving __HERMES_ACTIVATED unset makes scripts/run_tests.sh take its
            # HERMES_PYTHON path instead of trying to sync a checkout env inside the sandbox.
            env["UPSTREAM_SYNC_TEST_PYTHON"] = merged_python
            env["HERMES_PYTHON"] = merged_python
            env["__HERMES_TEST_PYTHON"] = merged_python
        else:
            key = hashlib.sha256(str(self.repo.resolve()).encode("utf-8")).hexdigest()[:16]
            install = real_home / ".hermes" / "installs" / key
            facts = install / "facts.json"
            if facts.is_file():
                env["__HERMES_ACTIVATED"] = str(facts)
                pys = sorted((install / "test-environment").glob("*/venv/bin/python"),
                             key=lambda q: q.stat().st_mtime, reverse=True)
                if pys:
                    env["__HERMES_TEST_PYTHON"] = str(pys[0])
            if "__HERMES_TEST_PYTHON" not in env and (built := self._build_gate_python(tag)):
                env.pop("__HERMES_ACTIVATED", None)
                env.update(dict.fromkeys(("UPSTREAM_SYNC_TEST_PYTHON", "HERMES_PYTHON", "__HERMES_TEST_PYTHON"), built))
        return env, tmp

    def _build_gate_python(self, tag: str) -> str:
        """pm's pooled layout keeps no interpreter under the checkout: build (or reuse) one for the gate."""
        prov = provision.provision_testenv(self.repo, tag=tag, state_dir=self.state_dir)
        if not prov.get("ok"):
            self.log(f"{tag}: no test environment for the gate: {prov.get('error')}")
            return ""
        return str(prov.get("test_python") or "")

    def _sandbox_argv(self, argv: list[str], env: dict[str, str], tmp: Path) -> list[str] | None:
        bwrap = shutil.which("bwrap")
        if not bwrap:
            return None
        real_home = Path(os.environ.get("HOME", str(Path.home())))
        pinned = Path(__file__).resolve().parent
        repo = str(self.repo.resolve())
        key = hashlib.sha256(repo.encode("utf-8")).hexdigest()[:16]
        install = real_home / ".hermes" / "installs" / key
        args = [bwrap, "--die-with-parent", "--unshare-net", "--unshare-pid", "--ro-bind", "/", "/",
                "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", str(real_home)]  # no-tmp: ok — bwrap mount path literal
        # Create parent dirs inside the empty home tmpfs, then bind only what the gate needs.
        parent = Path(repo).parent
        rel_parts = parent.relative_to(real_home).parts if parent.is_relative_to(real_home) else ()
        cur = real_home
        for part in rel_parts:
            cur = cur / part
            args += ["--dir", str(cur)]
        args += ["--bind", repo, repo,
                 "--dir", str(real_home / ".hermes"),
                 "--dir", str(real_home / ".hermes" / "scripts"),
                 "--dir", str(real_home / ".hermes" / "installs"),
                 "--ro-bind", str(pinned), str(pinned)]
        tools = real_home / ".hermes" / "tools"
        if tools.is_dir():
            args += ["--ro-bind", str(tools), str(tools)]
        if install.is_dir():
            args += ["--ro-bind", str(install), str(install)]
        extra: list[str] = []
        for name in ("UPSTREAM_SYNC_TEST_PYTHON", "__HERMES_TEST_PYTHON", "HERMES_PYTHON"):
            py = env.get(name, "")
            if not py:
                continue
            try:
                # abspath, not resolve(): a venv's python links into ~/.hermes/tools, and following it
                # loses the install directory the environment lives in.
                rel = Path(os.path.abspath(py)).relative_to(real_home / ".hermes" / "installs")
            except (OSError, ValueError):
                continue
            directory = real_home / ".hermes" / "installs" / rel.parts[0] if rel.parts else None
            if directory is not None and directory.is_dir() and str(directory) not in extra and directory != install:
                extra.append(str(directory))
        for directory in extra:
            args += ["--ro-bind", directory, directory]
        args += ["--bind", str(tmp), str(tmp)]
        args += ["--clearenv"]
        for k, v in env.items():
            args += ["--setenv", k, v]
        return args + ["--", *argv]

    def _announce_gate_notices(self, tag: str, head: str, out: str) -> None:
        """Log and notify the gate's ``gate-notice:`` lines (a pass that needed a fallback, e.g. upstream's tests)."""
        for line in (ln for ln in out.splitlines() if ln.startswith("gate-notice:")):
            self.log(line)
            self.notify(f"gate-notice:{tag}", head[:12], f"upstream-sync: {tag}: {line[len('gate-notice:'):].strip()}",
                        repeat_hours=REALERT_HOURS)

    def run_gate(self, gate_cmd: str, env: dict[str, str], timeout: int) -> tuple[int, str, str, bool]:
        """Run the gate in its own process group (optionally under bwrap) so a timeout kills everything."""
        argv = shlex.split(gate_cmd)
        use_sandbox = self.args.sandbox == "on" or (self.args.sandbox == "auto" and gate_cmd == DEFAULT_GATE_CMD)
        tmp = Path(env.get("TMPDIR", "/var/tmp")).parent.parent if env.get("TMPDIR", "").startswith("/var/tmp/") else None
        if use_sandbox:
            if tmp is None or not tmp.is_dir():
                return 127, "", "gate sandbox: gate work dir missing", False
            sandboxed = self._sandbox_argv(argv, env, tmp)
            if sandboxed is None:
                return 127, "", "gate sandbox: bwrap not available", False
            argv = sandboxed
            self.log("gate: running under bwrap sandbox (no network, no ~/.ssh, no home secrets)")
        try:
            proc = subprocess.Popen(  # health: allow HX006 -- communicate(timeout) bounds the wait; the process group is killed on expiry
                argv, cwd=self.repo, env=env,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                start_new_session=True,
            )
        except OSError as exc:
            return 127, "", f"gate could not start: {exc}", False
        try:
            out, err = proc.communicate(timeout=timeout)
            return proc.returncode, out, err, False
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, 15)  # windows-footgun: ok
                time.sleep(2)
                os.killpg(proc.pid, 9)  # windows-footgun: ok
            except OSError:
                pass
            out, err = proc.communicate()  # health: allow HX006 -- the process group was just SIGKILLed; this reap is bounded
            return 124, out or "", err or "", True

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
        deterministic = all(path in RESOLVERS or path in lockfile_check.LOCKFILES or path.startswith(PRESERVE_PREFIXES) for path in conflicts)
        tier = 1 if conflicts and deterministic else 2
        return tier, conflicts

    def sensitive_diff(self, base: str, tag: str) -> list[str]:
        mb = git(self.repo, "merge-base", base, tag).stdout.strip()
        if not mb:
            return []
        proc = git(self.repo, "diff", "--name-only", mb, tag, timeout=120)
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

    def _use_landing_helper(self) -> bool:
        key = Path(self.args.signing_key).expanduser()
        helper = Path(self.args.landing_helper)
        return key == DEFAULT_SIGNING_KEY.expanduser() and not key.exists() and helper.exists()

    def _run_landing_helper(self, *args: str, timeout: int = 900) -> subprocess.CompletedProcess[str]:
        cmd = ["sudo", "-n", str(self.args.landing_helper), *args]
        try:
            return subprocess.run(  # health: allow HX006 -- every call passes an explicit timeout
                cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                check=False, timeout=timeout,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return subprocess.CompletedProcess(cmd, 127, "", f"landing helper failed to start: {exc}")

    def _helper_sign_commit(self, tag: str, source: str, base: str, tag_sha: str) -> tuple[bool, str]:
        proc = self._run_landing_helper(
            "sign-commit", "--repo", str(self.repo), "--source", source,
            "--base", base, "--tag", tag, "--tag-sha", tag_sha, timeout=180,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            self.log(f"landing helper sign-commit failed: {detail}")
            return False, detail or "helper-sign-failed"
        signed = ""
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith("signed "):
                signed = line.split()[1].strip()
                break
        if not re.fullmatch(r"[0-9a-f]{40}", signed):
            self.log(f"landing helper sign-commit returned no sha: {proc.stdout.strip()}")
            return False, "helper-sign-failed"
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        if head != signed:
            self.log(f"signed commit {signed[:12]} is not staging HEAD {head[:12]}")
            return False, "helper-sign-failed"
        return True, signed

    def _helper_sign_tag(self, name: str, sha: str) -> tuple[bool, str]:
        proc = self._run_landing_helper(
            "sign-tag", "--repo", str(self.repo), "--name", name, "--sha", sha, timeout=300,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()
            self.log(f"landing helper sign-tag failed for {name}: {detail}")
            return False, detail or "helper-tag-failed"
        line = next((ln for ln in reversed(proc.stdout.splitlines()) if ln.startswith("promoted ")), "")
        if not line:
            self.log(f"landing helper sign-tag returned no confirmation: {proc.stdout.strip()}")
            return False, "helper-tag-failed"
        return True, line

    def _push_commit(self, sha: str, target_ref: str) -> subprocess.CompletedProcess[str]:
        if getattr(self, "_landing_helper", False):
            return self._run_landing_helper(
                "push", "--repo", str(self.repo), "--sha", sha, "--ref", target_ref, timeout=900,
            )
        return git(self.repo, "push", "origin", f"{sha}:{target_ref}", timeout=900)

    def _ident_args(self, key: Path) -> list[str]:
        return [
            "-c", "commit.gpgsign=true", "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}",
            "-c", f"user.name={COMMIT_NAME}", "-c", f"user.email={COMMIT_EMAIL}",
        ]

    def _apply_resolution(self, path: str, meta: dict) -> bool:
        if meta["action"] == "delete":
            proc = git(self.repo, "rm", "-f", "-q", "--ignore-unmatch", "--", path)
        else:
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(meta["data"])
            proc = git(self.repo, "add", "--", path)
        if proc.returncode != 0:
            self.log(f"applying resolution for {path} failed: {proc.stderr.strip()}")
            return False
        return True

    def _resolve_merge_conflicts(self, unmerged: list[str], base: str, tag: str, resolution: dict) -> str:
        """Apply deterministic/resolution conflicts, then regenerate conflicted lockfiles."""
        lock_conflicts = [path for path in unmerged if path in lockfile_check.LOCKFILES]
        for path in unmerged:
            if path in lock_conflicts:
                continue  # regenerated after every other conflict is resolved
            if path in RESOLVERS:
                ok = resolve_conflict(self.repo, path)
            elif path in resolution:
                ok = self._apply_resolution(path, resolution[path])
            else:
                self._deferred_github = sorted(set(self._deferred_github) | {path})
                ok = self.restore_from_base(base, [path])
            if not ok:
                self.log(f"deterministic resolution failed for {path} in {tag}")
                return "resolve-failed"
            git(self.repo, "add", "--", path)
        for path in lock_conflicts:
            # A lockfile conflict is regenerated from the merged manifests, never hand-merged.
            ok, detail = provision.reconcile_lockfile(self.repo, path, tag, conflicted=True)
            self.log(f"lockfile {path} for {tag}: {detail}")
            if not ok:
                self.log(f"lockfile regeneration failed for {path} in {tag}: {detail}")
                return f"provision-error: {path}: {detail}"
            git(self.repo, "add", "--", path)
        return ""

    def _merge_and_commit(self, tag: str, key: Path | None, base: str, tag_sha: str, *, sign: bool = True) -> str | None:
        """Merge ``tag`` into staging, resolve deterministic conflicts/preserve .github, commit signed.

        ``sign=False`` builds the same merge commit unsigned (the regression check's scratch clone;
        it is never pushed). Returns None on success, an error kind otherwise. Sets
        ``self._deferred_github``.
        """
        if not sign or getattr(self, "_landing_helper", False):
            ident = ["-c", "commit.gpgsign=false", "-c", f"user.name={COMMIT_NAME}",
                     "-c", f"user.email={COMMIT_EMAIL}"]
        else:
            ident = self._ident_args(key)
        resolution = getattr(self, "_resolution", None) or {}
        self._deferred_github: list[str] = self.preserve_paths(base, tag)
        proc = git(self.repo, *ident, "merge", "--no-ff", "--no-commit", f"refs/tags/{tag}", timeout=600)
        if proc.returncode != 0:
            unmerged = git(self.repo, "diff", "--name-only", "--diff-filter=U").stdout.split()
            deterministic = all(
                path in RESOLVERS or path in lockfile_check.LOCKFILES or path.startswith(PRESERVE_PREFIXES)
                or path in resolution for path in unmerged
            )
            if not unmerged or not deterministic:
                git(self.repo, "merge", "--abort")
                self.log(f"merge {tag} failed: {proc.stdout.strip()} {proc.stderr.strip()} unmerged={unmerged}")
                return "merge-failed"
            rerr = self._resolve_merge_conflicts(unmerged, base, tag, resolution)
            if rerr:
                git(self.repo, "merge", "--abort")
                return rerr
        if self._deferred_github:
            if not self.restore_from_base(base, self._deferred_github):
                git(self.repo, "merge", "--abort")
                return "preserve-failed"
        # Lockfiles are still checked against the merged manifests and regenerated when the
        # textual merge or a hand edit left them out of date.
        changed_cached = frozenset(git(self.repo, "diff", "--cached", "--name-only", base).stdout.split())
        for name in lockfile_check.LOCKFILES:
            if not (self.repo / name).is_file():
                continue
            relevant = (provision.python_deps_changed(changed_cached) if name == "uv.lock"
                        else provision.node_deps_changed(changed_cached))
            if not relevant:
                continue
            ok, detail = provision.reconcile_lockfile(self.repo, name, tag, conflicted=False)
            if not ok:
                git(self.repo, "merge", "--abort")
                self.log(f"lockfile {name} is inconsistent for {tag}: {detail}")
                return f"provision-error: {name}: {detail}"
            git(self.repo, "add", "--", name)
        # Policy assertion: the merged tree carries the pre-merge .github tree exactly.
        chk = git(self.repo, "diff", "--cached", "--quiet", base, "--", *PRESERVE_PREFIXES)
        if chk.returncode != 0:
            git(self.repo, "merge", "--abort")
            self.log(f"preserve assertion failed: .github differs from {base[:12]} for {tag}")
            return "preserve-failed"
        proc = git(self.repo, *ident, "commit", "--no-edit", "-m", f"merge upstream release {tag}", timeout=600)
        if proc.returncode != 0:
            git(self.repo, "merge", "--abort")
            self.log(f"merge commit failed for {tag}: {proc.stdout.strip()} {proc.stderr.strip()}")
            return "commit-failed"
        if sign and getattr(self, "_landing_helper", False):
            source = git(self.repo, "rev-parse", "HEAD").stdout.strip()
            ok, detail = self._helper_sign_commit(tag, source, base, tag_sha)
            if not ok:
                return "sign-failed"
            self.log(f"landing helper signed merge commit {detail[:12]} (source {source[:12]})")
        return None

    def _merged_test_python(self, tag: str, sha: str, base: str) -> str:
        """The test interpreter the regression check provisioned for this (tag, base, resolution)."""
        work = self.state_dir / "regress" / self._regress_id(tag, sha, base)
        try:
            data = json.loads((work / "report.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return self._provision_for_acked_land(tag, sha)
        if not data.get("dependency_inputs_changed"):
            return ""
        py = str(data.get("merged_test_python") or "")
        return py if py and Path(py).is_file() else ""

    def _provision_for_acked_land(self, tag: str, sha: str) -> str:
        """An owner-acked land skips the regression check, so no report carries the merged test interpreter."""
        if not self._acked(tag, sha):
            return ""
        prov = provision.provision_testenv(self.repo, tag=tag, state_dir=self.state_dir)
        if not prov.get("ok"):
            self.log(f"{tag}: provisioning the merged test environment for the acked land failed: {prov.get('error')}")
            return ""
        return str(prov.get("test_python") or "")

    def _land_merge_error(self, tag: str, err: str) -> str:
        if not err.startswith("provision-error"):
            return err
        git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
        self.log(f"lockfile provisioning failed for {tag}: {err}")
        return "provision-error"

    def _land_verify_merge(self, tag_sha: str, cur_base: str, head: str, key: Path, target_ref: str) -> str:
        if git(self.repo, "merge-base", "--is-ancestor", tag_sha, head).returncode != 0:
            git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
            self.log(f"merge result does not contain tag sha {tag_sha[:12]}")
            return "tag-not-ancestor"
        verr = self.verify_first_parent(cur_base, head, key)
        if verr:
            git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
            self.disarm(f"unsigned first-parent commit on {target_ref} ({verr})")
            return "unsigned-commit"
        return ""

    def _gate_deps(self, cur_base: str, head: str, tag: str, tag_sha: str) -> tuple[str, str]:
        """Prepare the gate's dependency environment; ("", merged_python) or (error_kind, "")."""
        changed = frozenset(git(self.repo, "diff", "--name-only", cur_base, head).stdout.split())
        if provision.node_deps_changed(changed):
            # typecheck(desktop) in the gate's JS lane has to see the merged dependency set.
            res = provision.provision_pnpm(self.repo)
            if not res.get("ok"):
                self.log(f"pnpm provisioning for {tag} failed: {res.get('error')}")
                return "provision-error", ""
        if provision.python_deps_changed(changed):
            merged_python = self._merged_test_python(tag, tag_sha, cur_base)
            if not merged_python:
                self.log(f"no provisioned merged test environment for {tag} on base {cur_base[:12]} — cannot gate")
                return "provision-error", ""
            return "", merged_python
        return "", ""

    def _gate_triple(self, tag_sha: str, base: str) -> str:
        manifest = self._manifest_path()
        mh = hashlib.sha256(manifest.read_bytes()).hexdigest()[:12] if manifest.exists() else "no-manifest"
        return f"{tag_sha[:12]}:{base[:12]}:{mh}"

    def land(self, tag: str, base: str, tag_sha: str) -> str:
        """Merge commit, verify, gate, push (retrying a lost race up to PUSH_ATTEMPTS times).

        Returns 'landed' or an error kind.
        """
        key = Path(self.args.signing_key).expanduser()
        self._landing_helper = self._use_landing_helper()
        if not self._landing_helper and not key.exists():
            self.log(f"signing key missing: {key} (and landing helper {self.args.landing_helper} unavailable)")
            return "signing-key"
        if self._landing_helper:
            self.log("land mode uses the root landing helper for signing and push")
        gate_cmd = self.args.gate_cmd or os.environ.get("UPSTREAM_SYNC_GATE_CMD", "") or DEFAULT_GATE_CMD
        target_ref = self._target_ref()
        timeout = int(self.args.gate_timeout)
        cur_base = base
        for attempt in range(1, PUSH_ATTEMPTS + 1):
            if getattr(self, "_resolution", None) is not None:
                self._resolution = self._load_resolution(tag, tag_sha, cur_base, getattr(self, "_current_conflicts", []))
                if self._resolution is None:
                    git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
                    return "resolution-stale"
            err = self._merge_and_commit(tag, key, cur_base, tag_sha)
            if err:
                return self._land_merge_error(tag, err)
            head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
            v_err = self._land_verify_merge(tag_sha, cur_base, head, key, target_ref)
            if v_err:
                return v_err
            ready_err, merged_python = self._gate_deps(cur_base, head, tag, tag_sha)
            if ready_err:
                git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
                return ready_err
            triple = self._gate_triple(tag_sha, cur_base)
            failures = self.state.setdefault("gate_failures", {})
            if int(failures.get(triple, 0)) >= MAX_GATE_ATTEMPTS_PER_TRIPLE:
                git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
                self.log(f"gate cache: {triple} already failed {failures[triple]} times; not retrying until main/manifest/tag changes")
                return "gate-blocked"
            env, tmp = self.gate_env(cur_base, tag, merged_python)
            try:
                rc, out, errout, timed = self.run_gate(gate_cmd, env, timeout)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
            if timed or rc != 0:
                git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
                if timed:
                    self.log(f"gate timed out after {timeout}s for {tag}")
                    return "gate-timeout"
                failures[triple] = int(failures.get(triple, 0)) + 1
                self.log(f"gate failed for {tag} (triple {triple}, attempt {failures[triple]}): {out[-2000:]} {errout[-2000:]}")
                if "foreman canary FAILED" in f"{out}\n{errout}":
                    self.disarm("Foreman canary failed")
                return "gate-failed"
            failures.pop(triple, None)
            self._announce_gate_notices(tag, head, out)
            proc = self._push_commit(head, target_ref)
            if proc.returncode == 0:
                remote = git(self.repo, "ls-remote", "origin", target_ref, timeout=120).stdout.split()
                if not remote or remote[0] != head:
                    self.disarm(f"post-push verification failed: HEAD={head[:12]} remote={remote[:1]}")
                    return "push-verify"
                ghv = self.github_verified(head)
                if ghv:
                    self.disarm(f"post-push verification failed: {ghv}")
                    return "push-verify"
                self.log(f"landed {tag} at {head[:12]} -> {target_ref} (attempt {attempt})")
                return "landed"
            detail = proc.stderr.strip()
            raced = any(s in detail.lower() for s in ("non-fast-forward", "fetch first", "rejected", "failed to push", "remote main moved"))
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

    # -- conflict resolution (agent worker during soak) ------------------
    @staticmethod
    def _agent_conflicts(conflicts: list[str]) -> list[str]:
        return [p for p in conflicts if p not in RESOLVERS and p not in lockfile_check.LOCKFILES
                and not p.startswith(PRESERVE_PREFIXES)]

    def _resolution_id(self, tag: str, sha: str, base: str) -> str:
        return f"{tag}__{sha[:12]}__{base[:12]}"

    def _resolver_job_id(self) -> str:
        if self.args.resolver_job_id:
            return str(self.args.resolver_job_id).strip()
        job_file = Path(__file__).resolve().parent / "RESOLVER_JOB_ID"
        try:
            return job_file.read_text(encoding="utf-8-sig").strip()
        except OSError:
            return ""

    def _load_resolution(self, tag: str, sha: str, base: str, conflicts: list[str]) -> dict[str, dict] | None:
        """Validate a worker resolution: same tag/sha/base, confined to conflicted paths, no markers."""
        rid = self._resolution_id(tag, sha, base)
        rdir = self.state_dir / "resolutions" / rid
        rjson = rdir / "resolution.json"
        try:
            data = json.loads(rjson.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return None
        if data.get("tag") != tag or data.get("sha") != sha or data.get("base") != base:
            self.log(f"resolution {rid} metadata mismatch — ignoring")
            return None
        files = data.get("files")
        allowed = set(self._agent_conflicts(conflicts))
        if not isinstance(files, dict) or not files:
            self.log(f"resolution {rid} has no files")
            return None
        out: dict[str, dict] = {}
        marker = re.compile(r"^(<{7}|={7}|>{7})( |$)", re.MULTILINE)
        lock_conflicts = {p for p in conflicts if p in lockfile_check.LOCKFILES}
        for path, meta in files.items():
            if not isinstance(path, str) or path.startswith("/") or ".." in Path(path).parts:
                self.log(f"resolution {rid} has unsafe path {path!r}")
                return None
            if path in lock_conflicts:
                continue  # the merge regenerates lockfiles from the merged manifests
            if path not in allowed:
                self.log(f"resolution {rid} touches non-conflicted path {path}")
                return None
            if not isinstance(meta, dict) or meta.get("action") not in ("write", "delete"):
                return None
            if meta["action"] == "delete":
                out[path] = {"action": "delete"}
                continue
            src = (rdir / "files" / path).resolve()
            files_root = (rdir / "files").resolve()
            if files_root not in src.parents or not src.is_file():
                return None
            raw = src.read_bytes()
            if hashlib.sha256(raw).hexdigest() != meta.get("sha256"):
                self.log(f"resolution {rid} hash mismatch for {path}")
                return None
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                self.log(f"resolution {rid} non-UTF-8 file {path}")
                return None
            if marker.search(text):
                self.log(f"resolution {rid} still has conflict markers in {path}")
                return None
            out[path] = {"action": "write", "data": raw}
        for needed in allowed:
            if needed not in out:
                self.log(f"resolution {rid} does not cover conflicted path {needed}")
                return None
        return out

    def _trigger_resolver(self, rid: str) -> None:
        job_id = self._resolver_job_id()
        if not job_id:
            self.log("resolver job id missing (RESOLVER_JOB_ID beside driver) — cannot trigger conflict worker")
            return
        hermes = shutil.which("hermes") or str(Path.home() / ".local" / "bin" / "hermes")
        unit = "upstream-sync-resolve-" + hashlib.sha256(rid.encode("utf-8")).hexdigest()[:10]
        uid = os.getuid()  # windows-footgun: ok -- the resolver runs on the POSIX workstation
        env = {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")}
        systemd_run = shutil.which("systemd-run")
        if systemd_run:
            active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], env=env,
                                    capture_output=True, check=False, timeout=30).returncode == 0
            if active:
                self.log(f"resolver job {job_id} already running ({unit})")
                return
            # A child of this cron wrapper dies with the wrapper's cgroup; the resolver is an
            # agent run of tens of minutes, so it gets its own transient unit.
            cmd = [systemd_run, "--user", f"--unit={unit}", "--collect", "-p", "Nice=10",
                   f"--setenv=HOME={os.environ.get('HOME', str(Path.home()))}",
                   f"--setenv=PATH={os.environ.get('PATH', '/usr/bin:/bin')}",
                   hermes, "cron", "run", job_id]
            try:
                proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8",
                                      errors="replace", timeout=60, check=False)
                if proc.returncode == 0:
                    self.log(f"triggered resolver job {job_id} for {rid} ({unit})")
                    return
                self.log(f"systemd-run resolver trigger failed ({proc.returncode}): {proc.stderr.strip()[:200]}")
            except (OSError, subprocess.SubprocessError) as exc:
                self.log(f"systemd-run resolver trigger failed: {exc}")
        try:
            subprocess.Popen(
                [hermes, "cron", "run", job_id],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
            self.log(f"triggered resolver job {job_id} for {rid}")
        except OSError as exc:
            self.log(f"could not trigger resolver job {job_id}: {exc}")

    def _request_resolution(self, tag: str, sha: str, base: str, conflicts: list[str]) -> Path:
        rid = self._resolution_id(tag, sha, base)
        pending = self.state_dir / "pending_resolution.json"
        prior: dict = {}
        try:
            prior = json.loads(pending.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            prior = {}
        if prior.get("id") != rid:
            prior = {}  # another base's request, however it ended, says nothing about this one
        rdir = self.state_dir / "resolutions" / rid
        rdir.mkdir(parents=True, exist_ok=True)
        trigger = False
        if not prior or prior.get("status") in ("requested", "failed"):
            age_h = (time.time() - _ts(str(prior.get("triggered_at", "")))) / 3600 if prior.get("triggered_at") else 999.0
            if prior.get("status") == "failed":
                age_h = (time.time() - _ts(str(prior.get("failed_at", "")))) / 3600 if prior.get("failed_at") else 999.0
                trigger = age_h >= 24.0
            elif not prior:
                trigger = True
            else:
                trigger = age_h >= 6.0
        data = {
            "id": rid, "tag": tag, "sha": sha, "base": base, "conflicts": conflicts,
            "status": prior.get("status") if prior.get("id") == rid else "requested",
            "created_at": prior.get("created_at") if prior.get("id") == rid else now(),
            "requested_at": prior.get("requested_at") if prior.get("id") == rid else now(),
            "triggered_at": prior.get("triggered_at", ""), "error": prior.get("error", ""),
            "resolver_dir": str(rdir),
        }
        if data["status"] not in ("ready",):
            data["status"] = "requested"
        if trigger:
            data["triggered_at"] = now()
            self._write_pending(pending, data)
            self._trigger_resolver(rid)
        else:
            self._write_pending(pending, data)
        return pending

    def _write_pending(self, pending: Path, data: dict) -> None:
        tmp = pending.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
        tmp.replace(pending)

    def _preview_during_soak(self, tag: str, record: dict, sha: str, base: str) -> None:
        """Before soak expires, preview conflicts so the conflict worker can use the soak window."""
        result = self.classify(base, sha)
        if result is None:
            return
        tier, conflicts = result
        sensitive = self.sensitive_diff(base, sha) if (not self._is_rehearsal() and not self.args.allow_sensitive) else []
        record["preview"] = {"tier": tier, "conflicts": conflicts, "sensitive": sensitive, "base": base, "sha": sha, "at": now()}
        record["resolution_ready"] = False  # re-derived for this base: a resolution is only valid for the base it was made on
        if sensitive:
            record["status"] = "held"
            self.notify(
                f"sensitive:{tag}", ",".join(sensitive[:6]),
                f"upstream-sync: {tag} touches fork-controlled path(s): {', '.join(sensitive[:6])} — holding",
                repeat_hours=REALERT_HOURS,
            )
            return
        needs_agent = self._agent_conflicts(conflicts)
        if tier == 2 and needs_agent:
            if self._load_resolution(tag, sha, base, conflicts) is not None:
                record["resolution_ready"] = True
                self.log(f"{tag}: resolution ready for {len(needs_agent)} conflict(s)")
                return
            pending = self._request_resolution(tag, sha, base, needs_agent)
            record["resolution_request"] = str(pending)
            self.log(f"{tag}: conflict preview requested resolution for {len(needs_agent)} path(s)")
        elif tier <= 1:
            self.log(f"{tag}: pre-soak preview tier {tier}, no agent conflicts")

    # -- full-suite regression check (report-only) ----------------------
    def _regress_id(self, tag: str, sha: str, base: str) -> str:
        rjson = self.state_dir / "resolutions" / self._resolution_id(tag, sha, base) / "resolution.json"
        try:
            rh = hashlib.sha256(rjson.read_bytes()).hexdigest()[:10]
        except OSError:
            rh = "none"
        return f"{tag}__{sha[:12]}__{base[:12]}__{rh}"

    def _regress_report_only(self, tag: str, record: dict, sha: str, base: str) -> None:
        """Start/poll the background full-suite regression check; it informs, it never blocks a land."""
        if self.args.regress == "off" or self._is_rehearsal():
            return
        try:
            self._regress_step(tag, record, sha, base)
        except Exception as exc:  # health: allow BLE001 -- report-only boundary: nothing here may disturb the land path
            self.log(f"{tag}: regression check error {exc!r}")

    def _regress_step(self, tag: str, record: dict, sha: str, base: str) -> dict | None:
        """Start or poll the check for this (tag, base, resolution); the report once there is one."""
        worker = Path(__file__).resolve().parent / "regress_check.py"
        if not worker.is_file():
            return None
        rid = self._regress_id(tag, sha, base)
        work = self.state_dir / "regress" / rid
        rec = record.setdefault("regress", {})
        self._regress_prune()
        report = work / "report.json"
        if report.is_file():
            try:
                data = json.loads(report.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                return None
            verdict = data.get("verdict")
            if verdict in ("error", "incomplete", "provision_error") and self._regress_expired(data):
                rec["attempts"] = int(rec.get("attempts", 0)) + 1
                self.log(f"{tag}: regression check {rid} ended {verdict} — rerunning (attempt {rec['attempts'] + 1})")
                shutil.rmtree(work, ignore_errors=True)
            else:
                self._regress_report(tag, rid, rec, data, report)
                return data
        unit = "upstream-sync-regress-" + hashlib.sha256(rid.encode()).hexdigest()[:10]
        uid = os.getuid()  # windows-footgun: ok -- the regression check needs systemd, which is POSIX-only
        env = {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{uid}")}
        active = subprocess.run(["systemctl", "--user", "is-active", "--quiet", unit], env=env,
                                capture_output=True, check=False, timeout=30).returncode == 0
        if active:
            self.log(f"{tag}: regression check running ({unit})")
            return None
        started = rec.get("started_id") == rid and rec.get("started_at")
        if started and time.time() - _ts(str(rec["started_at"])) < REGRESS_RETRY_HOURS * 3600:
            self.log(f"{tag}: regression check {rid} produced no report yet — waiting before a retry")
            return None
        systemd_run = shutil.which("systemd-run")
        if not systemd_run:
            self.log(f"{tag}: regression check skipped (no systemd-run)")
            return None
        work.mkdir(parents=True, exist_ok=True)
        cmd = [systemd_run, "--user", f"--unit={unit}", "--collect", "-p", "MemoryMax=24G", "-p", "MemorySwapMax=0",
               "-p", "OOMPolicy=continue", "-p", "Nice=15", "-p", "CPUWeight=20",
               f"--setenv=HOME={os.environ.get('HOME', str(Path.home()))}",
               f"--setenv=PATH={os.environ.get('PATH', '/usr/bin:/bin')}",
               "/usr/bin/python3", str(worker), "--staging", str(self.repo), "--state-dir", str(self.state_dir),
               "--tag", tag, "--tag-sha", sha, "--base", base]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=60, check=False)
        if proc.returncode != 0:
            self.log(f"{tag}: regression check could not start: {proc.stderr.strip()[:200]}")
            return None
        rec.update({"id": rid, "started_id": rid, "started_at": now(), "verdict": "running", "unit": unit})
        self.log(f"{tag}: regression check started as {unit} ({rid})")
        return None

    @staticmethod
    def _regress_expired(data: dict) -> bool:
        finished = data.get("finished")
        return bool(finished) and time.time() - _ts(str(finished)) > REGRESS_RETRY_HOURS * 3600

    def _regress_report(self, tag: str, rid: str, rec: dict, data: dict, report: Path) -> None:
        """Record a finished report in state, tell the owner, and feed the graduation counter."""
        confirmed = data.get("confirmed", [])
        verdict = data.get("verdict")
        rec.update({"id": rid, "verdict": verdict, "finished": data.get("finished"),
                    "confirmed": len(confirmed), "flaky": len(data.get("flaky", [])), "report": str(report),
                    "merged_test_python": data.get("merged_test_python", ""),
                    "dependency_inputs_changed": bool(data.get("dependency_inputs_changed"))})
        if verdict == "provision_error":
            # Transient first: the driver reruns a provisioning failure; only a failure that
            # outlives PROVISION_ALERT_HOURS is worth an alert.
            since = rec.get("provision_failed_at") or data.get("finished") or now()
            rec["provision_failed_at"] = since
            if time.time() - _ts(str(since)) >= PROVISION_ALERT_HOURS * 3600:
                self.notify(f"regress:{tag}", f"{rid}:provision_error",
                            f"upstream-sync: {tag} dependency provisioning keeps failing: {data.get('error')} — {report}",
                            repeat_hours=REALERT_HOURS)
        elif verdict in ("regression", "regression-skips"):
            shown = ", ".join(r.get("id", "?") for r in confirmed[:5])
            self.notify(f"regress:{tag}", f"{rid}:{verdict}",
                        f"upstream-sync: {tag} regression check: {len(confirmed)} previously passing test(s) "
                        f"now fail — {shown} — report {report}", repeat_hours=REALERT_HOURS)
        elif verdict == "error":
            self.notify(f"regress:{tag}", f"{rid}:error",
                        f"upstream-sync: {tag} regression check could not run: {data.get('error')} — {report}",
                        repeat_hours=REALERT_HOURS)
        else:
            rec.pop("provision_failed_at", None)
            summary = (data.get("summary") or {}).get("merged") or {}
            self.notify(f"regress:{tag}", f"{rid}:{verdict}",
                        f"upstream-sync: {tag} regression check {verdict}: {summary.get('passed', '?')} tests "
                        f"passed, no previously passing test regressed")
        self._regress_graduate(tag, data)

    def _regress_coverage_ok(self, data: dict) -> bool:
        """A clean verdict only counts when the merged run covered what the base run did.

        The sandbox hides some of the suite from both sides alike, so the base must pass most of it
        (``REGRESS_MIN_PASS_RATIO``) and the merged tree must be within a point of the base.
        """
        summ = data.get("summary") or {}
        ratio = {}
        for side in ("base", "merged"):
            tests = (summ.get(side) or {}).get("tests") or 0
            passed = (summ.get(side) or {}).get("passed") or 0
            if not tests:
                return False
            ratio[side] = passed / tests
        return ratio["base"] >= REGRESS_MIN_PASS_RATIO and ratio["merged"] >= ratio["base"] - 0.01

    def _gate_state(self) -> dict:
        gate = self.state.setdefault("regress_gate", {})
        gate.setdefault("tags", {})
        return gate

    def _gate_blocking(self) -> bool:
        """A land waits for a clean report and a regression holds it (``auto`` and ``enforce``)."""
        return self.args.regress in ("auto", "enforce")

    def _gate_enforced(self) -> bool:
        """The soak may be short: ``enforce``, or ``auto`` once two clean driver-run reports graduated it."""
        mode = self.args.regress
        return mode == "enforce" or (mode == "auto" and bool(self._gate_state().get("enforcing")))

    def _gate_demote(self, why: str) -> None:
        gate = self._gate_state()
        if gate.get("enforcing") or gate["tags"]:
            gate.update({"enforcing": False, "tags": {}, "demoted": now(), "demoted_why": why})
            self.log(f"regression gate demoted to the full soak: {why}")

    def _regress_graduate(self, tag: str, data: dict) -> None:
        gate = self._gate_state()
        verdict = data.get("verdict")
        if verdict == "clean" and not self._regress_coverage_ok(data):
            verdict = "low-coverage"
        if verdict in ("error", "incomplete", "provision_error"):
            return  # no information about the release itself
        gate["tags"][tag] = verdict
        if self.args.regress != "auto" or gate.get("enforcing"):
            return
        newest = sorted(gate["tags"], key=lambda t: _semver(t) or (0, 0, 0), reverse=True)[:REGRESS_GRADUATE_TAGS]
        if len(newest) == REGRESS_GRADUATE_TAGS and all(gate["tags"][t] == "clean" for t in newest):
            gate.update({"enforcing": True, "since": now(), "basis": newest})
            soaks = "/".join(f"{int(h)}h" for h in SOAK_HOURS_GATED.values())
            self.notify("regress-graduated", ",".join(newest),
                        f"upstream-sync: regression gate graduated after clean reports for {', '.join(newest)} — "
                        f"landing now waits for a clean report, and the soak is {soaks} (patch/minor/major, major "
                        f"also needs your ack)")

    def _ack_path(self, tag: str, sha: str) -> Path:
        return self.state_dir / "ack" / f"{tag}__{sha[:12]}"

    def _acked(self, tag: str, sha: str) -> bool:
        return self._ack_path(tag, sha).exists()

    def _regress_land_gate(self, tag: str, record: dict, sha: str, base: str) -> bool:
        """True = hold the land: it needs a clean report for this exact (tag, base, resolution)."""
        if not self._gate_blocking() or self._is_rehearsal() or self.args.tag:
            return False  # --tag is an operator-directed run, exempt from the soak and the gap the same way
        if self._acked(tag, sha):
            self.log(f"{tag}: regression gate overridden by ack {self._ack_path(tag, sha)}")
            self._gate_demote(f"owner ack used for {tag}")
            return False
        try:
            data = self._regress_step(tag, record, sha, base)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.log(f"{tag}: regression gate cannot read the check ({exc!r}) — holding")
            return True
        rec = record.setdefault("regress", {})
        if data is None:
            record["status"] = "regress-wait"
            self.log(f"{tag}: landing waits for a regression report on base {base[:12]}")
            return True
        verdict = data.get("verdict")
        if verdict == "clean":
            return False
        if verdict == "provision_error":
            if int(rec.get("attempts", 0)) + 1 >= REGRESS_MAX_ATTEMPTS:
                record["status"] = "provision-hold"
                self.notify(f"regress-hold:{tag}", f"{sha[:12]}:{verdict}",
                            f"upstream-sync: {tag} is HELD — dependency provisioning failed "
                            f"{rec.get('attempts', 0) + 1} times (~24h; {data.get('error') or 'no detail'}). "
                            f"Override with: touch {self._ack_path(tag, sha)}", repeat_hours=REALERT_HOURS)
            else:
                record["status"] = "regress-wait"
            return True
        if verdict in ("regression", "regression-skips"):
            record["status"] = "regression-hold"
            self.notify(f"regress-hold:{tag}", f"{sha[:12]}:{verdict}",
                        f"upstream-sync: {tag} is HELD — previously passing tests now fail "
                        f"({len(data.get('confirmed', []))}); see {rec.get('report')}. Override with: "
                        f"touch {self._ack_path(tag, sha)}", repeat_hours=REALERT_HOURS)
            return True
        if int(rec.get("attempts", 0)) + 1 >= REGRESS_MAX_ATTEMPTS:
            record["status"] = "regression-hold"
            self.notify(f"regress-hold:{tag}", f"{sha[:12]}:{verdict}",
                        f"upstream-sync: {tag} is HELD — the regression check ended {verdict} "
                        f"{rec.get('attempts', 0) + 1} times ({data.get('error') or 'no detail'}). "
                        f"Override with: touch {self._ack_path(tag, sha)}", repeat_hours=REALERT_HOURS)
        else:
            record["status"] = "regress-wait"
        return True

    def _regress_prune(self) -> None:
        root = self.state_dir / "regress"
        if not root.is_dir():
            return
        cutoff = time.time() - REGRESS_KEEP_DAYS * 86400
        for entry in root.iterdir():
            try:
                if entry.is_dir() and entry.name != "baseline" and entry.stat().st_mtime < cutoff:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue
        baseline = root / "baseline"
        if baseline.is_dir():
            files = sorted(baseline.glob("*.json"), key=lambda q: q.stat().st_mtime, reverse=True)
            for old in files[3:]:
                old.unlink(missing_ok=True)

    def _handle_record_sha(self, tag: str, sha: str) -> int | None:
        record = self.state["tags"].setdefault(tag, {})
        prior_sha = record.get("sha")
        if prior_sha and prior_sha != sha:
            if record.get("status") in ("landed", "merged"):
                self.disarm(f"tag {tag} moved after landing ({prior_sha[:12]} -> {sha[:12]})")
                return self._error("tag-moved", tag)
            self.log(f"{tag}: tag moved {prior_sha[:12]} -> {sha[:12]} during soak; restarting the soak clock")
            record.clear()
            record.update({"tag": tag, "sha": sha, "first_seen": now(), "status": "soaking"})
            self.state.setdefault("releases", {}).setdefault(tag, {})["first_seen"] = record["first_seen"]
            self.notify(
                f"tagmoved:{tag}", sha[:12],
                f"upstream-sync: {tag} tag moved to {sha[:12]} during soak — clock restarted",
                repeat_hours=REALERT_HOURS,
            )
            self.mark_success()
            return 0
        record.update({"sha": sha, "tag": tag})
        return None

    def _check_origin_history(self, tag: str) -> int | None:
        base = git(self.repo, "rev-parse", f"origin/{self.args.branch}").stdout.strip()
        if not base:
            return None
        prev = self.state.get("last_origin_tip")
        if prev and prev != base and git(self.repo, "merge-base", "--is-ancestor", prev, base).returncode != 0:
            self.disarm("origin history rewritten")
            return self._error("origin-rewritten", tag)
        self.state["last_origin_tip"] = base
        return None

    def _line_anchor(self, ver: tuple[int, int, int], record: dict) -> float:
        """Epoch of the first sighting of the oldest unlanded release in ``ver``'s minor line.

        Superseded candidates keep their ``releases`` entry, so a newer patch inherits the age of
        the line; a tag that moved had its entry reset, so a moved tag still costs a full soak.
        """
        merged_max = self._merged_max()
        own = _ts(str(record["first_seen"]))
        times = [own]
        for name, seen in self.state.get("releases", {}).items():
            other = _semver(name)
            if other is None or other[:2] != ver[:2] or (merged_max is not None and other <= merged_max):
                continue
            if seen.get("first_seen"):
                times.append(_ts(str(seen["first_seen"])))
        return min(t for t in times if t)

    def _pre_merge_wait(self, tag: str, record: dict, sha: str, base: str) -> int | None:
        if git(self.repo, "merge-base", "--is-ancestor", sha, base).returncode == 0:
            record.update({"status": "merged", "updated": now()})
            self.log(f"{tag} already merged in origin/{self.args.branch}")
            self.mark_success()
            return 0
        record.setdefault("first_seen", now())
        if not self.args.tag and not self._is_rehearsal():
            ver = _semver(tag)
            bump = _bump_kind(self._merged_max(), ver) if ver else "major"
            table = SOAK_HOURS_GATED if self._gate_enforced() else SOAK_HOURS_BY_BUMP
            soak_hours = float(self.args.min_age_hours) if self.args.min_age_hours is not None else table[bump]
            own_age_h = (time.time() - _ts(str(record["first_seen"]))) / 3600
            age_h = own_age_h
            if self.args.min_age_hours is None and ver and bump in ("patch", "minor"):
                # Line-age soak: upstream patches arrive faster than the soak, and a newer tag replacing
                # the candidate would restart the clock forever. Count from the first sighting of the
                # oldest unlanded release in this line, but never land a tag sighted < LINE_OWN_MIN_HOURS ago.
                anchor = self._line_anchor(ver, record)
                age_h = (time.time() - anchor) / 3600
                record["soak_anchor"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(anchor))
                if age_h >= soak_hours and own_age_h < LINE_OWN_MIN_HOURS:
                    self.log(f"{tag}: line soaked {age_h:.1f}h but the tag itself only {own_age_h:.1f}h "
                             f"(< {LINE_OWN_MIN_HOURS:g}h) — waiting")
                    age_h = min(age_h, soak_hours - 0.001)
            if age_h >= soak_hours and bump == "major" and self._gate_enforced() and not self._acked(tag, sha):
                record.update({"status": "held", "updated": now()})
                self.notify(
                    f"ack:{tag}", sha[:12],
                    f"upstream-sync: {tag} is a major release past its soak — it lands only on your ack: "
                    f"touch {self._ack_path(tag, sha)}",
                    repeat_hours=REALERT_HOURS,
                )
                self.mark_success()
                return 0
            if age_h < soak_hours:
                record.update({"status": "soaking", "soak_hours": soak_hours, "bump": bump, "updated": now()})
                self.log(f"{tag}: soaked {age_h:.1f}h of {soak_hours:g}h ({bump}) — waiting")
                if self.args.mode == "land" and not self._is_rehearsal():
                    self._preview_during_soak(tag, record, sha, base)
                    ready = record.get("resolution_ready") or (record.get("preview") or {}).get("tier", 2) <= 1
                    if ready and record.get("status") != "held":
                        self._regress_report_only(tag, record, sha, base)
                self.mark_success()
                return 0
        if self.args.mode == "land" and not self._is_rehearsal() and not self.args.tag:
            last_land = self.state.get("last_land") or {}
            if last_land.get("at"):
                gap_h = (time.time() - _ts(str(last_land["at"]))) / 3600
                if gap_h < LAND_GAP_HOURS:
                    self.log(f"{tag}: last land {gap_h:.1f}h ago (< {LAND_GAP_HOURS:g}h gap) — waiting")
                    self.mark_success()
                    return 0
                promoted = (self.state.get("promoted") or {}).get("sha")
                if self._gate_enforced() and last_land.get("sha") and promoted != last_land.get("sha"):
                    self.log(f"{tag}: previous land {str(last_land.get('sha'))[:12]} is not promoted yet — waiting")
                    self.mark_success()
                    return 0
        return None

    def _finish_landed(self, tag: str, sha: str, preserved: list[str]) -> int:
        pending = self.state_dir / "pending_resolution.json"
        try:
            data = json.loads(pending.read_text(encoding="utf-8-sig"))
            if data.get("tag") == tag and data.get("sha") == sha:
                data["status"] = "landed"
                data["landed_at"] = now()
                self._write_pending(pending, data)
        except (OSError, ValueError):
            pass
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        deferred = list(getattr(self, "_deferred_github", []) or preserved)
        record = self.state["tags"][tag]
        record.update({"status": "landed", "updated": now(), "landed_sha": head, "deferred_github": deferred})
        self.state["last_land"] = {"tag": tag, "sha": head, "at": now()}
        if not self._is_rehearsal() and self._target_ref() == f"refs/heads/{self.args.branch}":
            request = {"tag": tag, "sha": head, "landed_at": now(), "requested_at": now()}
            req_path = self.state_dir / "deploy_request.json"
            tmp_req = req_path.with_suffix(".json.tmp")
            tmp_req.write_text(json.dumps(request, indent=1, sort_keys=True), encoding="utf-8")
            tmp_req.replace(req_path)
        self.state["notified"].pop(f"tag:{tag}", None)
        extra = f"; preserved .github ({len(deferred)} path(s) deferred)" if deferred else ""
        self.notify(
            f"tag:{tag}", "landed",
            f"upstream-sync: merged {tag} ({sha[:11]}) into {self._target_ref()} and pushed{extra}",
        )
        self.mark_success()
        return 0

    def _record_handoff(self, tag: str, sha: str, base: str, conflicts: list[str], sensitive: list[str], first: bool) -> int:
        handoff_path = self.handoff(tag, sha, base, conflicts, sensitive)
        self.state["tags"].setdefault(tag, {})["handoff"] = str(handoff_path)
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
        if first:
            self.log(f"{tag}: tier 2 handoff, conflicts={conflicts} sensitive={sensitive}")
        self.mark_success()
        return 0

    def _tier2_outcome(self, tag: str, record: dict, sha: str, base: str, conflicts: list[str], sensitive: list[str],
                       first_sighting: bool) -> int:
        """Tier 2 with no usable resolution: wait for the resolver on this base, else hand off to a human."""
        if self._wait_for_resolution(tag, record, sha, base, conflicts, sensitive):
            self.mark_success()
            return 0
        return self._record_handoff(tag, sha, base, conflicts, sensitive, first_sighting)

    def _wait_for_resolution(self, tag: str, record: dict, sha: str, base: str, conflicts: list[str],
                             sensitive: list[str]) -> bool:
        """True while the resolver is still working on THIS base: wait for it instead of handing off.

        The soak can end after the base moved (a fork commit), when the earlier resolution no longer
        applies and the next one has not been made yet. A resolver that blocked on this base, a wait
        past ``RESOLUTION_WAIT_HOURS`` and anything only a human can merge still hand off.
        """
        if sensitive or self.args.mode != "land" or self._is_rehearsal() or self.args.tag:
            return False
        needs_agent = self._agent_conflicts(conflicts)
        if not needs_agent:
            return False
        path = self.state_dir / "pending_resolution.json"
        rid = self._resolution_id(tag, sha, base)
        try:
            prior = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            prior = {}
        failed_h = (time.time() - _ts(str(prior.get("failed_at")))) / 3600 if prior.get("failed_at") else 999.0
        if prior.get("id") == rid and prior.get("status") == "failed" and failed_h < 24.0:
            return False  # the resolver blocked on this base: a human is told (it is retried after a day)
        pending = self._request_resolution(tag, sha, base, needs_agent)
        try:
            data = json.loads(pending.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        waited_h = (time.time() - _ts(str(data.get("requested_at") or now()))) / 3600
        if data.get("id") != rid or waited_h > RESOLUTION_WAIT_HOURS:
            return False
        record.update({"status": "resolving", "updated": now()})
        self.log(f"{tag}: soak done; waiting for the resolver on base {base[:12]} ({waited_h:.1f}h of {RESOLUTION_WAIT_HOURS:g}h)")
        return True

    def _accept_tier2_resolution(self, tag: str, sha: str, base: str, conflicts: list[str], sensitive: list[str]) -> bool:
        if sensitive or self.args.mode != "land":
            return False
        resolution = self._load_resolution(tag, sha, base, conflicts)
        if resolution is None:
            return False
        self._resolution = resolution
        return True

    def _apply_arming_latch(self) -> None:
        if self.args.mode != "land" or self._is_rehearsal():
            return
        ok, why = self.armed_state()
        if ok:
            self.state["notified"].pop("unarmed", None)
            self.state["notified"].pop("disarmed", None)
            return
        self.args.mode = "report"
        if why == "ARMED stale for this manifest":  # disarm() already alerted
            return
        self.notify(
            "unarmed", why,
            f"upstream-sync: land mode is disarmed ({why}) — running report-only; re-arm with scripts/fork/upstream_sync/arm.sh",
            repeat_hours=REALERT_HOURS,
        )

    def maybe_promote(self) -> None:
        """After the promotion soak, sign+push a promoted tag once the workstation deploy is verified."""
        if self.args.mode != "land" or self._is_rehearsal():
            return
        last = self.state.get("last_land") or {}
        tag, sha, at = str(last.get("tag") or ""), str(last.get("sha") or ""), str(last.get("at") or "")
        if not tag or not sha or not at:
            return
        if (self.state.get("promoted") or {}).get("sha") == sha:
            return
        if time.time() - _ts(at) < PROMOTE_HOURS * 3600:
            self.log(f"promotion: waiting soak after landing {sha[:12]} ({tag})")
            return
        try:
            dep = json.loads((self.state_dir / "deploy_state.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            dep = {}
        okdeploy = dep.get("last_success") or {}
        if okdeploy.get("sha") != sha:
            self.log(f"promotion: waiting for workstation deploy verification of {sha[:12]} ({tag})")
            return
        name = f"{tag}-promoted"
        if not self._use_landing_helper():
            self.log(f"promotion: landing helper unavailable for {name}")
            return
        ok, _detail = self._helper_sign_tag(name, sha)
        if ok:
            self.state["promoted"] = {"name": name, "sha": sha, "tag": tag, "at": now()}
            self.notify(f"promotion:{name}", sha, f"upstream-sync: promoted {tag} at {sha[:11]} as {name}")
        else:
            self.notify(
                "error:promotion", f"{name}:{sha[:12]}",
                f"upstream-sync: promotion tag {name} failed for {sha[:11]} — see {self.log_path}",
                repeat_hours=REALERT_HOURS,
            )

    def _run(self) -> int:
        # ARMED latch: land mode only runs when ARMED matches the deployed MANIFEST.sha256.
        self._apply_arming_latch()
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
        handled = self._check_origin_history("")
        if handled is not None:
            return handled
        self.maybe_promote()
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

        handled = self._handle_record_sha(tag, sha)
        if handled is not None:
            return handled
        record = self.state["tags"][tag]
        handled = self._pre_merge_wait(tag, record, sha, base)
        if handled is not None:
            return handled

        if not self.clean_staging():
            return self._error("staging-prep", tag)
        result = self.classify(base, sha)
        if result is None:
            return self._error("merge-tree", tag)
        tier, conflicts = result
        self._current_conflicts = conflicts
        self._resolution = None
        sensitive = self.sensitive_diff(base, sha) if (not self._is_rehearsal() and not self.args.allow_sensitive) else []
        if sensitive and tier < 2:
            tier = 2
        resolution_used = self._accept_tier2_resolution(tag, sha, base, conflicts, sensitive) if tier == 2 else False
        if resolution_used:
            tier = 1
        preserved = self.preserve_paths(base, sha)
        status = "clean" if tier in (0, 1) else "handoff"
        first_sighting = record.get("status") != status or record.get("sha") != sha
        record.update({
            "status": status, "tier": tier, "conflicts": conflicts, "sensitive": sensitive,
            "deferred_github": preserved, "base": base, "updated": now(), "mode": self.args.mode,
            "resolution_used": resolution_used,
        })

        if tier == 2:
            return self._tier2_outcome(tag, record, sha, base, conflicts, sensitive, first_sighting)

        if self.args.mode == "land":
            if self._regress_land_gate(tag, record, sha, base):
                self.mark_success()
                return 0
            outcome = self.land(tag, base, sha)
            if outcome == "landed":
                return self._finish_landed(tag, sha, preserved)
            record["last_error"] = outcome
            return self._error(outcome, tag)

        deferred_note = f" (preserves fork .github: {len(preserved)} deferred path(s))" if preserved else ""
        self.notify(
            f"tag:{tag}", "clean",
            f"upstream-sync: {tag} is a clean merge into {self.args.branch} — ready to land (report-only; run --mode land with a gate){deferred_note}",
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
    env_min_age = os.environ.get("UPSTREAM_SYNC_MIN_AGE_HOURS")
    parser.add_argument("--min-age-hours", type=float,
                        default=float(env_min_age) if env_min_age else None,
                        help="Override the soak hours (0 disables it); default is 72h patch / 7d minor / 14d major from first sighting.")
    parser.add_argument("--tag", default="", help="Override the releases/latest lookup (tests, re-runs).")
    parser.add_argument("--signing-key", default=os.environ.get("UPSTREAM_SYNC_SIGNING_KEY", str(DEFAULT_SIGNING_KEY)))
    parser.add_argument("--landing-helper",
                        default=os.environ.get("UPSTREAM_SYNC_LANDING_HELPER", str(DEFAULT_LANDING_HELPER)),
                        help="Root-owned helper for signing/pushing with the machine-account keys.")
    parser.add_argument("--gate-cmd", default="", help="Shell command run in the staging tree; exit 0 = green.")
    parser.add_argument("--gate-timeout", type=int,
                        default=int(os.environ.get("UPSTREAM_SYNC_GATE_TIMEOUT", str(GATE_TIMEOUT_SECONDS))))
    parser.add_argument("--sandbox", choices=["auto", "on", "off"],
                        default=os.environ.get("UPSTREAM_SYNC_SANDBOX", "auto"),
                        help="auto: bwrap for the default pinned gate only; on: always; off: never.")
    parser.add_argument("--manifest", default=os.environ.get("UPSTREAM_SYNC_MANIFEST", ""),
                        help="Pinned MANIFEST.sha256 checked by the ARMED latch (default: beside this script).")
    parser.add_argument("--armed-file", default=os.environ.get("UPSTREAM_SYNC_ARMED_FILE", ""),
                        help="ARMED latch file containing sha256(MANIFEST.sha256) (default: beside this script).")
    parser.add_argument("--regress", choices=["off", "report", "auto", "enforce"],
                        default=os.environ.get("UPSTREAM_SYNC_REGRESS", "auto"),
                        help="Full-suite regression check during the soak. off; report: report only; auto: a land "
                             "needs a clean report and a regression holds it; the soak shortens once the two newest "
                             "reported releases are clean; enforce: both, always.")
    parser.add_argument("--resolver-job-id", default=os.environ.get("UPSTREAM_SYNC_RESOLVER_JOB_ID", ""),
                        help="Hermes cron job id that resolves Tier-2 conflicts during the soak window.")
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
