"""The browser-harness daemon must not outlive its usefulness under a LIVE owner.

``browser_harness.admin.ensure_daemon`` starts the daemon DETACHED (``start_new_session=True``) and the
daemon has no idle exit at all, because the next CLI call is supposed to reuse its warm CDP connection.
A long-lived gateway closed each Chromium session after ``browser.inactivity_timeout`` but never the
harness daemon attached to it, so every BU_NAME it ever used left one immortal daemon (holding a dead
CDP socket) for the life of the gateway — measured: four ``browser_harness.daemon`` at ppid=1, hours
idle, their spawning gateway still running.

These tests port the idle-stop half of the fork's ``tests/tools/test_browser_harness_orphans.py``
(harness-daemon lifecycle hardening, F2) onto v1.0.0. The ownership-record, orphan-sweep, claim-aware
exit and wedged-daemon halves of that file are RETIREd on this slice and are not ported.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

import tools.browser_use_cli as bu


# ── fixtures ───────────────────────────────────────────────────────────────────────────────────────
@pytest.fixture
def runtime(tmp_path):
    """A SHORT harness runtime dir: AF_UNIX ``sun_path`` is 104 bytes on macOS and pytest's tmp_path
    alone can exceed it, which would fail the bind for reasons that have nothing to do with the bug."""
    path = Path(tempfile.mkdtemp(dir="/tmp", prefix="hbi-"))  # no-tmp: ok — AF_UNIX sun_path budget
    (path / "runtime").mkdir()
    try:
        yield path / "runtime"
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _fake_supervisor(monkeypatch):
    """browser_exec attaches the vault supervisor to the resolved endpoint; the fake one is no browser."""
    from browser import supervisor as browser_supervisor

    class _Registry:
        def get_or_start(self, task_id, cdp_url, **kw):
            return None

        def get(self, task_id):
            return None

    monkeypatch.setattr(browser_supervisor, "SUPERVISOR_REGISTRY", _Registry())


@pytest.fixture
def harness_scripts(tmp_path):
    """The two players, each a real process: a daemon and the CLI's ``--reload``."""
    (tmp_path / "_fakepaths.py").write_text('''
import os
from pathlib import Path


def runtime_dir():
    """browser_harness.paths.runtime_dir() as browser_harness._ipc resolves it at import."""
    raw = os.environ.get("BH_RUNTIME_DIR") or os.environ.get("BH_TMP_DIR")
    if raw:
        return Path(raw).expanduser().resolve()
    home = os.environ.get("BH_HOME") or os.environ.get("BROWSER_HARNESS_HOME")
    if home:
        return Path(home).expanduser().resolve() / "runtime"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() / "browser-harness" if xdg else Path.home() / ".config" / "browser-harness"
    return base.resolve() / "runtime"


def stem():
    """browser_harness._ipc._runtime_stem(): bare "bu" when the runtime dir isolates one daemon."""
    name = os.environ.get("BU_NAME") or "default"
    if os.environ.get("BH_RUNTIME_DIR") and os.environ.get("BH_RUNTIME_DIR_SHARED") != "1":
        return "bu"
    return "bu-" + name


def endpoints():
    directory = runtime_dir()
    name = stem()
    return str(directory / (name + ".sock")), str(directory / (name + ".pid"))
''', encoding="utf-8")

    daemon = tmp_path / "fake_daemon.py"
    daemon.write_text('''
import json, os, socket, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakepaths import endpoints

sock_path, pid_path = endpoints()
os.makedirs(os.path.dirname(sock_path), exist_ok=True)
try:
    os.unlink(sock_path)
except FileNotFoundError:
    pass
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(sock_path)
server.listen(8)
with open(pid_path, "w") as fh:
    fh.write(str(os.getpid()))
while True:
    conn, _ = server.accept()
    try:
        data = b""
        while not data.endswith(b"\\n"):
            chunk = conn.recv(65536)
            if not chunk:
                break
            data += chunk
        try:
            request = json.loads(data or b"{}")
        except ValueError:
            request = {}
        if isinstance(request, dict) and request.get("meta") == "shutdown":
            conn.sendall(b'{"ok": true}\\n')
            conn.close()
            for path in (sock_path, pid_path):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            os._exit(0)
        conn.sendall(json.dumps({"pong": True, "pid": os.getpid()}).encode() + b"\\n")
    except OSError:
        pass
    finally:
        try:
            conn.close()
        except OSError:
            pass
''', encoding="utf-8")

    # browser_harness.admin.restart_daemon() == what `--reload` does: meta:shutdown over the socket,
    # wait for the process, then unlink the socket and pid file.
    cli = tmp_path / "fake_run.py"
    cli.write_text('''
import json, os, socket, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _fakepaths import endpoints

argv = sys.argv[1:]
if argv != ["--reload"]:
    sys.stdin.read()
    print("ran the task")
    sys.exit(0)

sock_path, pid_path = endpoints()

if os.path.exists(sock_path):
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(2.0)
        client.connect(sock_path)
        client.sendall(b'{"meta": "shutdown"}\\n')
        client.recv(65536)
        client.close()
    except OSError:
        pass
# The daemon unlinks its own endpoint on a clean shutdown; wait for that, then clean up after a wedged one.
for _ in range(200):
    if not os.path.exists(pid_path):
        break
    time.sleep(0.005)
for path in (sock_path, pid_path):
    try:
        os.unlink(path)
    except OSError:
        pass
print("daemon stopped — will restart fresh on next call")
''', encoding="utf-8")
    return {"daemon": daemon, "cli": cli, "dir": tmp_path}


def _identity(runtime: Path, name: str, tmp: Path):
    """``browser_harness_dirs.daemon_identity`` for a served-profile-style env (shared dirs)."""
    return [str(runtime), "1", str(tmp), "1", name]


def _start_daemon(scripts, runtime: Path, name: str):
    """A detached harness daemon for ``name`` under ``runtime``, plus its (socket, pid file) paths."""
    env = dict(os.environ, BH_RUNTIME_DIR=str(runtime), BH_RUNTIME_DIR_SHARED="1",
               BH_TMP_DIR=str(scripts["dir"]), BU_NAME=name)
    daemon = subprocess.Popen([sys.executable, str(scripts["daemon"])], env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, start_new_session=True)
    sock, pid_file = runtime / f"bu-{name}.sock", runtime / f"bu-{name}.pid"
    for _ in range(1000):
        if sock.exists() and pid_file.exists():
            break
        time.sleep(0.01)
    return daemon, sock, pid_file


def _drive_exec(monkeypatch, scripts, session: str, cdp: str = "http://127.0.0.1:9400"):
    """A browser_exec that runs a fake CLI instead of a real browser.

    The browser config is stubbed through ``_read_browser_cfg`` — browser_use_cli's own seam — and never
    by patching ``hermes_cli.config.read_raw_config``: a module imported for the first time inside that
    patch window would keep the stub forever and hand its default to every later test in this process.
    """
    monkeypatch.setattr(bu, "_find_cli", lambda: [sys.executable, str(scripts["cli"])])
    monkeypatch.setenv("BROWSER_CDP_URL", cdp)
    monkeypatch.setattr(bu, "_read_browser_cfg", lambda: {"backend": "browser-use"})
    result = bu.browser_exec("print('payload')", session=session)
    assert isinstance(result, str), f"browser_exec returned {type(result).__name__}, not JSON"
    return json.loads(result)


def _served_env(runtime: Path, scripts) -> dict:
    return {"BH_RUNTIME_DIR": str(runtime), "BH_RUNTIME_DIR_SHARED": "1",
            "BH_TMP_DIR": str(scripts["dir"]), "BH_TMP_DIR_SHARED": "1"}


@pytest.fixture
def janitor_armed(monkeypatch):
    """browser_exec arms the browser janitor; record it instead of starting a real thread."""
    started = []
    monkeypatch.setattr("browser.session_lifecycle.start_cleanup_thread", lambda: started.append(1))
    return started


def _free_dead_port() -> int:
    """A loopback port nothing listens on (bound, read, released)."""
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def _idle_driven(monkeypatch, name, cdp, last_used=0.0):
    identity = ("", "", "", "", name)
    monkeypatch.setattr(bu, "_driven_daemons", {identity: ""})
    monkeypatch.setattr(bu, "_daemon_cdp", {identity: cdp})
    monkeypatch.setattr(bu, "_daemon_last_used", {identity: last_used})
    monkeypatch.setattr(bu, "_daemon_calls_in_flight", {})
    stopped = []
    monkeypatch.setattr(bu, "_reload_daemons", lambda daemons: (stopped.extend(daemons), [])[1])
    return identity, stopped


# ── the leak under a live owner ───────────────────────────────────────────────────────────────────
def test_an_idle_daemon_is_stopped_by_the_ticker_while_its_owner_lives(runtime, harness_scripts,
                                                                       monkeypatch, janitor_armed):
    """The owner (this process) stays alive; the daemon it drove must not outlive the idle timeout."""
    scripts = harness_scripts
    monkeypatch.setattr(bu, "_driven_daemons", {})
    monkeypatch.setattr(bu, "_daemon_cdp", {})
    monkeypatch.setattr(bu, "_daemon_last_used", {})
    monkeypatch.setattr(bu, "_base_subprocess_env", lambda: _served_env(runtime, scripts))
    daemon, sock, pid_file = _start_daemon(scripts, runtime, "idle")  # what ensure_daemon() left running
    try:
        assert _drive_exec(monkeypatch, scripts, session="idle")["success"]
        assert janitor_armed, "browser_exec never armed the janitor that closes its Chromium session"
        assert bu._idle_stop_thread is not None and bu._idle_stop_thread.is_alive(), \
            "browser_exec never armed the idle-stop ticker that stops its harness daemon"
        identity = tuple(_identity(runtime, "idle", scripts["dir"]))
        assert identity in bu._driven_daemons

        bu.stop_idle_harness_daemons(60)  # a tick right after the call: still warm
        assert daemon.poll() is None, "a daemon that was just used was stopped"

        later = time.monotonic() + 24 * 3600  # the gateway lives on; nobody browses for a day
        monkeypatch.setattr(bu, "_monotonic", lambda: later)
        assert bu.stop_idle_harness_daemons(60) == [identity]

        daemon.wait(timeout=10)
        assert not sock.exists() and not pid_file.exists(), "the stopped daemon's endpoint was left behind"
        assert not bu._driven_daemons, "a stopped daemon is still tracked as driven"
    finally:
        if daemon.poll() is None:
            daemon.kill()
            daemon.wait(timeout=10)
            pytest.fail("the browser-harness daemon outlived its idle timeout under a live owner")


def test_a_daemon_mid_call_is_never_idle_stopped(runtime, harness_scripts, monkeypatch):
    """A browser_exec may run for up to 30 minutes; the sweep must not stop the daemon under it."""
    scripts = harness_scripts
    monkeypatch.setattr(bu, "_driven_daemons", {})
    identity = tuple(_identity(runtime, "busy", scripts["dir"]))
    monkeypatch.setattr(bu, "_reload_daemons", lambda daemons: pytest.fail(f"stopped a busy daemon: {daemons}"))
    with bu._track_daemon_call(identity, "home"):
        assert bu.stop_idle_harness_daemons(0, now=time.monotonic() + 24 * 3600) == []
    assert bu._driven_daemons == {identity: "home"}


# ── the idle gate is a DEAD Chrome, not a quiet agent ────────────────────────────────────────────
def test_a_daemon_whose_chrome_is_still_live_is_never_idle_stopped(runtime, harness_scripts, monkeypatch,
                                                                   janitor_armed):
    """An agent pausing for a long model turn is not done browsing: while the daemon's Chrome still listens,
    no amount of idle time stops it."""
    scripts = harness_scripts
    monkeypatch.setattr(bu, "_driven_daemons", {})
    monkeypatch.setattr(bu, "_daemon_cdp", {})
    monkeypatch.setattr(bu, "_daemon_last_used", {})
    monkeypatch.setattr(bu, "_base_subprocess_env", lambda: _served_env(runtime, scripts))
    chrome = socket.socket()  # the live Chrome's CDP port
    chrome.bind(("127.0.0.1", 0))
    chrome.listen(8)
    cdp = f"http://127.0.0.1:{chrome.getsockname()[1]}"
    daemon, sock, _pid_file = _start_daemon(scripts, runtime, "thinking")
    try:
        assert _drive_exec(monkeypatch, scripts, session="thinking", cdp=cdp)["success"]
        assert cdp in bu._daemon_cdp.values(), "the daemon's Chrome endpoint was not tracked"
        later = time.monotonic() + 6 * 3600  # far past idle_s, still under the 12 h live-Chrome ceiling
        monkeypatch.setattr(bu, "_monotonic", lambda: later)
        assert bu.stop_idle_harness_daemons(60) == []
        assert daemon.poll() is None, "a daemon whose Chrome is still live was stopped for being idle"
        assert sock.exists() and bu._driven_daemons, "a live-Chrome daemon stopped being tracked"
    finally:
        chrome.close()
        if daemon.poll() is None:
            daemon.kill()
        daemon.wait(timeout=10)


def test_a_daemon_whose_chrome_died_is_stopped_once_past_idle(runtime, harness_scripts, monkeypatch,
                                                              janitor_armed):
    """The measured leak: the daemon outlives its Chrome (CDP port dead). Past ``idle_s`` it is stopped;
    before ``idle_s`` it is not (no churn around a Chrome restart)."""
    scripts = harness_scripts
    monkeypatch.setattr(bu, "_driven_daemons", {})
    monkeypatch.setattr(bu, "_daemon_cdp", {})
    monkeypatch.setattr(bu, "_daemon_last_used", {})
    monkeypatch.setattr(bu, "_base_subprocess_env", lambda: _served_env(runtime, scripts))
    cdp = f"http://127.0.0.1:{_free_dead_port()}"
    daemon, sock, pid_file = _start_daemon(scripts, runtime, "orphaned-chrome")
    try:
        assert _drive_exec(monkeypatch, scripts, session="orphaned-chrome", cdp=cdp)["success"]
        assert bu._cdp_endpoint_alive(cdp) is False
        bu.stop_idle_harness_daemons(60)  # a tick right after the call: inside the churn floor
        assert daemon.poll() is None, "stopped before idle_s: a Chrome restart would churn the daemon"

        later = time.monotonic() + 24 * 3600
        monkeypatch.setattr(bu, "_monotonic", lambda: later)
        bu.stop_idle_harness_daemons(60)
        daemon.wait(timeout=10)
        assert not sock.exists() and not pid_file.exists()
        assert not bu._driven_daemons and not bu._daemon_cdp
    finally:
        if daemon.poll() is None:
            daemon.kill()
            daemon.wait(timeout=10)
            pytest.fail("a daemon whose Chrome died outlived idle_s")


def test_a_cdp_connect_timeout_is_unknown_and_never_stops_a_daemon(monkeypatch):
    """A loaded machine answers a CDP connect slowly: a TIMEOUT is not a dead Chrome."""
    import socket as _socket
    identity, stopped = _idle_driven(monkeypatch, "slow-chrome", "http://127.0.0.1:9222")

    def timeout(*_a, **_k):
        raise TimeoutError("timed out")
    monkeypatch.setattr(_socket, "create_connection", timeout)
    assert bu._cdp_endpoint_alive("http://127.0.0.1:9222") is None
    assert bu.stop_idle_harness_daemons(60, now=3600.0) == []
    assert stopped == [] and identity in bu._driven_daemons

    def other(*_a, **_k):
        raise OSError(65, "No route to host")  # any non-refused OSError: unknown as well
    monkeypatch.setattr(_socket, "create_connection", other)
    assert bu._cdp_endpoint_alive("http://127.0.0.1:9222") is None
    assert bu.stop_idle_harness_daemons(60, now=3600.0) == [] and stopped == []


def test_a_refused_cdp_connect_is_dead_and_stops_the_daemon_past_idle(monkeypatch):
    import socket as _socket
    identity, stopped = _idle_driven(monkeypatch, "gone-chrome", "http://127.0.0.1:9222")

    def refused(*_a, **_k):
        raise ConnectionRefusedError(61, "Connection refused")
    monkeypatch.setattr(_socket, "create_connection", refused)
    assert bu._cdp_endpoint_alive("http://127.0.0.1:9222") is False
    assert bu.stop_idle_harness_daemons(60, now=30.0) == [], "stopped before idle_s"
    assert bu.stop_idle_harness_daemons(60, now=3600.0) == [identity]
    assert stopped == [identity]


def test_a_live_chrome_daemon_is_kept_past_idle_but_stopped_past_the_12h_ceiling(monkeypatch):
    """Alive Chrome: idle_s never stops the daemon, the long ceiling does (the daemon only, not Chrome)."""
    chrome = socket.socket()
    chrome.bind(("127.0.0.1", 0))
    chrome.listen(8)
    try:
        cdp = f"http://127.0.0.1:{chrome.getsockname()[1]}"
        identity, stopped = _idle_driven(monkeypatch, "live-chrome", cdp)
        assert bu._harness_daemon_max_idle_s() == 43200.0
        assert bu._cdp_endpoint_alive(cdp) is True
        assert bu.stop_idle_harness_daemons(60, now=11 * 3600.0) == [], "a live-Chrome daemon stopped early"
        assert stopped == []
        assert bu.stop_idle_harness_daemons(60, now=12 * 3600.0 + 1) == [identity]
        assert stopped == [identity]
        chrome.getsockname()  # Chrome's listener is untouched
    finally:
        chrome.close()


def test_the_live_chrome_ceiling_is_configurable_and_can_be_disabled(monkeypatch):
    chrome = socket.socket()
    chrome.bind(("127.0.0.1", 0))
    chrome.listen(8)
    try:
        cdp = f"http://127.0.0.1:{chrome.getsockname()[1]}"
        identity, stopped = _idle_driven(monkeypatch, "cfg-chrome", cdp)
        import hermes_cli.config as cfg
        monkeypatch.setattr(cfg, "read_raw_config_readonly",
                            lambda: {"browser": {"harness_daemon_max_idle_seconds": 0}})
        assert bu.stop_idle_harness_daemons(60, now=10 ** 7) == [] and stopped == []
        monkeypatch.setattr(cfg, "read_raw_config_readonly",
                            lambda: {"browser": {"harness_daemon_max_idle_seconds": 600}})
        assert bu.stop_idle_harness_daemons(60, now=601.0) == [identity]
    finally:
        chrome.close()
