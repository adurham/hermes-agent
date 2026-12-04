"""Regression tests: /stop can interrupt a sibling participant's run in a
per-user thread.

When ``thread_sessions_per_user=True``, each participant in a thread gets an
isolated session key (``...:{thread_id}:{user_id}``).  A run another user
started lives under a different key, so the caller's own ``/stop`` used to find
nothing and reply "no active task to stop".  Authorized users should be able to
stop any run in the same thread.
"""

import pytest

from gateway.run import GatewayRunner, _AGENT_PENDING_SENTINEL, _INTERRUPT_REASON_STOP
from gateway.session import SessionSource, build_session_key
from gateway.platforms.base import Platform
from gateway.platforms.event import MessageEvent, MessageType


class _FakeAgent:
    pass


def _thread_source(uid, thread_id="thr1", chat_id="chan1"):
    return SessionSource(
        platform=Platform.DISCORD,
        chat_type="forum",
        chat_id=chat_id,
        thread_id=thread_id,
        user_id=uid,
    )


def _per_user_key(uid, thread_id="thr1", chat_id="chan1"):
    return build_session_key(
        _thread_source(uid, thread_id, chat_id),
        thread_sessions_per_user=True,
    )


# ---------------------------------------------------------------------------
# _sibling_thread_run_keys
# ---------------------------------------------------------------------------


def test_sibling_returns_empty_for_non_thread_source():
    # The sibling TIER is thread-scoped: a non-thread group/channel source has no thread slot to
    # match. The room-wide fallback for that shape is the chat tier's job — see
    # tests/gateway/test_stop_chat_scope.py::test_stop_reaches_peer_run_in_per_sender_group.
    runner = object.__new__(GatewayRunner)
    nonthread = SessionSource(
        platform=Platform.DISCORD, chat_type="group", chat_id="chan1", user_id="userA"
    )
    grp_b = build_session_key(
        SessionSource(
            platform=Platform.DISCORD, chat_type="group", chat_id="chan1", user_id="userB"
        )
    )
    runner._running_agents = {grp_b: _FakeAgent()}
    own_key = "agent:main:discord:group:chan1:userA"
    assert runner._sibling_thread_run_keys(
        nonthread, runner._same_chat_runs(nonthread, own_key)
    ) == []


def test_sibling_matches_named_profile_runs():
    # A named-profile stop must match another participant's run under the SAME profile, taken from
    # the caller's own key (the session store's answer)...
    runner = object.__new__(GatewayRunner)
    source = _thread_source("userA")
    source.profile = "work"
    key_b = build_session_key(
        _thread_source("userB"), thread_sessions_per_user=True, profile="work"
    )
    runner._running_agents = {key_b: _FakeAgent()}
    own_key = "agent:work:discord:forum:chan1:thr1:userA"
    assert runner._sibling_thread_run_keys(source, runner._same_chat_runs(source, own_key)) == [key_b]


def test_sibling_does_not_cross_profiles():
    # ...and never reaches a DIFFERENT profile's run in the same chat/thread.
    runner = object.__new__(GatewayRunner)
    source = _thread_source("userA")
    source.profile = "work"
    main_key = build_session_key(_thread_source("userB"), thread_sessions_per_user=True)
    runner._running_agents = {main_key: _FakeAgent()}
    own_key = "agent:work:discord:forum:chan1:thr1:userA"
    assert runner._sibling_thread_run_keys(source, runner._same_chat_runs(source, own_key)) == []


# ---------------------------------------------------------------------------
# _handle_stop_command fallback path
# ---------------------------------------------------------------------------


class _StoreEntry:
    def __init__(self, session_key):
        self.session_key = session_key


class _FakeStore:
    def __init__(self, session_key):
        self._key = session_key

    def get_or_create_session(self, source):
        return _StoreEntry(self._key)


@pytest.mark.asyncio
async def test_stop_does_not_interrupt_sibling_when_unauthorized(monkeypatch):
    runner = object.__new__(GatewayRunner)
    key_a = _per_user_key("userA")
    key_b = _per_user_key("userB")
    runner._running_agents = {key_b: _FakeAgent()}
    runner.session_store = _FakeStore(key_a)

    interrupted = []

    async def _fake_interrupt(session_key, source, *, interrupt_reason, invalidation_reason):
        interrupted.append(session_key)

    runner._interrupt_and_clear_session = _fake_interrupt
    runner._is_user_authorized = lambda source: False

    event = MessageEvent(
        text="/stop", message_type=MessageType.TEXT, source=_thread_source("userA")
    )
    result = await runner._handle_stop_command(event)

    assert interrupted == []
    assert "no active" in str(getattr(result, "text", result)).lower()


# ---------------------------------------------------------------------------
# /stop with no active agent still clears a stuck platform status (#32295)
# ---------------------------------------------------------------------------


class _FakeStatusAdapter:
    def __init__(self):
        self.cleared = []

    async def _stop_typing_with_metadata(self, chat_id, metadata=None):
        self.cleared.append((chat_id, metadata))


@pytest.mark.asyncio
async def test_stop_no_active_agent_survives_status_clear_failure():
    """A failing adapter clear must not break the /stop reply."""
    runner = object.__new__(GatewayRunner)
    runner._running_agents = {}
    key = _per_user_key("userA")
    runner.session_store = _FakeStore(key)
    runner._is_user_authorized = lambda source: True

    class _BoomAdapter:
        async def _stop_typing_with_metadata(self, chat_id, metadata=None):
            raise RuntimeError("boom")

    runner.adapters = {Platform.DISCORD: _BoomAdapter()}
    runner._thread_metadata_for_source = (
        lambda source, reply_to_message_id=None: None
    )
    runner._reply_anchor_for_event = lambda event: None

    event = MessageEvent(
        text="/stop", message_type=MessageType.TEXT, source=_thread_source("userA")
    )
    result = await runner._handle_stop_command(event)

    assert "no active" in str(getattr(result, "text", result)).lower()


# ---------------------------------------------------------------------------
# /stop <delegation_id> — targeted single-delegation cancel
# ---------------------------------------------------------------------------
# Mirrors the CLI's targeted /stop <id>: cancels ONE in-flight delegate_task
# dispatch without touching the foreground agent or any other running
# background delegation. Routes through tools.async_delegation.interrupt_by_id
# — see tests/tools/test_async_delegation.py::TestInterruptById for the
# underlying registry behavior; these tests cover the gateway reply text.


@pytest.mark.asyncio
async def test_stop_with_id_does_not_touch_running_agent(monkeypatch):
    """The targeted form must return before reaching any of the
    whole-session interrupt machinery — no _interrupt_and_clear_session call."""
    import agent.subagents.background as ad_mod

    ad_mod._reset_for_tests()
    try:
        runner = object.__new__(GatewayRunner)
        runner.session_store = _FakeStore(_per_user_key("userA"))
        interrupted = []
        runner._interrupt_and_clear_session = (
            lambda *a, **kw: interrupted.append(a)
        )

        event = MessageEvent(
            text="/stop deleg_missing",
            message_type=MessageType.TEXT,
            source=_thread_source("userA"),
        )
        result = await runner._handle_stop_command(event)

        assert interrupted == []
        assert "no running delegation" in str(getattr(result, "text", result)).lower()
    finally:
        ad_mod._reset_for_tests()


@pytest.mark.asyncio
async def test_stop_with_id_cancels_matching_delegation():
    """The gateway's targeted /stop <id> scopes to the CALLER's own
    session_key -- pass the same key _FakeStore.get_or_create_session
    resolves for this event's source so the ownership check in
    interrupt_by_id matches."""
    import agent.subagents.background as ad_mod

    ad_mod._reset_for_tests()
    try:
        session_key = _per_user_key("userA")
        calls = []
        with ad_mod._records_lock:
            ad_mod._records["deleg_target"] = {
                "delegation_id": "deleg_target",
                "status": "running",
                "session_key": session_key,
                "interrupt_fn": lambda: calls.append(1),
            }

        runner = object.__new__(GatewayRunner)
        runner.session_store = _FakeStore(session_key)
        event = MessageEvent(
            text="/stop deleg_target",
            message_type=MessageType.TEXT,
            source=_thread_source("userA"),
        )
        result = await runner._handle_stop_command(event)

        assert calls == [1]
        text = str(getattr(result, "text", result)).lower()
        assert "cancelled" in text
        assert "deleg_target" in text
    finally:
        ad_mod._reset_for_tests()


@pytest.mark.asyncio
async def test_stop_with_id_ignores_other_sessions_delegation():
    """A delegation dispatched by a DIFFERENT session_key must not be
    cancellable via this caller's /stop <id> -- reports not-found,
    identical to a genuinely nonexistent id."""
    import agent.subagents.background as ad_mod

    ad_mod._reset_for_tests()
    try:
        calls = []
        with ad_mod._records_lock:
            ad_mod._records["deleg_not_mine"] = {
                "delegation_id": "deleg_not_mine",
                "status": "running",
                "session_key": _per_user_key("userB"),
                "interrupt_fn": lambda: calls.append(1),
            }

        runner = object.__new__(GatewayRunner)
        runner.session_store = _FakeStore(_per_user_key("userA"))
        event = MessageEvent(
            text="/stop deleg_not_mine",
            message_type=MessageType.TEXT,
            source=_thread_source("userA"),
        )
        result = await runner._handle_stop_command(event)

        assert calls == []
        text = str(getattr(result, "text", result)).lower()
        assert "no running delegation" in text
    finally:
        ad_mod._reset_for_tests()


@pytest.mark.asyncio
async def test_stop_with_id_already_done_reports_cleanly():
    import agent.subagents.background as ad_mod

    ad_mod._reset_for_tests()
    try:
        session_key = _per_user_key("userA")
        with ad_mod._records_lock:
            ad_mod._records["deleg_finished"] = {
                "delegation_id": "deleg_finished",
                "status": "completed",
                "session_key": session_key,
            }

        runner = object.__new__(GatewayRunner)
        runner.session_store = _FakeStore(session_key)
        event = MessageEvent(
            text="/stop deleg_finished",
            message_type=MessageType.TEXT,
            source=_thread_source("userA"),
        )
        result = await runner._handle_stop_command(event)

        text = str(getattr(result, "text", result)).lower()
        assert "already finished" in text
    finally:
        ad_mod._reset_for_tests()

