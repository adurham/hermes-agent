#!/usr/bin/python3
"""Root-owned landing helper for the upstream-release sync.

Runs with the sync bot's signing and deploy keys (owned by the ``upstream-sync`` system
account under /var/lib/upstream-sync, unreadable by the invoking user), validates every
argument itself, and is the only path that can sign bot commits/tags or push them.

Operations:
  sign-commit --repo R --source S --base B --tag T --tag-sha TS
      Create a signed merge commit with S's tree/parents/message, update refs/heads/main.
  push --repo R --sha S --ref REF
      Push an already signed bot commit to refs/heads/main or refs/heads/upstream-sync/*.
  sign-tag --repo R --name NAME --sha S
      Create and push a signed promoted-release tag for commit S.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FIXED_REPO = Path("/home/adam.durham/repos/hermes-agent-upstream-sync")
KEY_DIR = Path("/var/lib/upstream-sync/keys")
SIGNING_KEY = KEY_DIR / "signing"
SIGNING_PUB = KEY_DIR / "signing.pub"
DEPLOY_KEY = KEY_DIR / "deploy"
KNOWN_HOSTS = Path("/var/lib/upstream-sync/known_hosts")
ORIGIN_SSH = "git@github.com:adurham/hermes-agent.git"
COMMIT_NAME = "Hermes Upstream Sync"
COMMIT_EMAIL = "amdnative@gmail.com"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
TAG_RE = re.compile(r"^v[0-9][0-9A-Za-z.+_-]*$")
PROMOTED_RE = re.compile(r"^v[0-9][0-9A-Za-z.+_-]*-promoted$")
REF_RE = re.compile(r"^refs/heads/(main|upstream-sync/[A-Za-z0-9._/-]+)$")


def die(message: str, code: int = 2) -> int:
    print(f"upstream-sync-land: {message}", file=sys.stderr)
    return code


def ssh_env() -> dict[str, str]:
    env = os.environ.copy()
    env["GIT_SSH_COMMAND"] = (
        f"ssh -F /dev/null -i {DEPLOY_KEY} -o IdentitiesOnly=yes -o IdentityAgent=none "
        f"-o BatchMode=yes -o UserKnownHostsFile={KNOWN_HOSTS} -o StrictHostKeyChecking=yes"
    )
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def git(repo: Path, *args: str, env: dict[str, str] | None = None, timeout: int = 120,
        input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    cmd = ["git", "-C", str(repo), "-c", "core.hooksPath=/dev/null", *args]
    return subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, timeout=timeout, env=env, input=input_text,
    )


def check_repo(raw: str) -> Path | None:
    repo = Path(raw).resolve()
    if repo != FIXED_REPO or not (repo / ".git").is_dir():
        return None
    return repo


def check_keys() -> str | None:
    for path in (SIGNING_KEY, SIGNING_PUB, DEPLOY_KEY, KNOWN_HOSTS):
        if not path.is_file():
            return f"missing {path}"
    return None


def write_allowed() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="upstream-land-"))
    pub = SIGNING_PUB.read_text(encoding="utf-8-sig").strip()
    allowed = tmp / "allowed_signers"
    allowed.write_text(f"* {pub}\n", encoding="utf-8")
    return allowed


def verify_signed(repo: Path, sha: str, allowed: Path) -> bool:
    proc = git(repo, "-c", f"gpg.ssh.allowedSignersFile={allowed}", "verify-commit", sha, timeout=60)
    if proc.returncode != 0:
        print(f"upstream-sync-land: commit {sha[:12]} is not signed by the bot key: {proc.stderr.strip()}",
              file=sys.stderr)
        return False
    return True


def op_sign_commit(args: argparse.Namespace) -> int:
    repo = check_repo(args.repo)
    if repo is None:
        return die(f"repo must be {FIXED_REPO}")
    for label, value in (("source", args.source), ("base", args.base), ("tag-sha", args.tag_sha)):
        if not SHA_RE.match(value):
            return die(f"bad {label} sha")
    if not TAG_RE.match(args.tag) or ".." in args.tag:
        return die("bad tag name")
    keyerr = check_keys()
    if keyerr:
        return die(keyerr)
    head = git(repo, "rev-parse", "HEAD").stdout.strip()
    if head != args.source:
        return die(f"source {args.source[:12]} is not HEAD ({head[:12]})")
    branch = git(repo, "symbolic-ref", "-q", "HEAD").stdout.strip()
    if branch != "refs/heads/main":
        return die(f"staging HEAD is not refs/heads/main ({branch})")
    parents = git(repo, "rev-list", "--parents", "-n", "1", args.source).stdout.split()
    if len(parents) != 3 or parents[1] != args.base or parents[2] != args.tag_sha:
        return die("source commit is not a merge of base + tag sha")
    tag_commit = git(repo, "rev-parse", f"refs/tags/{args.tag}^{{commit}}").stdout.strip()
    if tag_commit != args.tag_sha:
        return die(f"tag {args.tag} resolves to {tag_commit[:12]}, not {args.tag_sha[:12]}")
    tree = git(repo, "rev-parse", f"{args.source}^{{tree}}").stdout.strip()
    raw = git(repo, "cat-file", "commit", args.source).stdout
    _headers, sep, message = raw.partition("\n\n")
    if not sep or not tree:
        return die("could not read source commit")
    if not message.endswith("\n"):
        message += "\n"
    env = os.environ.copy()
    env.update({
        "GIT_AUTHOR_NAME": COMMIT_NAME, "GIT_AUTHOR_EMAIL": COMMIT_EMAIL,
        "GIT_COMMITTER_NAME": COMMIT_NAME, "GIT_COMMITTER_EMAIL": COMMIT_EMAIL,
    })
    proc = git(
        repo, "-c", "gpg.format=ssh", "-c", f"user.signingkey={SIGNING_KEY}",
        "-c", f"user.name={COMMIT_NAME}", "-c", f"user.email={COMMIT_EMAIL}",
        "commit-tree", tree, "-S", "-p", args.base, "-p", args.tag_sha, "-F", "-",
        env=env, timeout=120, input_text=message,
    )
    if proc.returncode != 0:
        return die(f"commit-tree failed: {proc.stderr.strip()}")
    signed = proc.stdout.strip().splitlines()[-1].strip() if proc.stdout.strip() else ""
    if not SHA_RE.match(signed):
        return die(f"unexpected commit-tree output: {proc.stdout.strip()}")
    allowed = write_allowed()
    try:
        if not verify_signed(repo, signed, allowed):
            return die("signed commit failed local verification")
    finally:
        shutil.rmtree(allowed.parent, ignore_errors=True)
    upd = git(repo, "update-ref", "refs/heads/main", signed, args.source)
    if upd.returncode != 0:
        return die(f"update-ref failed: {upd.stderr.strip()}")
    print(f"signed {signed}")
    return 0


def op_push(args: argparse.Namespace) -> int:
    repo = check_repo(args.repo)
    if repo is None:
        return die(f"repo must be {FIXED_REPO}")
    if not SHA_RE.match(args.sha):
        return die("bad sha")
    if not REF_RE.match(args.ref) or ".." in args.ref or "//" in args.ref:
        return die(f"ref not allowed: {args.ref}")
    keyerr = check_keys()
    if keyerr:
        return die(keyerr)
    if git(repo, "cat-file", "-e", f"{args.sha}^{{commit}}").returncode != 0:
        return die("commit object missing")
    allowed = write_allowed()
    try:
        if not verify_signed(repo, args.sha, allowed):
            return 1
    finally:
        shutil.rmtree(allowed.parent, ignore_errors=True)
    env = ssh_env()
    if args.ref == "refs/heads/main":
        parents = git(repo, "rev-list", "--parents", "-n", "1", args.sha).stdout.split()
        if len(parents) < 2:
            return die("commit has no parent")
        remote = git(repo, "ls-remote", "--refs", ORIGIN_SSH, "refs/heads/main", env=env, timeout=120)
        if remote.returncode != 0:
            return die(f"ls-remote failed: {remote.stderr.strip()}")
        remote_sha = remote.stdout.split()[0] if remote.stdout.strip() else ""
        if remote_sha != parents[1]:
            print(f"rejected: remote main moved ({remote_sha[:12]} != parent {parents[1][:12]})",
                  file=sys.stderr)
            return 1
    proc = git(repo, "push", "--no-verify", ORIGIN_SSH, f"{args.sha}:{args.ref}", env=env, timeout=900)
    if proc.stdout.strip():
        print(proc.stdout.strip())
    if proc.stderr.strip():
        print(proc.stderr.strip(), file=sys.stderr)
    return proc.returncode


def op_sign_tag(args: argparse.Namespace) -> int:
    repo = check_repo(args.repo)
    if repo is None:
        return die(f"repo must be {FIXED_REPO}")
    if not PROMOTED_RE.match(args.name) or ".." in args.name:
        return die("bad promoted tag name")
    if not SHA_RE.match(args.sha):
        return die("bad sha")
    keyerr = check_keys()
    if keyerr:
        return die(keyerr)
    allowed = write_allowed()
    try:
        if git(repo, "cat-file", "-e", f"{args.sha}^{{commit}}").returncode != 0:
            return die("commit object missing")
        if not verify_signed(repo, args.sha, allowed):
            return 1
        env = ssh_env()
        fetch = git(repo, "fetch", "-q", "--no-tags", ORIGIN_SSH, "refs/heads/main", env=env, timeout=180)
        if fetch.returncode != 0:
            return die(f"fetch origin main failed: {fetch.stderr.strip()}")
        anc = git(repo, "merge-base", "--is-ancestor", args.sha, "FETCH_HEAD", env=env, timeout=60)
        if anc.returncode != 0:
            return die("promotion sha is not on origin/main")
        if git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{args.name}").returncode == 0:
            return die(f"local tag {args.name} already exists")
        tproc = git(
            repo, "-c", "gpg.format=ssh", "-c", f"user.signingkey={SIGNING_KEY}",
            "-c", f"user.name={COMMIT_NAME}", "-c", f"user.email={COMMIT_EMAIL}",
            "tag", "-s", "-a", args.name, "-m", f"upstream sync promoted {args.name}", args.sha,
            timeout=120,
        )
        if tproc.returncode != 0:
            return die(f"tag signing failed: {tproc.stderr.strip()}")
        vproc = git(repo, "-c", f"gpg.ssh.allowedSignersFile={allowed}", "verify-tag", args.name, timeout=60)
        if vproc.returncode != 0:
            return die(f"tag verification failed: {vproc.stderr.strip()}")
        pproc = git(repo, "push", "--no-verify", ORIGIN_SSH, f"refs/tags/{args.name}", env=env, timeout=180)
        if pproc.returncode != 0:
            print(pproc.stderr.strip(), file=sys.stderr)
            return pproc.returncode
        remote = git(repo, "ls-remote", ORIGIN_SSH, f"refs/tags/{args.name}^{{}}", env=env, timeout=120)
        remote_sha = remote.stdout.split()[0] if remote.stdout.strip() else ""
        if remote_sha != args.sha:
            return die(f"remote tag peeled to {remote_sha[:12]}, expected {args.sha[:12]}", 1)
        print(f"promoted {args.name} -> {args.sha}")
        return 0
    finally:
        shutil.rmtree(allowed.parent, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="upstream-sync root landing helper")
    sub = parser.add_subparsers(dest="op", required=True)
    sc = sub.add_parser("sign-commit")
    sc.add_argument("--repo", required=True)
    sc.add_argument("--source", required=True)
    sc.add_argument("--base", required=True)
    sc.add_argument("--tag", required=True)
    sc.add_argument("--tag-sha", required=True)
    sc.set_defaults(func=op_sign_commit)
    pu = sub.add_parser("push")
    pu.add_argument("--repo", required=True)
    pu.add_argument("--sha", required=True)
    pu.add_argument("--ref", required=True)
    pu.set_defaults(func=op_push)
    st = sub.add_parser("sign-tag")
    st.add_argument("--repo", required=True)
    st.add_argument("--name", required=True)
    st.add_argument("--sha", required=True)
    st.set_defaults(func=op_sign_tag)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
