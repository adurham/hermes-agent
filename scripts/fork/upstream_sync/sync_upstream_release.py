#!/usr/bin/env python3
"""Staged, six-hourly sync of the latest stable Hermes upstream release into the fork.

The sync never runs in the live checkout. It stages the merge in its own clone
(default ``~/repos/hermes-agent-upstream-sync``), classifies it, and:

* Tier 0 -- clean merge: in ``report`` mode it says so once; in ``land`` mode it
  makes a signed merge commit, runs the gate command, pushes ``main`` and
  verifies the remote moved.
* Tier 2 -- any conflict (Tier 1, deterministic resolvers, is the extension
  point: add a path to ``RESOLVERS``): it leaves the staging tree clean, writes
  a handoff file under ``<state-dir>/handoff/<tag>.md`` and announces that once.

Output contract (``--no-agent`` cron): silent when there is nothing new. One
line per tag state change (clean-and-ready, handoff, landed, error); repeated
runs with the same state print nothing. Progress goes to
``<state-dir>/sync.log``.
"""

from __future__ import annotations

import argparse
import json
import re
import os
import shutil
import subprocess
import sys
import shlex
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_REPO = Path.home() / "repos" / "hermes-agent-upstream-sync"
DEFAULT_LIVE_REPO = Path.home() / "repos" / "hermes-agent"
DEFAULT_STATE_DIR = Path.home() / ".hermes" / "cache" / "upstream_sync"
DEFAULT_SIGNING_KEY = Path.home() / ".ssh" / "id_ed25519_amdworkstation_signing"
DEFAULT_UPSTREAM = "NousResearch/hermes-agent"
DEFAULT_ORIGIN_URL = "https://github.com/adurham/hermes-agent.git"
COMMIT_NAME = "Adam Durham"
COMMIT_EMAIL = "amdnative@gmail.com"

# path -> resolver name. A conflict in a listed path is Tier 1: the land path
# resolves it deterministically. Any other conflict makes the run Tier 2 (handoff).
RESOLVERS: dict[str, str] = {"FORK.md": "fork_log"}

# Default gate for land mode: the fork's post-pull contract gate on the merged tree.
DEFAULT_GATE_CMD = (
    "scripts/hermes-python -c 'from hermes_cli.update_contract_gate import run_contract_gate; "
    "ok, msg, _ = run_contract_gate(\".\"); print(msg); raise SystemExit(0 if ok else 1)'"
)


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def git(repo: Path, *args: str, check: bool = False, timeout: int = 120) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=check, env=env, timeout=timeout
    )


def upstream_url(upstream: str) -> str:
    return f"https://github.com/{upstream}.git"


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
        rest = ours[starts[-1] + len(ours[starts[-1]:]):] if starts else ""
        ordered = sorted(merged.items(), key=lambda kv: (_DATE.match(kv[1]).group(1) if _DATE.match(kv[1]) else ""), reverse=True)
        body = "".join(v if v.endswith("\n") else v + "\n" for _, v in ordered)
        text = text[: m.start()] + prefix + body + rest + text[m.end():]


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

    def notify(self, key: str, value: str, message: str) -> bool:
        """Print ``message`` only when ``key``'s notified value changes."""
        if self.state["notified"].get(key) == value:
            return False
        self.state["notified"][key] = value
        print(message, flush=True)
        self._notices += 1
        self.log(f"notify {key}={value}: {message}")
        return True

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

    def resolve_tag(self) -> str | None:
        if self.args.tag:
            return self.args.tag
        try:
            proc = subprocess.run(
                ["gh", "api", f"repos/{self.args.upstream}/releases/latest", "--jq", ".tag_name // empty"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=60,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self.log(f"gh api failed: {exc}")
            return None
        tag = proc.stdout.strip()
        if proc.returncode != 0 or not tag:
            self.log(f"could not resolve latest release tag: {proc.stderr.strip()}")
            return None
        return tag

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
        for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
            if (Path(git(self.repo, "rev-parse", "--git-dir").stdout.strip()) / marker).exists():
                git(self.repo, "merge", "--abort")
        steps = [
            ("checkout", "-q", self.args.branch),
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

    # -- alerts / handoff ------------------------------------------------
    def handoff(self, tag: str, sha: str, base: str, conflicts: list[str]) -> Path:
        handoff_dir = self.state_dir / "handoff"
        handoff_dir.mkdir(parents=True, exist_ok=True)
        path = handoff_dir / f"{tag}.md"
        listed = "\n".join(f"- `{c}`" for c in conflicts) or "- (none listed)"
        path.write_text(
            f"# Upstream release {tag} needs a hand merge\n\n"
            f"- Tag: `{tag}` (`{sha}`), detected {now()}\n"
            f"- Fork main tip at detection: `{base}`\n"
            f"- Tier: 2 (conflicts outside the deterministic resolver set)\n"
            f"- Staging clone: `{self.repo}`\n\n"
            f"## Conflict files\n\n{listed}\n\n"
            f"## Start\n\n"
            f"```sh\ncd {self.repo}\n"
            f"git checkout {self.args.branch} && git reset --hard origin/{self.args.branch}\n"
            f"git merge --no-ff --no-commit {tag}\n"
            f"```\n\n"
            f"Resolve against the `FORK.md` log entries for each file, run the fork contract gate\n"
            f"(`scripts/run_tests.sh <CONTRACT_TEST_PATHS>`), then commit signed and push.\n"
        )
        return path

    def land(self, tag: str, sha: str) -> str:
        """Merge commit, gate, push. Returns 'landed' or an error kind."""
        key = Path(self.args.signing_key).expanduser()
        if not key.exists():
            self.log(f"signing key missing: {key}")
            return "signing-key"
        gate_cmd = self.args.gate_cmd or os.environ.get("UPSTREAM_SYNC_GATE_CMD", "") or DEFAULT_GATE_CMD
        ident = [
            "-c", "commit.gpgsign=true", "-c", "gpg.format=ssh", "-c", f"user.signingkey={key}",
            "-c", f"user.name={COMMIT_NAME}", "-c", f"user.email={COMMIT_EMAIL}",
        ]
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
        # --gate-cmd is an operator-configured command line; split it, never hand it to a shell.
        proc = subprocess.run(shlex.split(gate_cmd), cwd=self.repo, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", check=False, timeout=3600)
        if proc.returncode != 0:
            git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
            self.log(f"gate failed for {tag}: {proc.stdout[-2000:]} {proc.stderr[-2000:]}")
            return "gate-failed"
        proc = git(self.repo, "push", "origin", f"{self.args.branch}:refs/heads/{self.args.branch}", timeout=600)
        if proc.returncode != 0:
            git(self.repo, "reset", "--hard", "-q", f"origin/{self.args.branch}")
            self.log(f"push failed for {tag}: {proc.stderr.strip()}")
            return "push-failed"
        head = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        remote = git(self.repo, "ls-remote", "origin", f"refs/heads/{self.args.branch}", timeout=120).stdout.split()
        if not remote or remote[0] != head:
            self.log(f"push verify failed: HEAD={head} remote={remote[:1]}")
            return "push-verify"
        return "landed"

    # -- main flow -------------------------------------------------------
    def run(self) -> int:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        import fcntl  # POSIX-only: imported lazily so the module imports on Windows

        self.state_dir.mkdir(parents=True, exist_ok=True)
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
        self.notify(f"error:{kind}", tag, f"upstream-sync: {kind} for {tag or 'latest release'} — see {self.log_path}")
        return 0

    def _run(self) -> int:
        if not self.ensure_repo():
            return self._error("bootstrap")
        if not self.fetch_origin():
            return self._error("fetch-origin")
        tag = self.resolve_tag()
        if not tag:
            return self._error("resolve-tag")
        if not self.ensure_tag(tag):
            return self._error("fetch-tag", tag)
        sha = git(self.repo, "rev-parse", f"refs/tags/{tag}^{{commit}}").stdout.strip()
        base = git(self.repo, "rev-parse", f"origin/{self.args.branch}").stdout.strip()
        if not sha or not base:
            return self._error("resolve-commit", tag)

        record = self.state["tags"].setdefault(tag, {})
        record.update({"sha": sha, "tag": tag})
        if git(self.repo, "merge-base", "--is-ancestor", sha, base).returncode == 0:
            record.update({"status": "merged", "updated": now()})
            self.state["notified"].pop("error:fetch-tag", None)
            self.log(f"{tag} already merged in origin/{self.args.branch}")
            return 0

        if not self.clean_staging():
            return self._error("staging-prep", tag)
        result = self.classify(base, sha)
        if result is None:
            return self._error("merge-tree", tag)
        tier, conflicts = result
        status = "clean" if tier == 0 else "handoff"
        first_sighting = record.get("status") != status or record.get("sha") != sha
        record.update({
            "status": status, "tier": tier, "conflicts": conflicts,
            "base": base, "updated": now(), "mode": self.args.mode,
        })
        self.state["notified"].pop("error:merge-tree", None)
        self.state["notified"].pop("error:fetch-tag", None)

        if tier == 2:
            handoff_path = self.handoff(tag, sha, base, conflicts)
            record["handoff"] = str(handoff_path)
            self.notify(
                f"tag:{tag}", "handoff",
                f"upstream-sync: {tag} needs a hand merge — {len(conflicts)} conflict(s): "
                f"{', '.join(conflicts[:6])}{' …' if len(conflicts) > 6 else ''} (handoff: {handoff_path})",
            )
            if first_sighting:
                self.log(f"{tag}: tier 2 handoff, conflicts={conflicts}")
            return 0

        if tier == 1:
            # Kept for the deterministic-resolver phase; no resolver is registered yet.
            self.notify(f"tag:{tag}", "tier1-unsupported", f"upstream-sync: {tag} needs a deterministic resolver that is not implemented")

        if self.args.mode == "land":
            outcome = self.land(tag, sha)
            if outcome == "landed":
                record.update({"status": "landed", "updated": now()})
                self.notify(f"tag:{tag}", "landed", f"upstream-sync: merged {tag} ({sha[:11]}) into {self.args.branch} and pushed")
                return 0
            record["last_error"] = outcome
            return self._error(outcome, tag)

        self.notify(
            f"tag:{tag}", "clean",
            f"upstream-sync: {tag} is a clean merge into {self.args.branch} — ready to land (report-only; run --mode land with a gate)",
        )
        if first_sighting:
            self.log(f"{tag}: tier 0 clean merge into {base}")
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
