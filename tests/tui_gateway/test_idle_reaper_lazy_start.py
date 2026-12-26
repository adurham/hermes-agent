"""The idle reaper starts on the first served session, never at import.

The messaging gateway imports ``tui_gateway.server`` for transcript helpers; an import-time
reaper swept leases against the TUI backend's session map (empty there) and reclaimed the
gateway's OWN live gateway:<platform> leases. The cure is to start the reaper from the four
places a backend first serves a session. The lease-source registry tests from the fork's
``test_foreign_process_lease_reclaim.py`` are not ported: the audit retires that registry in
favour of this lazy start (hermes_cli/active_sessions.py and the held-lease vouching units), so
only the lazy-start contract is meaningful on v1.0.0.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tui_gateway import server


def test_importing_the_server_module_starts_no_reaper_thread():
    """Import must not start a background reaper: the gateway imports this module for helpers."""
    # The module installs a stdout proxy, so the probe reports on the real stderr instead.
    probe = (
        "import sys, tui_gateway.server as s;"
        "sys.stderr.write('REAPER=%r\\n' % (getattr(s, '_idle_reaper_thread', 'missing'),))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=420,
        cwd=str(Path(__file__).resolve().parents[2]), check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    assert "REAPER=None" in done.stderr, (
        "importing tui_gateway.server must not start the idle reaper "
        f"(stderr tail: {done.stderr[-800:]!r})"
    )


def test_serving_the_first_session_starts_the_reaper(monkeypatch):
    """The backend still reaps: starting it moved from import to the first session record."""
    started: list[int] = []
    monkeypatch.setattr(server, "_ensure_idle_reaper_started", lambda: started.append(1))
    for name in ("_hydrate_session_cwd", "_register_session_cwd", "_wire_session_agent",
                 "_start_session_services", "_emit", "_schedule_mcp_late_refresh"):
        monkeypatch.setattr(server, name, lambda *a, **k: None)
    monkeypatch.setattr(server, "_load_show_reasoning", lambda: False)
    monkeypatch.setattr(server, "_load_tool_progress_mode", lambda: "all")
    monkeypatch.setattr(server, "_resolve_session_source", lambda source: source or "tui")
    monkeypatch.setattr(server, "current_transport", lambda: None)
    monkeypatch.setattr(server, "_stdio_transport", object(), raising=False)
    monkeypatch.setattr(server, "_transport_auth_user_id", lambda transport: None)
    monkeypatch.setattr(server, "_session_todo_state", lambda session: None)
    sid = "runtime-first-session"
    try:
        server._init_session(sid, "stored-first-session", None, [])
    finally:
        server._sessions.pop(sid, None)
    assert started, "serving a session must start this backend's idle reaper"


def test_session_create_over_rpc_starts_the_reaper(monkeypatch, tmp_path):
    """``session.create`` writes ``_sessions`` itself (lazy agent build) and never calls
    ``_init_session``: a Desktop/TUI backend that only opens new chats must still reap.

    Driven through the real JSON-RPC entry (``handle_request`` → contract validation → handler).
    """
    monkeypatch.setattr("hermes_cli.banner.prefetch_update_check", lambda: None)
    (tmp_path / "config.yaml").write_text("model:\n  default: claude-opus-5\n  provider: anthropic\n",
                                          encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(server, "_sessions", {})
    monkeypatch.setattr(server, "_load_cfg", dict)
    monkeypatch.setattr(server, "_profile_home", lambda *a: None)
    monkeypatch.setattr(server, "_enable_gateway_prompts", lambda: None)
    monkeypatch.setattr(server, "_schedule_agent_build", lambda *a: None)
    monkeypatch.setattr(server, "_schedule_session_cap_enforcement", lambda: None)
    monkeypatch.setattr(server, "_register_session_cwd", lambda *a: None)
    monkeypatch.setattr(server, "_project_info_for_cwd", lambda *a: None)
    started: list[int] = []
    monkeypatch.setattr(server, "_ensure_idle_reaper_started", lambda: started.append(1))

    response = server.handle_request(
        {"jsonrpc": "2.0", "id": "r1", "method": "session.create", "params": {"cols": 80}})

    assert "error" not in response, response
    assert response["result"]["session_id"] in server._sessions
    assert started, "session.create must start this backend's idle reaper"


def test_compute_host_fallback_session_starts_the_reaper(monkeypatch):
    """The compute host's minimal fallback record (``_init_session`` raised) also serves a session."""
    from tui_gateway.compute_host import ComputeHost

    started: list[int] = []
    monkeypatch.setattr(server, "_ensure_idle_reaper_started", lambda: started.append(1))
    monkeypatch.setattr(server, "_make_agent", lambda *a, **k: object())
    monkeypatch.setattr(server, "_transfer_db_to_agent", lambda agent, db: False)

    def _broken_init(*a, **k):
        raise RuntimeError("side machinery unavailable")

    monkeypatch.setattr(server, "_init_session", _broken_init)
    sid = "s-fallback-reaper"
    host = ComputeHost(stdout=__import__("io").StringIO(), heartbeat_secs=0)
    try:
        session = host._build_server_session(
            server, {"session_key": "s-fallback-key", "cols": 80, "history": []}, sid)
        assert session is server._sessions[sid]
    finally:
        server._sessions.pop(sid, None)
        host.close()
    assert started, "the compute host's fallback session must start the idle reaper"


def test_reaper_start_is_idempotent_and_names_its_thread(monkeypatch):
    """The backend starts it explicitly, once; the thread is named for diagnosability.

    No real reaper thread may outlive this test (it would sweep other tests' state every
    ``_REAPER_SCAN_S``), so ``threading.Thread`` is replaced for the duration.
    """
    created: list = []

    class _FakeThread:
        def __init__(self, *, target, name=None, daemon=None):
            self.target, self.name, self.daemon, self._alive = target, name, daemon, False
            created.append(self)

        def start(self):
            self._alive = True

        def is_alive(self):
            return self._alive

    monkeypatch.setattr(server, "_idle_reaper_thread", None)
    monkeypatch.setattr(server, "_IdleReaperThread", _FakeThread)

    server._ensure_idle_reaper_started()
    first = server._idle_reaper_thread
    server._ensure_idle_reaper_started()

    assert server._idle_reaper_thread is first
    assert len(created) == 1
    assert first is not None and first.is_alive()
    assert first.daemon is True
    assert first.name == server._IDLE_REAPER_THREAD_NAME

    first._alive = False  # a dead reaper is restarted, not left dead
    server._ensure_idle_reaper_started()
    assert len(created) == 2 and server._idle_reaper_thread is created[1]
