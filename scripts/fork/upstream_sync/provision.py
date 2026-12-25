#!/usr/bin/env python3
"""Dependency provisioning for an upstream release merge (pinned, stdlib only).

A release that changes dependency inputs needs its own environment: running the merged tree on
the pre-merge test environment hides exactly the failures the merge introduces, and the gate
cannot install inside its no-network sandbox. Everything here runs against a *checkout* inside
bwrap with an empty home, the checkout writable, the checkout's ``~/.hermes/installs/<key>``
writable and ``~/.hermes/tools`` bound (the pinned node/pnpm/uv/python tools), and no home
secrets, no ``~/.ssh`` and no tokens in the environment.

- ``provision_testenv``: ``setup-hermes.sh --runtime-only --test-environment`` (networked) for a
  merged checkout, then read ``__HERMES_TEST_PYTHON`` from ``pm.environments --format sh``.
- ``provision_pnpm``: ``pnpm fetch`` (networked) then ``pnpm install --offline --frozen-lockfile
  --ignore-scripts`` (no network) so the desktop typecheck sees the merged dependency set.
- ``regenerate_lockfile`` / ``reconcile_lockfile``: never hand-merge a lockfile; regenerate it
  with ``pnpm install --lockfile-only`` / ``uv lock`` and re-check.
- ``gc_installs``: keep the base env (not registered here), the newest candidate and the last
  landed candidate; delete older candidate install state directories this module created.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCKFILES = ("uv.lock", "pnpm-lock.yaml")
PYTHON_DEP_PATHS = ("uv.lock", "pyproject.toml", "setup.py")
PYTHON_DEP_PREFIXES = ("pm/",)
NODE_DEP_PATHS = ("pnpm-lock.yaml", "pnpm-workspace.yaml", "package.json")

BASE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def _home(home: Path | None = None) -> Path:
    return Path(home) if home is not None else Path(os.environ.get("HOME", str(Path.home())))


def _tools(home: Path) -> Path:
    return home / ".hermes" / "tools"


def install_key(checkout: Path) -> str:
    return hashlib.sha256(str(Path(checkout).resolve()).encode("utf-8")).hexdigest()[:16]


def install_dir(checkout: Path, home: Path | None = None) -> Path:
    return _home(home) / ".hermes" / "installs" / install_key(checkout)


def pnpm_store(home: Path | None = None) -> Path:
    return _tools(_home(home)) / "pnpm-store"


def pnpm_state(home: Path | None = None) -> Path:
    return _tools(_home(home)) / "pnpm-state"


def pnpm_cache(home: Path | None = None) -> Path:
    """Per-pnpm metadata cache; ``--offline`` policy checks need it populated by ``pnpm fetch``."""
    return _tools(_home(home)) / "pnpm-cache"


def python_deps_changed(changed: frozenset[str] | set[str]) -> bool:
    """True when the merge changes anything the Python test environment is built from."""
    return any(p in PYTHON_DEP_PATHS or p.startswith(PYTHON_DEP_PREFIXES) for p in changed)


def node_deps_changed(changed: frozenset[str] | set[str]) -> bool:
    """True when the merge changes pnpm workspace manifests or the lockfile."""
    return any(p in NODE_DEP_PATHS or p.endswith("/package.json") for p in changed)


def _pins(checkout: Path, home: Path) -> dict[str, str]:
    try:
        data = json.loads((Path(checkout) / "pm" / "lock.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, dict):
        return {}
    out: dict[str, str] = {}
    for name in ("node", "pnpm", "uv", "python"):
        entry = packages.get(name)
        if isinstance(entry, dict) and isinstance(entry.get("version"), str):
            out[name] = entry["version"]
    return out


def _tool_dir(home: Path, kind: str, version: str) -> Path | None:
    """The pinned tool directory in the pm tool store, if staged."""
    if not version:
        return None
    for pattern in (f"{kind}-{version}-linux-x64", f"{kind}-{version}-*"):
        for candidate in sorted((_tools(home)).glob(pattern)):
            if candidate.is_dir():
                return candidate
    return None


def resolve_pnpm(checkout: Path, home: Path | None = None) -> Path | None:
    home = _home(home)
    version = _pins(checkout, home).get("pnpm", "")
    tool = _tool_dir(home, "pnpm", version)
    if tool is not None and (tool / "pnpm").is_file():
        return tool / "pnpm"
    found = shutil.which("pnpm")
    return Path(found) if found else None


def resolve_uv(checkout: Path, home: Path | None = None) -> Path | None:
    home = _home(home)
    version = _pins(checkout, home).get("uv", "")
    tool = _tool_dir(home, "uv", version)
    if tool is not None and (tool / "uv").is_file():
        return tool / "uv"
    found = shutil.which("uv")
    return Path(found) if found else None


def resolve_bootstrap_python(checkout: Path, home: Path | None = None) -> Path | None:
    home = _home(home)
    for rel in (".venv/bin/python", "venv/bin/python"):
        candidate = Path(checkout) / rel
        if candidate.is_file():
            return candidate
    version = _pins(checkout, home).get("python", "")
    tool = _tool_dir(home, "python", version) if version else None
    if tool is not None:
        for rel in ("bin/python3", "bin/python"):
            if (tool / rel).is_file():
                return tool / rel
    for candidate in sorted(_tools(home).glob("python-*/bin/python3")):
        if candidate.is_file():
            return candidate
    return None


def js_tool_dirs(checkout: Path, home: Path | None = None) -> list[str]:
    """PATH entries for the pinned node and pnpm, in front of the caller's PATH."""
    home = _home(home)
    pins = _pins(checkout, home)
    dirs: list[str] = []
    node = _tool_dir(home, "node", pins.get("node", ""))
    if node is not None and (node / "bin").is_dir():
        dirs.append(str(node / "bin"))
    pnpm = _tool_dir(home, "pnpm", pins.get("pnpm", ""))
    if pnpm is not None and (pnpm / "pnpm").is_file():
        dirs.append(str(pnpm))
    return dirs


def tool_path_dirs(checkout: Path, home: Path | None = None) -> list[str]:
    """PATH entries for the pinned node/pnpm and the tool store, in front of ``BASE_PATH``."""
    home = _home(home)
    dirs = js_tool_dirs(checkout, home)
    tools = _tools(home)
    if tools.is_dir():
        for entry in sorted(tools.iterdir()):
            if entry.is_dir() and (entry / "bin").is_dir() and str(entry / "bin") not in dirs:
                dirs.append(str(entry / "bin"))
    return dirs


def sandbox_path(checkout: Path, home: Path | None = None) -> str:
    return ":".join([*tool_path_dirs(checkout, home), BASE_PATH])


def sandbox_argv(argv: list[str], *, checkout: Path, home: Path | None = None, network: bool = True,
                 tools_rw: bool = False, env_extra: dict[str, str] | None = None,
                 extra_installs: list[Path] | None = None) -> list[str] | None:
    """bwrap wrapper for a merged-checkout command.

    Empty home (a tmpfs), the checkout rw, its ``installs/<key>`` rw, ``~/.hermes/tools`` bound
    (rw for installs, ro otherwise), no ``~/.ssh`` and no secrets: the environment is rebuilt from
    a fixed allow-list, never copied from the caller.
    """
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return None
    home = _home(home)
    checkout = Path(checkout).resolve()
    install = install_dir(checkout, home)
    install.mkdir(parents=True, exist_ok=True)
    args = [bwrap, "--die-with-parent", "--unshare-pid"]
    if not network:
        args.append("--unshare-net")
    args += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
             "--tmpfs", "/tmp", "--tmpfs", str(home)]  # no-tmp: ok — bwrap mount path literal
    seen_dirs: set[str] = set()
    args_dirs: list[str] = []
    # Collect dirs first so the same path is never created twice.
    wanted: list[Path] = [home / ".hermes", home / ".hermes" / "installs"]
    for target in [checkout, *[p for p in (extra_installs or []) if p is not None]]:
        wanted.extend(p for p in target.parents if p != home and p.is_relative_to(home))
        wanted.append(target)
    for path in sorted(wanted, key=lambda p: len(p.parts)):
        if path != home and path.is_relative_to(home):
            cur = home
            for part in path.relative_to(home).parts:
                cur = cur / part
                if str(cur) not in seen_dirs:
                    seen_dirs.add(str(cur))
                    args_dirs += ["--dir", str(cur)]
    args += args_dirs
    args += ["--bind", str(checkout), str(checkout)]
    args += ["--bind", str(install), str(install)]
    for path in extra_installs or []:
        if path is not None and Path(path).is_dir() and Path(path) != install:
            args += ["--ro-bind", str(Path(path)), str(Path(path))]
    mode = "--bind" if tools_rw else "--ro-bind"
    # pm (upstream v1.1.1) builds test environments in a pool shared by every checkout, beside the
    # per-checkout state. Unbound, the environment lands on the sandbox's tmpfs and is thrown away.
    pool = install.parent / "test-environments"
    pool.mkdir(exist_ok=True)
    args += [mode, str(pool), str(pool)]
    tools = _tools(home)
    if tools.is_dir():
        args += [mode, str(tools), str(tools)]
    env = {
        "PATH": sandbox_path(checkout, home),
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": "/tmp",  # no-tmp: ok — inside the sandbox /tmp is a private tmpfs
        "TERM": "dumb",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "UV_PYTHON_INSTALL_DIR": str(tools / "uv-python"),
        "UV_CACHE_DIR": str(tools / "uv-cache"),
    }
    env.update(env_extra or {})
    args += ["--clearenv"]
    for key, value in env.items():
        args += ["--setenv", key, value]
    return args + ["--", *argv]


def _tail(text: str, limit: int = 400) -> str:
    return text.strip()[-limit:]


def run_sandbox(argv: list[str], *, checkout: Path, network: bool = True, timeout: float = 900.0,
                tools_rw: bool = False, home: Path | None = None,
                env_extra: dict[str, str] | None = None,
                extra_installs: list[Path] | None = None) -> tuple[int, str, str]:
    wrapped = sandbox_argv(argv, checkout=checkout, home=home, network=network, tools_rw=tools_rw,
                           env_extra=env_extra, extra_installs=extra_installs)
    if wrapped is None:
        return 127, "", "bwrap not available"
    try:
        proc = subprocess.run(  # health: allow HX006 -- explicit timeout bounds the child
            wrapped, cwd=str(Path(checkout).resolve()), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout, check=False, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout:.0f}s"
    except OSError as exc:
        return 126, "", f"could not start: {exc}"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def parse_shell_exports(text: str) -> dict[str, str]:
    """Parse ``export NAME=...`` lines printed by ``pm.environments --format sh``."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("export ") or "=" not in line:
            continue
        name, _, raw = line[len("export "):].partition("=")
        name = name.strip()
        raw = raw.strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            raw = raw[1:-1].replace(f"\\{raw[0]}", raw[0]).replace("\\\\", "\\")
        if name:
            out[name] = raw
    return out


def read_environment(checkout: Path, home: Path | None = None, timeout: float = 120.0) -> dict[str, str]:
    """Run ``python -m pm.environments --format sh`` in the checkout and return its exports."""
    home = _home(home)
    bootstrap = resolve_bootstrap_python(checkout, home)
    if bootstrap is None:
        return {}
    env = {
        "PATH": sandbox_path(checkout, home),
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONHOME": "",
        "PYTHONPATH": str(Path(checkout).resolve()),
        "UV_NO_CONFIG": "1",
    }
    try:
        proc = subprocess.run(  # health: allow HX006 -- explicit timeout bounds the child
            [str(bootstrap), "-m", "pm.environments", "--format", "sh"], cwd=str(Path(checkout).resolve()),
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    return parse_shell_exports(proc.stdout or "")


def _registry_path(state_dir: Path) -> Path:
    return Path(state_dir) / "provisioned.json"


def load_provisioned(state_dir: Path) -> list[dict]:
    try:
        data = json.loads(_registry_path(state_dir).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    return [entry for entry in data if isinstance(entry, dict) and isinstance(entry.get("key"), str)] if isinstance(data, list) else []


def register_provisioned(state_dir: Path, *, key: str, checkout: str, tag: str = "") -> None:
    path = _registry_path(state_dir)
    entries = [e for e in load_provisioned(state_dir) if e.get("key") != key]
    entries.append({"key": key, "checkout": checkout, "tag": tag,
                    "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(entries, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def provision_testenv(checkout: Path, *, home: Path | None = None, tag: str = "",
                      state_dir: Path | None = None, timeout: float = 900.0) -> dict:
    """Install the merged checkout's test environment in the networked sandbox; return its python."""
    home = _home(home)
    checkout = Path(checkout).resolve()
    script = checkout / "setup-hermes.sh"
    if not script.is_file():
        return {"ok": False, "error": f"setup-hermes.sh missing in {checkout}"}
    rc, out, err = run_sandbox(
        ["bash", str(script), "--runtime-only", "--test-environment"],
        checkout=checkout, network=True, timeout=timeout, tools_rw=True, home=home,
    )
    if rc != 0:
        return {"ok": False, "error": f"setup-hermes.sh exited {rc}: {_tail(out + err)}"}
    info = read_environment(checkout, home=home)
    py = info.get("__HERMES_TEST_PYTHON", "")
    if not py or not Path(py).is_file():
        return {"ok": False, "error": f"setup-hermes.sh produced no __HERMES_TEST_PYTHON ({py!r})"}
    try:
        probe = subprocess.run(  # health: allow HX006 -- explicit timeout bounds the child
            [py, "-c", "import pytest"], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": f"test interpreter probe failed: {exc}"}
    if probe.returncode != 0:
        return {"ok": False, "error": f"test interpreter {py} has no pytest"}
    key = install_key(checkout)
    if state_dir is not None:
        register_provisioned(state_dir, key=key, checkout=str(checkout), tag=tag)
    return {"ok": True, "test_python": py, "install_dir": str(install_dir(checkout, home)), "key": key,
            "activated": info.get("__HERMES_ACTIVATED", "")}


def provision_pnpm(checkout: Path, *, home: Path | None = None, timeout: float = 900.0) -> dict:
    """Fetch the merged lockfile's packages (networked), then install them offline into node_modules."""
    home = _home(home)
    checkout = Path(checkout).resolve()
    pnpm = resolve_pnpm(checkout, home)
    if pnpm is None:
        return {"ok": False, "error": "pnpm not found (pinned pm/lock.json version or PATH)"}
    store, state = str(pnpm_store(home)), str(pnpm_state(home))
    env = {"XDG_CACHE_HOME": str(pnpm_cache(home))}
    rc, out, err = run_sandbox(
        [str(pnpm), "fetch", "--store-dir", store, "--state-dir", state],
        checkout=checkout, network=True, timeout=timeout, tools_rw=True, home=home, env_extra=env,
    )
    if rc != 0:
        return {"ok": False, "error": f"pnpm fetch exited {rc}: {_tail(out + err)}"}
    rc, out, err = run_sandbox(
        [str(pnpm), "install", "--offline", "--frozen-lockfile", "--ignore-scripts", "--frozen-store",
         "--store-dir", store, "--state-dir", state],
        checkout=checkout, network=False, timeout=timeout, tools_rw=True, home=home, env_extra=env,
    )
    if rc != 0:
        return {"ok": False, "error": f"pnpm install --offline exited {rc}: {_tail(out + err)}"}
    return {"ok": True}


def regenerate_lockfile(checkout: Path, name: str, *, home: Path | None = None,
                        timeout: float = 600.0) -> tuple[bool, str]:
    """Regenerate one lockfile from the merged manifests inside the networked sandbox."""
    home = _home(home)
    checkout = Path(checkout).resolve()
    if name == "pnpm-lock.yaml":
        pnpm = resolve_pnpm(checkout, home)
        if pnpm is None:
            return False, "pnpm not found"
        rc, out, err = run_sandbox(
            [str(pnpm), "install", "--lockfile-only", "--ignore-scripts", "--store-dir", str(pnpm_store(home)),
             "--state-dir", str(pnpm_state(home))],
            checkout=checkout, network=True, timeout=timeout, tools_rw=True, home=home,
            env_extra={"XDG_CACHE_HOME": str(pnpm_cache(home))},
        )
        if rc != 0:
            return False, f"pnpm install --lockfile-only exited {rc}: {_tail(out + err)}"
    elif name == "uv.lock":
        uv = resolve_uv(checkout, home)
        if uv is None:
            return False, "uv not found"
        rc, out, err = run_sandbox([str(uv), "lock"], checkout=checkout, network=True,
                                   timeout=timeout, tools_rw=True, home=home)
        if rc != 0:
            return False, f"uv lock exited {rc}: {_tail(out + err)}"
    else:
        return False, f"no generator for {name}"
    path = checkout / name
    if not path.is_file():
        return False, f"{name} missing after regeneration"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return False, f"{name} unreadable after regeneration: {exc}"
    if any(line.startswith(("<<<<<<< ", "=======", ">>>>>>> ")) for line in text.splitlines()):
        return False, f"{name} still has conflict markers after regeneration"
    return True, f"{name} regenerated"


def check_lockfile(checkout: Path, name: str, *, home: Path | None = None,
                   timeout: float = 300.0) -> tuple[bool, str]:
    """True when the lockfile is up to date with the checkout's manifests (no rewrite)."""
    home = _home(home)
    checkout = Path(checkout).resolve()
    path = checkout / name
    if not path.is_file():
        return True, f"{name} absent"
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    if name == "pnpm-lock.yaml":
        pnpm = resolve_pnpm(checkout, home)
        if pnpm is None:
            return False, "pnpm not found"
        rc, out, err = run_sandbox(
            [str(pnpm), "install", "--lockfile-only", "--frozen-lockfile", "--ignore-scripts",
             "--store-dir", str(pnpm_store(home)), "--state-dir", str(pnpm_state(home))],
            checkout=checkout, network=True, timeout=timeout, tools_rw=True, home=home,
            env_extra={"XDG_CACHE_HOME": str(pnpm_cache(home))},
        )
    elif name == "uv.lock":
        uv = resolve_uv(checkout, home)
        if uv is None:
            return False, "uv not found"
        rc, out, err = run_sandbox([str(uv), "lock", "--check"], checkout=checkout, network=True,
                                   timeout=timeout, tools_rw=True, home=home)
    else:
        return False, f"no checker for {name}"
    if rc != 0:
        return False, f"{name} is not up to date: {_tail(out + err)}"
    if hashlib.sha256(path.read_bytes()).hexdigest() != before:
        return False, f"{name} changed while being checked"
    return True, f"{name} up to date"


def reconcile_lockfile(repo: Path, name: str, tag: str, *, conflicted: bool,
                       home: Path | None = None) -> tuple[bool, str]:
    """Make a merged (or conflicted) lockfile consistent without hand-merging it.

    A conflicted lockfile is seeded with the upstream tag's copy and regenerated against the
    merged manifests; an unconflicted one is checked and regenerated only when it is out of date.
    Git can merge two lockfiles without a conflict and leave dangling entries the generator refuses
    to read, so an unconflicted one that cannot be regenerated in place is seeded from the tag too.
    """
    repo = Path(repo).resolve()
    path = repo / name
    if conflicted and tag:
        proc = subprocess.run(  # health: allow HX006 -- explicit timeout bounds the child
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), "show", f"refs/tags/{tag}:{name}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0:
            return False, f"cannot read {name} from tag {tag}: {_tail(proc.stderr)}"
        path.write_text(proc.stdout, encoding="utf-8")
    elif not conflicted:
        ok, detail = check_lockfile(repo, name, home=home)
        if ok:
            return True, detail
    ok, detail = regenerate_lockfile(repo, name, home=home)
    if not ok:
        if tag and not conflicted:
            return reconcile_lockfile(repo, name, tag, conflicted=True, home=home)
        return False, detail
    check_ok, check_detail = check_lockfile(repo, name, home=home)
    if not check_ok:
        return False, f"regenerated {name} still inconsistent: {check_detail}"
    return True, detail


def gc_installs(state_dir: Path, *, home: Path | None = None, keep: list[str] | None = None,
                keep_recent: int = 2) -> list[str]:
    """Delete older candidate install state dirs this module created.

    Base is the staging checkout's own environment (never registered here) and the live
    checkout's environment is never touched: only registered candidate keys are candidates, and a
    directory is removed only when its recorded checkout lives under ``state_dir``.
    """
    home = _home(home)
    state_dir = Path(state_dir).resolve()
    entries = load_provisioned(state_dir)
    ordered = sorted(entries, key=lambda e: str(e.get("at", "")), reverse=True)
    keep_keys = set(keep or []) | {str(e["key"]) for e in ordered[: max(0, keep_recent)]}
    removed: list[str] = []
    surviving: list[dict] = []
    for entry in ordered:
        key = str(entry["key"])
        if key in keep_keys:
            surviving.append(entry)
            continue
        directory = home / ".hermes" / "installs" / key
        try:
            owner = (directory / "inputs" / ".project-root").read_text(encoding="utf-8-sig").strip()
        except OSError:
            owner = ""
        safe = bool(owner) and Path(owner).resolve().is_relative_to(state_dir)
        if directory.is_dir() and safe:
            shutil.rmtree(directory, ignore_errors=True)
            removed.append(key)
            continue
        surviving.append(entry)  # unknown owner or already gone: drop nothing silently
    path = _registry_path(state_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(surviving, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return removed
