"""A failed turn must not leave its accepted user row as the durable conversation tail.

The next prompt would append a second user row and ``repair_message_sequence`` would merge the failed
request into the new one. Closed at the core seam (``agent/conversation_loop.py::_close_durable_failed_turn``).
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_read import transcript_rows
from tests.fixtures.storage_seed import seed_messages, seed_session

_MODEL = "fixture-model"


class _LoopbackProvider:
    """Scripted OpenAI-compatible endpoint: one ``{"finish_reason", "content"}`` per request."""

    def __init__(self) -> None:
        self.script: list[dict] = []
        self.requests: list[dict] = []
        # Seconds to hold the NEXT request open (a slow model); reset after it is used.
        self.delay_next: float = 0.0
        provider = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider.requests.append(body)
                spec = provider.script.pop(0) if provider.script else {"finish_reason": "stop", "content": ""}
                delay, provider.delay_next = provider.delay_next, 0.0
                # A safety refusal that arrives as an HTTP error (400 / provider APIError) rather than
                # an HTTP-200 finish_reason: return the error body with the flagged text so the agent
                # classifies it as content_policy_blocked on the exception path.
                if spec.get("status") and spec["status"] != 200:
                    payload = json.dumps({"error": {
                        "message": spec.get("error", "request flagged for possible cybersecurity risk"),
                        "type": "invalid_request_error", "code": None}}).encode()
                    self.send_response(spec["status"])
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if delay:
                    # A slow model: lets a test land the owner's Stop while the request is in flight.
                    time.sleep(float(delay))
                delta = {"role": "assistant", "content": spec["content"]}
                usage = {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}
                if body.get("stream"):
                    chunks = [
                        {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": _MODEL,
                         "choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                        {"id": "c", "object": "chat.completion.chunk", "created": 1, "model": _MODEL,
                         "choices": [{"index": 0, "delta": {}, "finish_reason": spec["finish_reason"]}],
                         "usage": usage},
                    ]
                    mime, payload = "text/event-stream", (
                        "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
                    ).encode()
                else:
                    mime, payload = "application/json", json.dumps({
                        "id": "c", "object": "chat.completion", "created": 1, "model": _MODEL,
                        "choices": [{"index": 0, "message": delta, "finish_reason": spec["finish_reason"]}],
                        "usage": usage,
                    }).encode()
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"

    def shutdown(self) -> None:
        self._server.shutdown()


def test_failed_turn_boundary_is_idempotent_on_the_durable_tail_and_skips_context_overflow(tmp_path, monkeypatch):
    """Keyed on the store's ``messages.latest_conversation_role``: a redelivery of an already-closed turn
    writes no second row, an assistant tail is left alone, and the context-overflow class
    (whose repair is rotation, not a row — #1630) is never closed."""
    from types import SimpleNamespace

    from agent.conversation_loop import _close_durable_failed_turn
    from agent.turn_failure_copy import PARTIAL_FAILED_TURN_NOTICE

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = open_persistence(profile_scope(home=tmp_path))
    sid = "s1"
    seed_session(db, sid, "acp", model="m")
    seed_messages(db, sid, {"role": "user", "content": "delete the build directory"})

    written: list[list[dict]] = []

    def flush(messages):
        seed_messages(db, sid, {"role": messages[-1]["role"], "content": messages[-1]["content"]})
        written.append(list(messages))

    agent = SimpleNamespace(_session_db=db, persistence=db, session_id=sid, _flush_messages_to_session_db=flush)
    messages = [
        {"role": "user", "content": "delete the build directory"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "t1", "type": "function",
                                                               "function": {"name": "terminal", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "t1", "content": "removed"},
    ]

    overflow = {"completed": False, "failed": True, "failure_reason": "context_overflow", "messages": list(messages)}
    _close_durable_failed_turn(agent, overflow)
    assert written == [] and db.messages.latest_conversation_role(sid) == "user"

    failed = {"completed": False, "failed": True, "failure_reason": "server_error", "messages": messages,
              "current_turn_user_idx": 0}
    _close_durable_failed_turn(agent, failed)
    _close_durable_failed_turn(agent, failed)  # redelivery: tail is already assistant
    assert len(written) == 1
    assert (messages[-1]["role"], messages[-1]["content"]) == ("assistant", PARTIAL_FAILED_TURN_NOTICE)  # a tool ran: hedge
    assert db.messages.latest_conversation_role(sid) == "assistant"
    db.close()


def test_interrupted_turn_boundary_says_stopped_not_not_processed(tmp_path, monkeypatch):
    """A Stop (or a watchdog) ends the durable tail, but it is NOT a failed request: the request was
    accepted and the model may have been answering it. Closing it with the failed copy read as the
    assistant refusing the work ("it is refusing to answer me"); the interrupt copy names the stop,
    keeps the tool-effect hedge, and names a system producer that asked for it (#fork stop copy)."""
    from types import SimpleNamespace

    from agent.conversation_loop import _close_durable_failed_turn
    from agent.turn_failure_copy import (
        FAILED_TURN_DISPLAY_KIND, FAILED_TURN_NOTICE, interrupted_turn_notice,
    )
    from tests.fixtures.storage_seed import seed_messages, seed_session

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = open_persistence(profile_scope(home=tmp_path))
    sid = "s1"
    seed_session(db, sid, "acp", model="m")
    seed_messages(db, sid, {"role": "user", "content": "why are you chasing this thread"})

    written: list[dict] = []

    def flush(messages):
        last = messages[-1]
        seed_messages(db, sid, {"role": last["role"], "content": last["content"]})
        written.append(dict(last))

    agent = SimpleNamespace(_session_db=db, persistence=db, session_id=sid, _flush_messages_to_session_db=flush)
    messages = [{"role": "user", "content": "why are you chasing this thread"}]
    _close_durable_failed_turn(agent, {
        "completed": False, "interrupted": True, "failed": False,
        "turn_exit_reason": "interrupted_during_api_call",
        "interrupt_reason": "explicit stop requested", "messages": messages,
    })
    boundary = written[-1]
    assert boundary["content"] == (
        "You stopped this turn before the model finished its reply, so there is no answer to it. "
        "Send the message again to get one."
    )
    assert FAILED_TURN_NOTICE not in boundary["content"]
    assert boundary["display_kind"] == FAILED_TURN_DISPLAY_KIND  # still a boundary, never a reply

    # A supersede is NOT a neutral stop: the reader's next message is already the live request, so
    # the copy says who stopped it and must not advise resending the message that is already running.
    seed_messages(db, sid, {"role": "user", "content": "and why the other thread"})
    _close_durable_failed_turn(agent, {
        "completed": False, "interrupted": True, "failed": False,
        "turn_exit_reason": "interrupted_by_user",
        "interrupt_reason": "user sent a new message",
        "interrupt_message": "and why the other thread",
        "messages": [{"role": "user", "content": "and why the other thread"}],
    })
    assert written[-1]["content"] == (
        "This turn was stopped by your next message before the model finished its reply, "
        "so this request has no answer."
    )
    assert "You stopped" not in written[-1]["content"]
    assert "Send the message again" not in written[-1]["content"]

    # A stop that lands after a tool already ran keeps the hedge and stays neutral (the issuer is
    # not part of the trimmed copy), so a watchdog stop cannot be read as the owner's own Stop.
    call = {"id": "t1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}
    trailing = [
        {"role": "user", "content": "run the probe"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "t1", "content": "ok"},
    ]
    seed_messages(
        db, sid,
        {"role": "user", "content": "run the probe"},
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "t1", "content": "ok"},
    )
    _close_durable_failed_turn(agent, {
        "completed": False, "interrupted": True, "failed": False,
        "turn_exit_reason": "interrupted_by_system(turn_timeout)", "messages": trailing,
        "current_turn_user_idx": 0,
    })
    # A system stop names the producer from the exit reason, so a watchdog stop reads as what it
    # was — never as the owner's own Stop — and still hedges about actions that already ran.
    assert written[-1]["content"] == (
        "This turn was stopped by turn timeout before the model finished its reply. Some actions "
        "may already have run; verify their effects before resending."
    )
    assert "You stopped" not in written[-1]["content"]

    # A result that minted no exit reason gets the neutral wording, never a guess about who stopped.
    seed_messages(db, sid, {"role": "user", "content": "neutral case"})
    _close_durable_failed_turn(agent, {
        "completed": False, "interrupted": True, "failed": False,
        "messages": [{"role": "user", "content": "neutral case"}],
    })
    assert written[-1]["content"] == interrupted_turn_notice(
        [{"role": "user", "content": "neutral case"}], interrupt_reason=None,
    )
    db.close()


def test_failed_turn_boundary_keeps_the_error_card_for_rehydration(tmp_path, monkeypatch):
    """The boundary row carries the failure's error text and ``error_surface`` so a client
    reopening the session after a restart redraws the error card, not only the notice."""
    from types import SimpleNamespace

    from agent.conversation_loop import _close_durable_failed_turn

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = open_persistence(profile_scope(home=tmp_path))
    sid = "s1"
    seed_session(db, sid, "acp", model="m")
    seed_messages(db, sid, {"role": "user", "content": "say hello"})

    def flush(messages):
        seed_messages(db, sid, {"role": messages[-1]["role"], "content": messages[-1]["content"],
                                "display_metadata": messages[-1].get("display_metadata")})

    agent = SimpleNamespace(_session_db=db, persistence=db, session_id=sid, _flush_messages_to_session_db=flush,
                            provider="opencode-go", model="deepseek-v4.1-flash")
    messages = [{"role": "user", "content": "say hello"}]
    _close_durable_failed_turn(agent, {"completed": False, "failed": True, "failure_reason": "timeout",
                                       "error": "Connection error.", "messages": messages})

    metadata = messages[-1]["display_metadata"]
    assert metadata["error"] == "Connection error."
    assert metadata["error_surface"]["code"] == "timeout"
    assert metadata["error_surface"]["provider"] == "opencode-go"
    stored = transcript_rows(db, sid)[-1]["display_metadata"]
    assert (stored if isinstance(stored, dict) else json.loads(stored))["error_surface"]["code"] == "timeout"
    db.close()


def test_failed_turn_after_a_tool_row_is_closed_with_its_error_card(tmp_path, monkeypatch):
    """A turn that fails after a tool already ran (an onboarding beat answered, then the provider
    429s) leaves a ``tool`` row as the durable tail. It is as open as a bare user tail: without the
    boundary a client reopening the session has no error card to draw for the turn."""
    from types import SimpleNamespace

    from agent.conversation_loop import _close_durable_failed_turn
    from agent.turn_failure_copy import FAILED_TURN_DISPLAY_KIND, PARTIAL_FAILED_TURN_NOTICE

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    db = open_persistence(profile_scope(home=tmp_path))
    sid = "s1"
    seed_session(db, sid, "tui", model="m")
    call = {"id": "call_setup_beat_name", "type": "function",
            "function": {"name": "setup_beat", "arguments": '{"beat":"name"}'}}
    messages = [
        {"role": "user", "content": "opening"},
        {"role": "assistant", "content": "Hi!", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": call["id"], "content": '{"answer":{"name":"Austin"}}'},
    ]
    seed_messages(db, sid, {"role": "user", "content": "opening"},
                  {"role": "assistant", "content": "Hi!", "tool_calls": [call]},
                  {"role": "tool", "content": messages[-1]["content"], "tool_call_id": call["id"]})

    def flush(rows):
        last = rows[-1]
        seed_messages(db, sid, {"role": last["role"], "content": last["content"],
                                "display_kind": last.get("display_kind"),
                                "display_metadata": last.get("display_metadata")})

    agent = SimpleNamespace(_session_db=db, persistence=db, session_id=sid, _flush_messages_to_session_db=flush,
                            provider="nous", model="m")
    failed = {"completed": False, "failed": True, "failure_reason": "rate_limit",
              "error": "429 Too Many Requests", "messages": messages, "current_turn_user_idx": 0}
    _close_durable_failed_turn(agent, failed)
    _close_durable_failed_turn(agent, failed)  # redelivery: the tail is now the boundary

    stored = transcript_rows(db, sid)
    assert [row["role"] for row in stored] == ["user", "assistant", "tool", "assistant"]
    boundary = stored[-1]
    assert (boundary["content"], boundary["display_kind"]) == (PARTIAL_FAILED_TURN_NOTICE, FAILED_TURN_DISPLAY_KIND)
    metadata = boundary["display_metadata"]
    assert (metadata if isinstance(metadata, dict) else json.loads(metadata))["error_surface"]["code"] == "rate_limit"
    db.close()


@pytest.mark.parametrize("tail, closes", [("user", True), ("assistant", False)])
def test_closure_reads_the_durable_tail_through_the_writer_handle(tail, closes):
    """An agent carrying a writer handle reads the durable tail through it; the store beside it is not called."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from agent.conversation_loop import _close_durable_failed_turn

    handle = SimpleNamespace(read_only=False, messages=MagicMock())
    handle.messages.latest_conversation_role.return_value = tail
    flushed = []
    agent = SimpleNamespace(
        _session_db=MagicMock(), persistence=handle, session_id="s1", _persist_disabled=False, provider="",
        model="", _flush_messages_to_session_db=flushed.append,
    )
    messages = [{"role": "user", "content": "hi"}]
    _close_durable_failed_turn(agent, {"completed": False, "messages": messages})
    handle.messages.latest_conversation_role.assert_called_once_with("s1")
    assert len(flushed) == int(closes)
    assert messages[-1]["role"] == ("assistant" if closes else "user")
    assert agent._session_db.method_calls == []
