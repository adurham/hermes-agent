"""Tests for the done-claim stop gate (agent/done_claim_stop.py).

The regression fixture is the real 2026-12-16 13:09:21 desktop close: end_turn(status="done",
open_items=[]) whose own summary says the fPKG rung still fails to launch and names the next
build step. The harness delivered it as a completion; the gate must hand the turn back once.
"""

from __future__ import annotations

import json

import pytest

from agent import done_claim_stop as dcs
from agent.end_turn import CLOSE, CONTINUE, MAX_TURN_CONTINUATIONS, end_turn_payload, end_turn_tool
from agent.turn_final_response_contract import apply_turn_contract

FIXTURE_SUMMARY = (
    "**Homebrew ELF rung: DONE. fPKG rung: installed, but launch fails with CE-100096-6.**\n\n"
    "- **Homebrew ELF** — built the SDK's `notify` sample (`notify.elf`, 112 KB) → sent to elfldr "
    "via the door → toast captured: *\"Hello World! / notify sample\"*.\n"
    "- **fPKG install** — HomebrewTest installed and shows in Game Library.\n"
    "- **Launch** — from the library tile → **CE-100096-6 \"Can't start the game or app.\"**\n\n"
    "Next: build the test fPKG with a different builder (PS5 FPKG Builder) and re-run the same "
    "install path."
)
FIXTURE_REQUEST = (
    "\"Remaining rungs: one homebrew ELF launch, then one benign test fPKG (install + launch).\" "
    "Ok AGAIN do that now"
)
FIXTURE_EVIDENCE = 'launch fails with CE-100096-6'


class _Budget:
    def __init__(self, remaining: int):
        self.remaining = remaining


def _agent(tmp_path, monkeypatch, *, enabled=True, request=FIXTURE_REQUEST, refusals=0,
           max_refusals=1):
    import types

    from agent import end_turn as et

    monkeypatch.setattr(et, "STATS_PATH", tmp_path / "tc.json")
    statuses: list[str] = []
    agent = types.SimpleNamespace(
        _turn_contract_enabled=enabled, _turn_contract_rejections=0, _turn_continuations=0,
        _turn_continuations_budget=MAX_TURN_CONTINUATIONS, model="m", provider="p",
        _emit_diagnostic_status=statuses.append, statuses=statuses,
        _current_turn_user_request=request, _done_claim_gate_enabled=enabled,
        _done_claim_max_refusals=max_refusals, _done_claim_refusals=refusals,
        iteration_budget=_Budget(10), platform="local", _interrupt_requested=False,
    )
    return agent


def _rows(*extra):
    return [
        {"role": "user", "content": FIXTURE_REQUEST},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "ok"},
        *extra,
    ]


def _judge(payload):
    return lambda system_prompt, user_prompt, timeout: json.dumps(payload)


def _close_done(agent, summary=FIXTURE_SUMMARY, items=None):
    end_turn_tool(status="done", summary=summary, open_items=list(items or []), agent=agent)


class TestDoneClaimRefusal:
    def test_the_1309_fixture_is_refused_on_a_verified_quote(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch)
        payload = {"status": "done", "summary": FIXTURE_SUMMARY, "open_items": [], "blocker": None}
        refusal = dcs.done_claim_refusal(
            agent, payload, messages=_rows(),
            judge=_judge({"verdict": "continue", "evidence": FIXTURE_EVIDENCE,
                          "reason": "the close says launch still fails and names a next build step"}),
        )
        assert refusal is not None
        assert refusal.evidence == FIXTURE_EVIDENCE
        assert "launch still fails" in refusal.reason
        from agent import end_turn as et

        assert et.read_turn_contract_stats() == {"done_claim_checked": 1}

    def test_the_judge_prompt_treats_dispatched_background_work_as_waiting(self):
        # 2026-12-30 13:47 close: "I'll report when they finish." about two background subagents
        # was refused as open work, bounced the turn through deferred + CONTINUE, and cost two
        # re-written summaries. The prompt must name already-dispatched background work as
        # waiting (external event), not work the agent is taking for itself.
        prompt = dcs.DONE_CLAIM_JUDGE_SYSTEM_PROMPT
        assert "already dispatched to a background subagent or background job" in prompt
        assert "I'll report when it finishes" in prompt
        assert "including a background subagent or job whose result will arrive on its own later" in prompt

    def test_a_done_verdict_accepts_the_close(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch)
        payload = {"status": "done", "summary": "All green and verified.", "open_items": []}
        assert dcs.done_claim_refusal(
            agent, payload, messages=_rows(),
            judge=_judge({"verdict": "done", "evidence": "", "reason": "complete"}),
        ) is None

    def test_an_evidence_quote_not_in_the_summary_cannot_refuse(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch)
        payload = {"status": "done", "summary": "Everything is finished and verified.", "open_items": []}
        assert dcs.done_claim_refusal(
            agent, payload, messages=_rows(),
            judge=_judge({"verdict": "continue", "evidence": "still failing on the console",
                          "reason": "invented"}),
        ) is None
        from agent import end_turn as et

        assert et.read_turn_contract_stats() == {
            "done_claim_checked": 1, "done_claim_judge_error": 1,
        }

    def test_judge_exception_or_garbage_accepts_the_close(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch)
        payload = {"status": "done", "summary": FIXTURE_SUMMARY, "open_items": []}

        def boom(_s, _u, _t):
            raise TimeoutError("judge timed out")

        assert dcs.done_claim_refusal(agent, payload, messages=_rows(), judge=boom) is None
        assert dcs.done_claim_refusal(agent, payload, messages=_rows(),
                                      judge=lambda *_a: "not json at all") is None
        from agent import end_turn as et

        assert et.read_turn_contract_stats() == {
            "done_claim_checked": 2, "done_claim_judge_error": 2,
        }

    @pytest.mark.parametrize("payload", [
        {"status": "deferred", "summary": FIXTURE_SUMMARY, "open_items": []},
        {"status": "done", "summary": FIXTURE_SUMMARY,
         "open_items": [{"item": "relaunch it", "owner": "user", "needs": "you relaunch it"}]},
    ])
    def test_non_done_or_user_item_closes_skip_the_judge(self, tmp_path, monkeypatch, payload):
        agent = _agent(tmp_path, monkeypatch)

        def fail(*_a):
            raise AssertionError("judge must not be called")

        assert dcs.done_claim_refusal(agent, payload, messages=_rows(), judge=fail) is None

    def test_missing_request_or_tool_activity_skips_the_judge(self, tmp_path, monkeypatch):
        def fail(*_a):
            raise AssertionError("judge must not be called")

        payload = {"status": "done", "summary": FIXTURE_SUMMARY, "open_items": []}
        assert dcs.done_claim_refusal(_agent(tmp_path, monkeypatch, request=""), payload,
                                      messages=_rows(), judge=fail) is None
        rows = [{"role": "user", "content": FIXTURE_REQUEST},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c2", "type": "function",
                     "function": {"name": "end_turn", "arguments": "{}"}}]}]
        assert dcs.done_claim_refusal(_agent(tmp_path, monkeypatch), payload, messages=rows,
                                      judge=fail) is None

    def test_low_iteration_budget_and_active_goal_skip_the_judge(self, tmp_path, monkeypatch):
        def fail(*_a):
            raise AssertionError("judge must not be called")

        payload = {"status": "done", "summary": FIXTURE_SUMMARY, "open_items": []}
        low = _agent(tmp_path, monkeypatch)
        low.iteration_budget = _Budget(2)
        assert dcs.done_claim_refusal(low, payload, messages=_rows(), judge=fail) is None
        monkeypatch.setattr(dcs, "_has_active_goal", lambda _agent: True)
        assert dcs.done_claim_refusal(_agent(tmp_path, monkeypatch), payload, messages=_rows(),
                                      judge=fail) is None

    def test_interrupt_during_the_judge_accepts_the_close(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch)
        payload = {"status": "done", "summary": FIXTURE_SUMMARY, "open_items": []}

        def judge(_s, _u, _t):
            agent._interrupt_requested = True
            return json.dumps({"verdict": "continue", "evidence": FIXTURE_EVIDENCE, "reason": "x"})

        assert dcs.done_claim_refusal(agent, payload, messages=_rows(), judge=judge) is None

    def test_turn_tool_activity_counts_past_a_contract_nudge(self):
        rows = _rows() + [
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c3", "type": "function", "function": {"name": "end_turn", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c3", "name": "end_turn", "content": "{\"accepted\": true}"},
            {"role": "user", "content": "[harness check]", "_turn_contract_nudge": True},
        ]
        assert dcs.turn_had_tool_activity(rows) is True


class TestApplyTurnContractRefusal:
    @staticmethod
    def _patch_judge(monkeypatch, payload):
        monkeypatch.setattr(
            dcs, "_call_goal_judge_llm",
            lambda _s, _u, _t: json.dumps(payload),
        )

    def test_refused_done_hands_the_turn_back_with_the_quote(self, tmp_path, monkeypatch):
        from agent import end_turn as et

        agent = _agent(tmp_path, monkeypatch)
        self._patch_judge(monkeypatch, {"verdict": "continue", "evidence": FIXTURE_EVIDENCE,
                                        "reason": "the close says the fPKG still fails to launch"})
        _close_done(agent)
        messages = _rows()
        verdict = apply_turn_contract(
            agent, messages=messages, final_msg={"role": "assistant", "content": ""},
            tool_calls_this_turn=2,
        )
        assert verdict.decision == dcs.DONE_CLAIM_UNMET and verdict.reprompt is True
        assert verdict.final_response is None
        assert agent._done_claim_refusals == 1
        assert end_turn_payload(agent) is None
        nudge = messages[-1]
        assert nudge["role"] == "user" and nudge["_turn_contract_nudge"] is True
        assert FIXTURE_EVIDENCE in nudge["content"]
        assert "keep working, starting with a tool call" in nudge["content"]
        assert "close need_input or blocked" in nudge["content"]
        # Background work the agent already dispatched is offered its own exit: deferred with
        # owner=agent items never stops (CONTINUE hands the turn back), so the nudge must not
        # send a model watching a running subagent/job down it.
        assert "background subagent" in nudge["content"]
        assert "close blocked with a blocker naming it" in nudge["content"]
        assert "close deferred with owner=agent items" not in nudge["content"]
        # The hand-back summary is interim commentary, not the reply: never stored as a second
        # answer beside the close that finally ends the turn.
        from session_rules.turns import _is_ephemeral_scaffolding

        assert messages[-2]["role"] == "assistant"
        assert _is_ephemeral_scaffolding(messages[-2])
        assert et.read_turn_contract_stats() == {
            "done_claim_checked": 1, "done_claim_refused": 1,
        }

    def test_second_done_is_delivered_without_another_judge_call(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch, refusals=1)
        calls = []

        def judge(*_a):
            calls.append(1)
            raise AssertionError("second close must not call the judge")

        monkeypatch.setattr(dcs, "_call_goal_judge_llm", judge)
        _close_done(agent)
        verdict = apply_turn_contract(
            agent, messages=_rows(), final_msg={"role": "assistant", "content": ""},
            tool_calls_this_turn=2,
        )
        assert verdict.decision == CLOSE and verdict.final_response == FIXTURE_SUMMARY
        assert calls == []

    def test_a_clean_done_close_is_delivered(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch)
        self._patch_judge(monkeypatch, {"verdict": "done", "evidence": "", "reason": "complete"})
        _close_done(agent, summary="Installed and launched on screen.")
        verdict = apply_turn_contract(
            agent, messages=_rows(), final_msg={"role": "assistant", "content": ""},
            tool_calls_this_turn=2,
        )
        assert verdict.decision == CLOSE
        assert verdict.final_response == "Installed and launched on screen."

    def test_deferred_with_agent_items_still_uses_the_continue_path(self, tmp_path, monkeypatch):
        agent = _agent(tmp_path, monkeypatch)
        end_turn_tool(status="deferred", summary="Mid-way.", open_items=["finish the rung"], agent=agent)
        messages = _rows()
        verdict = apply_turn_contract(
            agent, messages=messages, final_msg={"role": "assistant", "content": ""},
            tool_calls_this_turn=2,
        )
        assert verdict.decision == CONTINUE and verdict.reprompt is True
        assert "1. finish the rung" in messages[-1]["content"]
