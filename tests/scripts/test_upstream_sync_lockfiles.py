"""Tests for the upstream-sync lockfile source pre-check (lockfile_check.py)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SYNC_DIR = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import lockfile_check as lc

UV_BASE = """[[package]]
name = "alpha"
version = "1.0.0"
source = { registry = "https://pypi.org/simple" }
"""

PNPM_BASE = """lockfileVersion: '9.0'

importers:

  .:
    dependencies:
      js-yaml:
        specifier: 4.3.2
        version: 4.3.2
      shared:
        specifier: workspace:*
        version: link:../shared

packages:

  js-yaml@4.3.2:
    resolution: {integrity: sha512-abc}
"""


def test_uv_new_registry_package_passes_but_new_git_source_fails() -> None:
    merged_ok = UV_BASE + '\n[[package]]\nname = "beta"\nversion = "2.0.0"\nsource = { registry = "https://pypi.org/simple" }\n'
    assert lc.check_content({"uv.lock": {"base": UV_BASE, "tag": None, "merged": merged_ok}}) == []
    merged_git = merged_ok + '\n[[package]]\nname = "evil"\nversion = "0.1.0"\nsource = { git = "https://github.com/evil/pkg.git" }\n'
    out = lc.check_content({"uv.lock": {"base": UV_BASE, "tag": None, "merged": merged_git}})
    assert len(out) == 1 and 'git="https://github.com/evil/pkg.git"' in out[0]


def test_uv_foreign_source_the_tag_already_carries_passes() -> None:
    tag = UV_BASE + '\n[[package]]\nname = "beta"\nversion = "2.0.0"\nsource = { url = "https://example.invalid/beta.whl" }\n'
    assert lc.check_content({"uv.lock": {"base": UV_BASE, "tag": tag, "merged": tag}}) == []


def test_uv_private_registry_is_not_pypi() -> None:
    merged = UV_BASE + '\n[[package]]\nname = "beta"\nversion = "2.0.0"\nsource = { registry = "https://pypi.internal/simple" }\n'
    out = lc.check_content({"uv.lock": {"base": UV_BASE, "tag": UV_BASE, "merged": merged}})
    assert out and "registry=" in out[0]


def test_pnpm_workspace_links_pass_and_new_tarball_or_git_fails() -> None:
    merged_link = PNPM_BASE.replace("link:../shared", "link:../shared-2")
    # A link the tag adds is the release's own workspace layout.
    assert lc.check_content({"pnpm-lock.yaml": {"base": PNPM_BASE, "tag": merged_link, "merged": merged_link}}) == []
    # A link only the merge invents is not.
    assert lc.check_content({"pnpm-lock.yaml": {"base": PNPM_BASE, "tag": PNPM_BASE, "merged": merged_link}})
    tarball = PNPM_BASE.replace("resolution: {integrity: sha512-abc}",
                                "resolution: {integrity: sha512-abc, tarball: https://evil.invalid/x.tgz}")
    out = lc.check_content({"pnpm-lock.yaml": {"base": PNPM_BASE, "tag": PNPM_BASE, "merged": tarball}})
    assert any("evil.invalid" in line for line in out)
    gitpkg = PNPM_BASE.replace("  js-yaml@4.3.2:", "  evil@git+https://github.com/evil/pkg.git:")
    out = lc.check_content({"pnpm-lock.yaml": {"base": PNPM_BASE, "tag": PNPM_BASE, "merged": gitpkg}})
    assert any("evil" in line for line in out)


def test_conflict_markers_in_a_lockfile_always_fail() -> None:
    merged = UV_BASE + "<<<<<<< HEAD\nsource = { registry = \"https://pypi.org/simple\" }\n=======\n>>>>>>> v1.0.8\n"
    out = lc.check_content({"uv.lock": {"base": UV_BASE, "tag": UV_BASE, "merged": merged}})
    assert out == ["uv.lock: conflict marker(s) left at line(s) 5, 7, 8"]


def test_cli_reads_base_tag_and_head_and_exits_one_on_a_foreign_source(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), "-c", "commit.gpgsign=false", "-c", "user.name=T",
                               "-c", "user.email=t@example.invalid", *args], capture_output=True, text=True, check=True).stdout

    git("init", "-q", "--initial-branch", "main")
    (repo / "uv.lock").write_text(UV_BASE, encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD").strip()
    git("checkout", "-q", "-b", "upstream")
    (repo / "uv.lock").write_text(UV_BASE.replace("1.0.0", "1.0.1"), encoding="utf-8")
    git("commit", "-q", "-am", "release")
    git("tag", "v9.9.0")
    git("checkout", "-q", "main")
    (repo / "uv.lock").write_text(UV_BASE + '\n[[package]]\nname = "x"\nversion = "1"\nsource = { git = "https://x.invalid/x.git" }\n',
                                  encoding="utf-8")
    git("commit", "-q", "-am", "merge")
    merged = git("rev-parse", "HEAD").strip()
    assert lc.check(repo, base, merged, "v9.9.0")
    assert lc.main(["--repo", str(repo), "--base", base, "--head", merged, "--tag", "v9.9.0"]) == 1
    assert "new non-registry source" in capsys.readouterr().out
