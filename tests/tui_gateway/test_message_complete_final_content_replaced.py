"""``message.complete.final_content_replaced`` — the turn-contract close replaces the draft.

The end_turn close writes its summary over the final message's streamed draft; without the flag
the desktop/Ink client paints the draft bubble AND the reply. Assert the payload forwards it and
the strict contract carries the field.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from tui_gateway import prompt_turn
from tui_gateway.contracts.events import MessageCompletePayload


def _stub(monkeypatch, *, text: str, result: dict):
    monkeypatch.setattr(prompt_turn, "_result_status", lambda _result: "complete")
    monkeypatch.setattr(prompt_turn, "_turn_outcome",
                        lambda _result, _error_surface: (text, "complete", None))
    monkeypatch.setattr(prompt_turn, "_persisted_turn_receipt", lambda st, raw, status: None)
    monkeypatch.setattr(prompt_turn, "_is_bot_mode_session", lambda session: False)
    monkeypatch.setattr(prompt_turn, "_get_usage", lambda agent: {}, raising=False)
    monkeypatch.setattr(prompt_turn, "_pause_mark", lambda session, status: {})
    monkeypatch.setattr(prompt_turn, "_clear_inflight_turn", lambda session: None, raising=False)
    monkeypatch.setattr(prompt_turn, "render_message", lambda raw, cols: "", raising=False)
    session = {"history_lock": threading.RLock()}
    st = SimpleNamespace(
        result=result, agent=object(), error_retained=False, error_detail=None, prompt_text="",
        terminal_callback=None, receipt_attempted=False, receipt_committed=False, marker_key=None,
    )
    return session, st


def test_complete_payload_forwards_final_content_replaced(monkeypatch):
    session, st = _stub(monkeypatch, text="the summary", result={"final_content_replaced": True})

    payload, raw, status = prompt_turn._complete_turn_payload(session, st, None, 80)

    assert (raw, status) == ("the summary", "complete")
    assert payload["final_content_replaced"] is True
    assert "response_transformed" not in payload


def test_complete_payload_omits_the_flag_when_the_draft_stands(monkeypatch):
    session, st = _stub(monkeypatch, text="the reply", result={})

    payload, _raw, _status = prompt_turn._complete_turn_payload(session, st, None, 80)

    assert "final_content_replaced" not in payload


def test_the_strict_contract_declares_the_field():
    payload = MessageCompletePayload(text="the summary", final_content_replaced=True)
    assert payload.final_content_replaced is True
    assert MessageCompletePayload(text="the reply").final_content_replaced is None
