"""Tests for the explicit turn-close contract (agent/end_turn.py).

The contract replaces the promise gate: a turn that used a tool may not end on prose. These
tests pin the decision table and the payload->reply rendering; the loop wiring is exercised by
the live one-shot in FORK.md.
"""

from agent.end_turn import (
    CLOSE,
    CONTINUE,
    CONTINUE_EXHAUSTED,
    END_TURN_SCHEMA,
    ESCAPE,
    HARNESS_ERROR,
    IDLE,
    MAX_TURN_CONTINUATIONS,
    MAX_TURN_CONTRACT_REJECTIONS,
    PASS,
    REJECT,
    STOP,
    TURN_STATUSES,
    WORK_OPEN,
    attempted_end_turn_close,
    clear_end_turn,
    close_verdict,
    continuation_nudge,
    contract_decision,
    end_turn_payload,
    end_turn_tool,
    ensure_end_turn_schema,
    recover_close,
    register_end_turn,
    render_summary,
    turn_contract_enabled,
)


class _Agent:
    def __init__(self, enabled=None):
        if enabled is not None:
            self._turn_contract_enabled = enabled


class TestSchema:
    def test_schema_shape(self):
        fn = END_TURN_SCHEMA["function"]
        assert fn["name"] == "end_turn"
        props = fn["parameters"]["properties"]
        assert set(fn["parameters"]["required"]) == {"status", "summary", "open_items"}
        assert props["status"]["enum"] == list(TURN_STATUSES)
        assert fn.get("description")

    def test_injected_once_and_latched(self):
        agent = _Agent(enabled=True)
        tools = [{"type": "function", "function": {"name": "terminal"}}]
        once = ensure_end_turn_schema(agent, tools)
        assert [t["function"]["name"] for t in once] == ["terminal", "end_turn"]
        twice = ensure_end_turn_schema(agent, once)
        assert [t["function"]["name"] for t in twice] == ["terminal", "end_turn"]
        assert agent._turn_contract_enabled is True

    def test_disabled_when_the_agent_says_so(self):
        agent = _Agent(enabled=False)
        tools = [{"type": "function", "function": {"name": "terminal"}}]
        assert ensure_end_turn_schema(agent, tools) == tools
        assert agent._turn_contract_enabled is False
        assert turn_contract_enabled(agent) is False

    def test_the_injected_schema_is_a_copy(self):
        agent = _Agent(enabled=True)
        tools = ensure_end_turn_schema(agent, [])
        tools[0]["function"]["description"] = "mutated"
        assert END_TURN_SCHEMA["function"]["description"] != "mutated"


class TestTool:
    def test_records_the_payload(self):
        agent = _Agent()
        out = end_turn_tool(
            status="done", summary="42 lines.", open_items=[], agent=agent,
        )
        assert '"accepted": true' in out
        assert end_turn_payload(agent) == {
            "status": "done", "summary": "42 lines.", "open_items": [], "blocker": None,
        }

    def test_trims_open_items_and_keeps_the_blocker(self):
        agent = _Agent()
        end_turn_tool(
            status="blocked", summary="Waiting.", open_items=["probe 118", "  "],
            blocker="console is off", agent=agent,
        )
        payload = end_turn_payload(agent)
        assert payload["open_items"] == [{"item": "probe 118", "owner": "agent", "needs": None}]
        assert payload["blocker"] == "console is off"

    def test_an_item_object_keeps_its_owner_and_needs(self):
        agent = _Agent()
        end_turn_tool(
            status="done", summary="Report.",
            open_items=[{"item": "relaunch the console", "owner": "user", "needs": "you relaunch it"},
                        {"item": "audit the parser"}],
            agent=agent,
        )
        items = end_turn_payload(agent)["open_items"]
        assert items[0] == {"item": "relaunch the console", "owner": "user", "needs": "you relaunch it"}
        assert items[1] == {"item": "audit the parser", "owner": "agent", "needs": None}

    def test_unknown_status_falls_back_to_done(self):
        agent = _Agent()
        end_turn_tool(status="finished!", summary="ok", agent=agent)
        assert end_turn_payload(agent)["status"] == "done"

    def test_empty_summary_is_refused_and_records_nothing(self):
        # A refused close must not leave a payload behind: a prose ending after it would
        # otherwise be judged CLOSE and deliver an empty reply.
        agent = _Agent()
        out = end_turn_tool(status="done", summary="   ", agent=agent)
        assert '"accepted": false' in out
        assert end_turn_payload(agent) is None

    def test_clear(self):
        agent = _Agent()
        end_turn_tool(status="done", summary="x", agent=agent)
        clear_end_turn(agent)
        assert end_turn_payload(agent) is None


class TestRender:
    def test_done_with_no_open_items_is_just_the_summary(self):
        assert render_summary({"status": "done", "summary": "All green.", "open_items": []}) == "All green."

    def test_blocked_names_the_blocker(self):
        text = render_summary({
            "status": "blocked", "summary": "Cannot read the table.",
            "open_items": ["read sysent"], "blocker": "console is off",
        })
        assert text.startswith("Cannot read the table.")
        assert "Blocked: console is off" in text
        assert "- read sysent" in text

    def test_deferred_lists_the_work(self):
        text = render_summary({
            "status": "deferred", "summary": "Measured 3 of 5.",
            "open_items": ["probe 118", "probe 119"],
        })
        assert text.count("- ") == 2


class TestDecision:
    def test_closed_turn(self):
        assert contract_decision(payload={"summary": "x"}, tool_calls_this_turn=5, rejections=0) == CLOSE

    def test_text_only_after_tools_is_rejected(self):
        assert contract_decision(payload=None, tool_calls_this_turn=3, rejections=0) == REJECT

    def test_rejections_are_bounded(self):
        assert contract_decision(
            payload=None, tool_calls_this_turn=3, rejections=MAX_TURN_CONTRACT_REJECTIONS,
        ) == ESCAPE

    def test_plain_answer_without_tools_passes(self):
        # A chat-only turn (no tool calls) is a normal answer, not a contract violation.
        assert contract_decision(payload=None, tool_calls_this_turn=0, rejections=0) == PASS

    def test_an_attempted_close_the_harness_lost_is_a_harness_error_not_a_rejection(self):
        # The model invoked end_turn and got no payload out of it: that is the harness's
        # failure, whatever the rejection budget says.
        for rejections in (0, MAX_TURN_CONTRACT_REJECTIONS, 99):
            assert contract_decision(
                payload=None, tool_calls_this_turn=1, rejections=rejections, close_attempted=True,
            ) == HARNESS_ERROR

    def test_a_real_close_still_wins_over_an_earlier_failed_attempt(self):
        assert contract_decision(
            payload={"summary": "x"}, tool_calls_this_turn=2, rejections=0, close_attempted=True,
        ) == CLOSE

    def test_every_decision_is_covered(self):
        seen = {
            contract_decision(payload=None, tool_calls_this_turn=0, rejections=0),
            contract_decision(payload=None, tool_calls_this_turn=1, rejections=0),
            contract_decision(payload=None, tool_calls_this_turn=1, rejections=99),
            contract_decision(payload={}, tool_calls_this_turn=1, rejections=0),
            contract_decision(payload=None, tool_calls_this_turn=1, rejections=0, close_attempted=True),
        }
        assert seen == {PASS, REJECT, ESCAPE, CLOSE, HARNESS_ERROR}


class TestCounters:
    """The escape counter is the go/no-go metric, so it has to be mechanical."""

    def test_events_accumulate_per_day(self, tmp_path, monkeypatch):
        from agent import end_turn as et

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "tc.json")
        et.record_turn_contract_event("closed")
        et.record_turn_contract_event("closed")
        et.record_turn_contract_event("escaped")
        stats = et.read_turn_contract_stats()
        assert stats["closed"] == 2
        assert stats["escaped"] == 1

    def test_missing_file_reads_empty(self, tmp_path, monkeypatch):
        from agent import end_turn as et

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "nope.json")
        assert et.read_turn_contract_stats() == {}

    def test_bookkeeping_never_raises(self, tmp_path, monkeypatch):
        from agent import end_turn as et

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "deep" / "blocked" / "tc.json")
        (tmp_path / "deep").write_text("not a dir")   # parent is a file: mkdir must fail
        et.record_turn_contract_event("closed")       # swallowed, per contract


class TestDefaultOff:
    """The contract ships OFF (2026-10-25: rejected:closed = 31:4 on the day it went live), and
    an unreadable config must never switch enforcement on by accident."""

    def test_default_is_off(self, monkeypatch):
        import hermes_cli.config as cfg

        monkeypatch.setattr(cfg, "load_config_readonly", lambda: {"agent": {}})
        assert turn_contract_enabled(_Agent()) is False

    def test_config_opt_in(self, monkeypatch):
        import hermes_cli.config as cfg

        monkeypatch.setattr(cfg, "load_config_readonly", lambda: {"agent": {"turn_contract": True}})
        assert turn_contract_enabled(_Agent()) is True
        monkeypatch.setattr(cfg, "load_config_readonly", lambda: {"agent": {"turn_contract": "on"}})
        assert turn_contract_enabled(_Agent()) is True

    def test_a_broken_config_is_off(self, monkeypatch):
        import hermes_cli.config as cfg

        def _boom():
            raise RuntimeError("config unreadable")

        monkeypatch.setattr(cfg, "load_config_readonly", _boom)
        assert turn_contract_enabled(_Agent()) is False

    def test_the_shipped_default_matches(self):
        from hermes_cli.config_defaults import DEFAULT_CONFIG

        agent_defaults = DEFAULT_CONFIG.get("agent") or {}
        # The DEFAULT_CONFIG entry is added by the S6-cli-config slice; when it is present here
        # it must be off (an unreadable/missing config must never switch enforcement on).
        if "turn_contract" in agent_defaults:
            assert agent_defaults["turn_contract"] is False


def _tool(name):
    return {"type": "function", "function": {"name": name, "description": "", "parameters": {}}}


class TestOneRegistry:
    """``end_turn`` is registered in one place that owns BOTH the wire list and the dispatch
    gate (``agent.valid_tool_names``). On 2026-10-25 the request builder put the tool on the
    wire while a tool-snapshot rebuild had dropped it from the gate, so every direct call came
    back "Tool 'end_turn' does not exist" and the model could only reach it through the bridge.
    """

    def test_registering_the_wire_list_registers_the_gate(self):
        agent = _Agent(enabled=True)
        agent.valid_tool_names = {"terminal"}
        tools = register_end_turn(agent, [_tool("terminal")])
        assert [t["function"]["name"] for t in tools] == ["terminal", "end_turn"]
        assert "end_turn" in agent.valid_tool_names

    def test_a_staged_pair_is_registered_together(self):
        agent = _Agent(enabled=True)
        agent.valid_tool_names = {"terminal"}   # live set: must stay untouched until publish
        staged_names = {"terminal"}
        staged = register_end_turn(agent, [_tool("terminal")], names=staged_names)
        assert "end_turn" in staged_names
        assert "end_turn" in {t["function"]["name"] for t in staged}
        assert "end_turn" not in agent.valid_tool_names

    def test_disabled_registers_nothing(self):
        agent = _Agent(enabled=False)
        agent.valid_tool_names = {"terminal"}
        assert register_end_turn(agent, [_tool("terminal")]) == [_tool("terminal")]
        assert agent.valid_tool_names == {"terminal"}

    def test_the_validator_resolves_a_direct_call(self):
        """The acceptance check: a direct ``end_turn`` call passes the name gate the tool
        round validates against, which is what produced "does not exist"."""
        from agent.conversation_loop import _invalid_tool_name_error_content

        agent = _Agent(enabled=True)
        agent.valid_tool_names = {"terminal"}
        register_end_turn(agent, [_tool("terminal")])
        assert "end_turn" in agent.valid_tool_names
        # And the executor table — the other half of dispatch — already knows the name.
        from agent.inline_tool_executors import INLINE_TOOL_EXECUTORS
        assert "end_turn" in INLINE_TOOL_EXECUTORS
        assert "end_turn" in _invalid_tool_name_error_content("nope", agent.valid_tool_names)

    def test_the_bridge_unwrap_special_case_is_gone(self):
        import agent.inline_tool_executors as ite

        assert not hasattr(ite, "unwrap_end_turn_bridge")

    def test_snapshot_rebuild_keeps_end_turn_on_both_halves(self, monkeypatch):
        """``tools/mcp_tool_agent.refresh_agent_mcp_tools`` is the rebuild that dropped it."""
        import types

        from agent import tool_snapshot as mcp_tool_agent
        from tools import schemas as tool_schemas  # the owner of get_tool_definitions (model_tools is a shim)

        agent = types.SimpleNamespace(
            tools=[_tool("terminal"), _tool("end_turn")], valid_tool_names={"terminal", "end_turn"},
            enabled_toolsets=None, disabled_toolsets=None, _turn_contract_enabled=True,
        )
        fresh = [_tool("terminal"), _tool("read_file")]
        monkeypatch.setattr(tool_schemas, "get_tool_definitions", lambda **kw: list(fresh))
        monkeypatch.setattr(mcp_tool_agent, "persist_agent_tool_names", lambda a: None)
        added = mcp_tool_agent.refresh_agent_mcp_tools(agent)
        assert added == {"read_file"}
        assert "end_turn" in agent.valid_tool_names
        assert "end_turn" in {t["function"]["name"] for t in agent.tools}

    def test_snapshot_rebuild_with_the_contract_off_does_not_add_it(self, monkeypatch):
        import types

        from tools import schemas as model_tools  # get_tool_definitions lives here; model_tools is a shim
        from agent import tool_snapshot as mcp_tool_agent

        agent = types.SimpleNamespace(
            tools=[_tool("terminal")], valid_tool_names={"terminal"},
            enabled_toolsets=None, disabled_toolsets=None, _turn_contract_enabled=False,
        )
        monkeypatch.setattr(model_tools, "get_tool_definitions", lambda **kw: [_tool("terminal"), _tool("x")])
        monkeypatch.setattr(mcp_tool_agent, "persist_agent_tool_names", lambda a: None)
        mcp_tool_agent.refresh_agent_mcp_tools(agent)
        assert "end_turn" not in agent.valid_tool_names


def _end_turn_call(call_id, arguments):
    import json

    return {
        "role": "assistant", "content": "",
        "tool_calls": [{"id": call_id, "type": "function",
                        "function": {"name": "end_turn", "arguments": json.dumps(arguments)}}],
    }


class TestHarnessFault:
    """Regression for the 2026-10-25 counters (4 closed / 31 rejected / 8 escaped): a close the
    model attempted and the harness failed to run is delivered and recorded as
    ``harness_error`` — never as a rejection, never as a refusal."""

    CLOSE_ARGS = {"status": "deferred", "summary": "Three probes done.", "open_items": ["probe 4"]}

    def _dispatch_failed_turn(self):
        from agent.conversation_loop import _invalid_tool_name_error_content

        # Exactly what the tool round appends when the name gate rejects the call.
        return [
            {"role": "user", "content": "run the probes"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "ok"},
            _end_turn_call("c2", self.CLOSE_ARGS),
            {"role": "tool", "tool_call_id": "c2", "name": "end_turn",
             "content": _invalid_tool_name_error_content("end_turn", {"terminal", "clarify"})},
        ]

    def test_dispatch_failure_is_delivered_and_recorded_as_harness_error(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.agent_runtime_helpers import tool_calls_this_turn

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "tc.json")
        agent = _Agent(enabled=True)
        messages = self._dispatch_failed_turn()
        assert end_turn_payload(agent) is None          # nothing reached the executor
        attempt = attempted_end_turn_close(messages)
        assert attempt is not None
        assert "does not exist" in attempt["result"]
        decision = contract_decision(
            payload=None, tool_calls_this_turn=tool_calls_this_turn(messages),
            rejections=0, close_attempted=attempt is not None,
        )
        assert decision == HARNESS_ERROR
        # The reply is what the model wrote into the call, rendered like any close.
        recovered = recover_close(attempt)
        assert render_summary(recovered) == render_summary({**self.CLOSE_ARGS, "blocker": None})
        assert "Three probes done." in render_summary(recovered)
        assert "- probe 4" in render_summary(recovered)
        # And the loop records it against the harness, not the model.
        et.record_turn_contract_event(decision)
        stats = et.read_turn_contract_stats()
        assert stats == {"harness_error": 1}
        assert "rejected" not in stats and "escaped" not in stats

    def test_an_executor_exception_is_also_a_harness_fault(self):
        messages = [
            {"role": "user", "content": "go"},
            _end_turn_call("c9", self.CLOSE_ARGS),
            {"role": "tool", "tool_call_id": "c9", "name": "end_turn",
             "content": '{"error": "Tool execution failed: KeyError(\'agent\')"}'},
        ]
        attempt = attempted_end_turn_close(messages)
        assert attempt is not None and recover_close(attempt)["summary"] == "Three probes done."

    def test_a_close_the_executor_itself_refused_is_the_models_fault(self):
        # accepted:false (empty summary) came from end_turn_tool: a prose ending after it is a
        # plain REJECT, not a harness error.
        messages = [
            {"role": "user", "content": "go"},
            _end_turn_call("c3", {"status": "done", "summary": "", "open_items": []}),
            {"role": "tool", "tool_call_id": "c3", "name": "end_turn",
             "content": '{"accepted": false, "error": "summary is required and must not be empty"}'},
        ]
        assert attempted_end_turn_close(messages) is None
        assert contract_decision(payload=None, tool_calls_this_turn=1, rejections=0,
                                 close_attempted=False) == REJECT

    def test_an_attempt_before_the_nudge_does_not_excuse_prose_after_it(self):
        messages = self._dispatch_failed_turn() + [
            {"role": "assistant", "content": "Here is prose."},
            {"role": "user", "content": "nudge", "_turn_contract_nudge": True},
            {"role": "assistant", "content": "More prose."},
        ]
        assert attempted_end_turn_close(messages) is None

    def test_no_attempt_without_an_end_turn_call(self):
        messages = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "ok"},
        ]
        assert attempted_end_turn_close(messages) is None

    def test_unparseable_arguments_still_count_as_an_attempt_with_no_recovery(self):
        messages = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c7", "type": "function", "function": {"name": "end_turn", "arguments": "{not json"}}]},
            {"role": "tool", "tool_call_id": "c7", "name": "end_turn", "content": "Tool 'end_turn' does not exist."},
        ]
        attempt = attempted_end_turn_close(messages)
        assert attempt is not None and attempt["arguments"] is None
        assert recover_close(attempt) is None   # the loop falls back to the prose


class TestCloseVerdict:
    """The gate keys on the OWNER the model commits to, not on its prose: agent-owned work is
    never a stop, user-owned work must say what it needs, and `done` may carry user items."""

    @staticmethod
    def _p(**kw):
        from agent.end_turn import normalize_payload

        return normalize_payload(**kw)

    def test_agent_owned_work_is_never_a_stop_whatever_the_status(self):
        for status in ("done", "deferred", "blocked", "need_input"):
            payload = self._p(status=status, summary="s", open_items=[{"item": "audit the parser"}],
                              blocker="x")
            assert close_verdict(payload) == (WORK_OPEN, "agent_work_open"), status

    def test_a_bare_string_item_is_agent_owned(self):
        # The pre-owner shape (and what a model ignoring the schema emits) must not become an
        # escape hatch: a string claims work the model can do.
        assert close_verdict(self._p(status="done", summary="s", open_items=["still open"])) == (
            WORK_OPEN, "agent_work_open")

    def test_deferred_with_no_items_names_nothing(self):
        assert close_verdict(self._p(status="deferred", summary="s", open_items=[])) == (WORK_OPEN, "deferred")

    def test_a_user_item_without_needs_is_unusable(self):
        payload = self._p(status="done", summary="s", open_items=[{"item": "relaunch it", "owner": "user"}])
        assert close_verdict(payload) == (WORK_OPEN, "user_item_without_needs")

    def test_a_terminal_status_needs_a_user_item_or_a_blocker(self):
        for status in ("blocked", "need_input"):
            assert close_verdict(self._p(status=status, summary="s")) == (WORK_OPEN, "terminal_without_blocker")

    def test_done_carrying_only_well_formed_user_items_is_a_report(self):
        payload = self._p(status="done", summary="Here is where things stand.",
                          open_items=[{"item": "relaunch the console", "owner": "user",
                                       "needs": "you relaunch the loader"}])
        assert close_verdict(payload) == (STOP, "")

    def test_done_and_a_named_blocker_stop(self):
        assert close_verdict(self._p(status="done", summary="s", open_items=[])) == (STOP, "")
        assert close_verdict(self._p(status="blocked", summary="s", blocker="owner relaunch")) == (STOP, "")

    def test_open_items_are_rendered_even_when_the_status_says_done(self):
        # The old renderer dropped the list for `done`, so a contradictory close became silent
        # ghost tasks the operator never saw.
        reply = render_summary(self._p(status="done", summary="Wrapped.", open_items=["still open"]))
        assert reply == "Wrapped.\n\nOpen:\n\n- still open"

    def test_user_items_render_as_waiting_on_you_with_their_need(self):
        reply = render_summary(self._p(
            status="done", summary="Report.",
            open_items=[{"item": "relaunch the console", "owner": "user", "needs": "you relaunch the loader"}],
        ))
        assert "Waiting on you:" in reply
        assert "- relaunch the console (needs: you relaunch the loader)" in reply
        assert "Open:" not in reply

    def test_the_nudge_numbers_the_items_and_names_the_way_out(self):
        text = continuation_nudge(self._p(status="deferred", summary="s", open_items=["a", "b"]), "deferred")
        assert "1. a" in text and "2. b" in text
        assert "Act on item 1 now" in text
        assert "`blocked`" in text and "`need_input`" in text

    def test_the_idle_nudge_names_what_was_missing(self):
        text = continuation_nudge(self._p(status="done", summary="s", open_items=["a"]), "agent_work_open", idle=True)
        assert "without running a single tool" in text


class TestLoopVerdict:
    """``apply_turn_contract`` is what ``finish_text_response`` acts on: drive it end to end
    with real message rows and assert the delivered reply and the counter together."""

    @staticmethod
    def _agent(tmp_path, monkeypatch, *, rejections=0, continuations=0, budget=MAX_TURN_CONTINUATIONS):
        import types

        from agent import end_turn as et

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "tc.json")
        statuses = []
        agent = types.SimpleNamespace(
            _turn_contract_enabled=True, _turn_contract_rejections=rejections,
            _turn_continuations=continuations, _turn_continuations_budget=budget,
            model="m", provider="p", _emit_diagnostic_status=statuses.append, statuses=statuses,
        )
        return agent

    @staticmethod
    def _rows(*extra):
        return [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "ok"},
            *extra,
        ]

    @staticmethod
    def _nudge(messages):
        """The continuation row the harness appended, asserting it is a nudge user row."""
        row = messages[-1]
        assert row["role"] == "user" and row["_turn_contract_nudge"] is True
        return row["content"]

    def test_dispatch_failure_delivers_the_summary_and_records_harness_error(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.conversation_loop import _invalid_tool_name_error_content
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch, rejections=1)
        messages = self._rows(
            _end_turn_call("c2", {"status": "done", "summary": "Fixed it.", "open_items": []}),
            {"role": "tool", "tool_call_id": "c2", "name": "end_turn",
             "content": _invalid_tool_name_error_content("end_turn", {"terminal"})},
        )
        final_msg = {"role": "assistant", "content": "The tool does not exist, so: fixed it."}
        verdict = apply_turn_contract(agent, messages=messages, final_msg=final_msg, tool_calls_this_turn=2)
        assert verdict.decision == HARNESS_ERROR
        assert verdict.reprompt is False
        assert verdict.final_response == "Fixed it."
        assert final_msg["content"] == "Fixed it."
        assert et.read_turn_contract_stats() == {"harness_error": 1}
        assert agent._turn_contract_rejections == 0
        assert any("harness could not run it" in s for s in agent.statuses)
        assert not any("refused" in s for s in agent.statuses)
        # The recovered summary replaced the streamed prose: the same fact a proper close records.
        assert agent._final_content_replaced is True

    def test_dispatch_failure_without_a_recoverable_summary_keeps_the_prose(self, tmp_path, monkeypatch):
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        messages = self._rows(
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c2", "type": "function", "function": {"name": "end_turn", "arguments": "{broken"}}]},
            {"role": "tool", "tool_call_id": "c2", "name": "end_turn", "content": "Tool 'end_turn' does not exist."},
        )
        final_msg = {"role": "assistant", "content": "prose answer"}
        verdict = apply_turn_contract(agent, messages=messages, final_msg=final_msg, tool_calls_this_turn=2)
        assert verdict.decision == HARNESS_ERROR
        assert verdict.final_response is None          # the loop keeps its prose
        assert final_msg["content"] == "prose answer"
        # The prose stands as the reply: no replacement to tell clients about.
        assert not getattr(agent, "_final_content_replaced", False)

    def test_a_proper_close_is_delivered(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(status="done", summary="Half done.", open_items=[], agent=agent)
        final_msg = {"role": "assistant", "content": ""}
        verdict = apply_turn_contract(agent, messages=self._rows(), final_msg=final_msg, tool_calls_this_turn=2)
        assert verdict.decision == CLOSE
        assert verdict.final_response == "Half done."
        assert et.read_turn_contract_stats() == {"closed": 1}
        assert end_turn_payload(agent) is None
        # The close wrote the summary over the text this message had streamed: clients that paint
        # streamed text as its own bubble are told the draft was replaced (final_content_replaced).
        assert agent._final_content_replaced is True

    def test_a_deferred_close_is_handed_back_with_its_items(self, tmp_path, monkeypatch):
        # The regression the owner reported: "new attack surface" / "Open:" and then nothing.
        # `deferred` is a claim that work remains that the model can still do, so the harness
        # must not deliver it as an answer — it echoes the items back as the turn's assignment.
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(
            status="deferred", summary="Found a new attack surface.",
            open_items=["audit FUN_0010a360 for count→size overflow", "confirm which method P/Invokes hpatchz"],
            agent=agent,
        )
        messages = self._rows()
        verdict = apply_turn_contract(
            agent, messages=messages, final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=2,
        )
        assert verdict.decision == CONTINUE and verdict.reprompt is True
        assert verdict.final_response is None
        assert agent._turn_continuations == 1
        assert end_turn_payload(agent) is None          # the old payload must not close the next attempt
        text = self._nudge(messages)
        assert "1. audit FUN_0010a360 for count→size overflow" in text
        assert "2. confirm which method P/Invokes hpatchz" in text
        assert "Act on item 1 now" in text
        assert et.read_turn_contract_stats() == {"continued": 1}
        assert any("continuing" in s for s in agent.statuses)
        # The hand-back summary row is interim commentary (delivered live), never a durable
        # second answer beside the close that ends the turn.
        from session_rules.turns import _is_ephemeral_scaffolding

        assert messages[-2]["role"] == "assistant"
        assert _is_ephemeral_scaffolding(messages[-2])

    def test_done_with_open_items_is_the_same_claim_in_disguise(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(status="done", summary="Wrapped up.", open_items=["still need the apply bridge"], agent=agent)
        messages = self._rows()
        verdict = apply_turn_contract(
            agent, messages=messages, final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=3,
        )
        assert verdict.decision == CONTINUE
        assert "it carries 1 item(s) owned by you" in self._nudge(messages)
        assert et.read_turn_contract_stats() == {"continued": 1}

    def test_a_terminal_status_needs_a_named_blocker(self, tmp_path, monkeypatch):
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(status="blocked", summary="Waiting.", open_items=[], agent=agent)
        messages = self._rows()
        verdict = apply_turn_contract(
            agent, messages=messages, final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=1,
        )
        assert verdict.decision == CONTINUE
        assert "must carry either an `owner=\"user\"` item with `needs`, or a `blocker`" in self._nudge(messages)

    def test_a_user_owned_item_with_needs_closes_the_turn(self, tmp_path, monkeypatch):
        # The over-fire guard: a real status report whose remaining work belongs to the owner
        # is terminal, and the reply says who is being waited on.
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(
            status="blocked", summary="Console parked.",
            open_items=[{"item": "relaunch the loader", "owner": "user", "needs": "you relaunch the compat loader"}],
            agent=agent,
        )
        verdict = apply_turn_contract(
            agent, messages=self._rows(), final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=1,
        )
        assert verdict.decision == CLOSE
        reply = verdict.final_response or ""
        assert "Waiting on you:" in reply
        assert "- relaunch the loader (needs: you relaunch the compat loader)" in reply

    def test_an_idle_re_close_spends_the_rejection_budget(self, tmp_path, monkeypatch):
        # Bounced to act, closed again with zero tool calls: that is a refusal, not a
        # continuation. It must not buy another free re-entry.
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch, continuations=1)
        end_turn_tool(status="deferred", summary="Still thinking.", open_items=["audit the parser"], agent=agent)
        messages = self._rows()
        verdict = apply_turn_contract(
            agent, messages=messages, final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=0,
        )
        assert verdict.decision == IDLE and verdict.reprompt is True
        assert agent._turn_contract_rejections == 1
        assert "without running a single tool" in self._nudge(messages)
        assert et.read_turn_contract_stats() == {"idle_continuation": 1}
        from session_rules.turns import _is_ephemeral_scaffolding

        assert messages[-2]["role"] == "assistant"
        assert _is_ephemeral_scaffolding(messages[-2])

    def test_a_second_idle_re_close_escapes_and_is_delivered(self, tmp_path, monkeypatch):
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch, continuations=1,
                            rejections=MAX_TURN_CONTRACT_REJECTIONS)
        end_turn_tool(status="deferred", summary="Still thinking.", open_items=["audit the parser"], agent=agent)
        verdict = apply_turn_contract(
            agent, messages=self._rows(), final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=0,
        )
        assert verdict.decision == ESCAPE and verdict.reprompt is False

    def test_a_user_owned_item_with_needs_closes_the_turn_even_as_done(self, tmp_path, monkeypatch):
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(status="done", summary="Where things stand.",
                      open_items=[{"item": "relaunch it", "owner": "user", "needs": "you"}], agent=agent)
        verdict = apply_turn_contract(
            agent, messages=self._rows(), final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=2,
        )
        assert verdict.decision == CLOSE

    def test_budget_exhaustion_delivers_with_an_honest_label(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch, continuations=MAX_TURN_CONTINUATIONS)
        end_turn_tool(status="deferred", summary="Still mid-way.", open_items=["item one"], agent=agent)
        verdict = apply_turn_contract(
            agent, messages=self._rows(), final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=1,
        )
        assert verdict.decision == CONTINUE_EXHAUSTED and verdict.reprompt is False
        reply = verdict.final_response or ""
        assert reply.startswith("Still mid-way.")
        assert "Open (turn budget exhausted — still undone):" in reply
        assert "- item one" in reply
        assert et.read_turn_contract_stats() == {"deferred_delivered": 1}

    def test_the_ceiling_carries_agent_items_into_the_todo_list(self, tmp_path, monkeypatch):
        # The ceiling is a runaway stop, not permission to drop the queue: the remaining
        # agent-owned items must survive the turn.
        from tools.todo_tool import TodoStore

        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch, continuations=MAX_TURN_CONTINUATIONS)
        agent._todo_store = TodoStore()
        agent.session_id = "sess-abc123"
        end_turn_tool(status="deferred", summary="Mid-way.", open_items=["audit the parser"], agent=agent)
        apply_turn_contract(
            agent, messages=self._rows(), final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=1,
        )
        items = agent._todo_store.read()
        assert len(items) == 1
        assert "audit the parser" in items[0]["content"]
        assert items[0]["status"] == "pending"

    def test_budget_zero_restores_the_old_deliver_anything_behaviour(self, tmp_path, monkeypatch):
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch, budget=0)
        end_turn_tool(status="deferred", summary="Half done.", open_items=["rest"], agent=agent)
        verdict = apply_turn_contract(
            agent, messages=self._rows(), final_msg={"role": "assistant", "content": ""}, tool_calls_this_turn=1,
        )
        assert verdict.decision == CONTINUE_EXHAUSTED

    def test_prose_with_no_attempt_is_rejected_then_escapes(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        messages = self._rows()
        for n in range(MAX_TURN_CONTRACT_REJECTIONS):
            final_msg = {"role": "assistant", "content": "I'll do it next."}
            verdict = apply_turn_contract(agent, messages=messages, final_msg=final_msg, tool_calls_this_turn=1)
            assert verdict.decision == REJECT and verdict.reprompt is True
            assert messages[-1]["_turn_contract_nudge"] is True and messages[-1]["role"] == "user"
            assert agent._turn_contract_rejections == n + 1
        verdict = apply_turn_contract(
            agent, messages=messages, final_msg={"role": "assistant", "content": "still prose"},
            tool_calls_this_turn=1,
        )
        assert verdict.decision == ESCAPE and verdict.reprompt is False and verdict.final_response is None
        assert et.read_turn_contract_stats() == {"rejected": MAX_TURN_CONTRACT_REJECTIONS, "escaped": 1}

    def test_off_means_pass_through(self, tmp_path, monkeypatch):
        from agent.turn_final_response_contract import apply_turn_contract

        agent = self._agent(tmp_path, monkeypatch)
        agent._turn_contract_enabled = False
        verdict = apply_turn_contract(agent, messages=self._rows(), final_msg={"role": "assistant", "content": "x"},
                                      tool_calls_this_turn=1)
        assert verdict.enabled is False and verdict.decision is None and verdict.reprompt is False


class TestFinishTextResponseWiring:
    """The wiring regression (2026-11-13): the close branch was extracted out of
    ``finish_text_response`` into ``turn_final_response_contract.apply_turn_contract``, and the
    CALL was then dropped with the promise-gate retirement (7dcaba6c004). Every test above
    drives the contract directly, so the decision table stayed green while production lost the
    reply: the close was recorded on the agent and never read, and the trailing prose (or an
    empty bubble) was what the operator saw. These drive ``finish_text_response`` itself.
    """

    _PROSE = "Lane's green and moving. Verdict up top, details in the reply."
    _SUMMARY = "**Lane is green.** Console SERVING, 82 cards closed today."

    @staticmethod
    def _agent(monkeypatch, tmp_path, *, enabled=True, payload=None):
        from agent import end_turn as et

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "tc.json")
        import types

        return types.SimpleNamespace(
            model="m", provider="p", quiet_mode=True, log_prefix="", api_mode="chat_completions",
            valid_tool_names={"terminal"},
            _turn_contract_enabled=enabled,
            _turn_contract_rejections=0, _turn_continuations=0,
            _turn_continuations_budget=MAX_TURN_CONTINUATIONS,
            _end_turn_payload=payload,
            _turn_continuations_budget_at_init=None,
            _stall_guards=True,
            _interrupt_requested=False,
            _session_messages=None,
            _empty_content_retries=0, _thinking_prefill_retries=0,
            _dropped_toolcall_retries=0, _mute_post_response=False,
            _emit_diagnostic_status=lambda *a, **k: None,
            _has_content_after_think_block=lambda text: bool(text),
            _extract_reasoning=lambda _m: None,
            _strip_think_blocks=lambda text: text,
            _emit_pending_fallback_notice=lambda: None,
            _clear_status_buffer=lambda: None,
            _looks_like_codex_intermediate_ack=lambda **k: False,
            _build_assistant_message=lambda _am, reason: {
                "role": "assistant", "content": TestFinishTextResponseWiring._PROSE,
            },
            _persist_session=lambda *a, **k: None,
            _flush_messages_to_session_db=lambda *a, **k: None,
            _emit_interim_assistant_message=lambda *a, **k: None,
            _cleanup_task_resources=lambda *a, **k: None,
            _safe_print=lambda *a, **k: None,
            _vprint=lambda *a, **k: None,
        )

    @staticmethod
    def _isolate(monkeypatch):
        """Cut the collaborators that need a live turn: only the contract block is under test."""
        import types as _types

        from agent import turn_final_response as tfr
        from agent import turn_finalizer as tf

        monkeypatch.setattr(tfr, "_recover_marker_reply", lambda *a, **k: None)
        monkeypatch.setattr(tfr, "publish_held_final_row", lambda *a, **k: None)
        monkeypatch.setattr(
            tfr, "apply_stop_gates",
            lambda agent, final_msg, **k: _types.SimpleNamespace(
                continue_turn=False, final_response=k.get("final_response"),
                pending_verification_response=None,
                pending_verification_response_previewed=None,
            ),
        )
        monkeypatch.setattr(tf, "apply_llm_output_transform", lambda agent, text, **k: (text, False, None))

    @staticmethod
    def _rows():
        return [
            {"role": "user", "content": "hey hows the PS5 work going?"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "ok"},
        ]

    def _run(self, agent, messages):
        import types as _types

        from agent.turn_final_response import finish_text_response

        return finish_text_response(
            agent,
            assistant_message=_types.SimpleNamespace(content=self._PROSE, tool_calls=None),
            response=None, finish_reason="stop", messages=messages,
            api_messages=messages, conversation_history=[], api_call_count=3,
            user_message="hey hows the PS5 work going?", active_system_prompt="s",
            final_response=self._PROSE, _turn_exit_reason=None,
            _preflight_compression_blocked=False, codex_ack_continuations=0,
            truncated_response_parts=[], length_continue_retries=0,
            _pending_verification_response=None,
            _pending_verification_response_previewed=None, effective_task_id=None,
        )

    def test_a_close_delivers_the_summary_not_the_trailing_prose(self, tmp_path, monkeypatch):
        from agent.end_turn import normalize_payload

        self._isolate(monkeypatch)
        agent = self._agent(
            monkeypatch, tmp_path,
            payload=normalize_payload("done", self._SUMMARY, []),
        )
        messages = self._rows()

        verdict = self._run(agent, messages)

        assert verdict.action == "break"
        assert verdict.final_response == self._SUMMARY
        assert messages[-1]["role"] == "assistant"
        assert messages[-1]["content"] == self._SUMMARY, (
            "the summary must be the stored row: that is what every surface renders"
        )
        assert self._PROSE not in messages[-1]["content"]
        assert agent._end_turn_payload is None

    def test_prose_after_tool_use_is_reprompted_under_the_contract(self, tmp_path, monkeypatch):
        self._isolate(monkeypatch)
        agent = self._agent(monkeypatch, tmp_path, payload=None)
        messages = self._rows()

        verdict = self._run(agent, messages)

        assert verdict.action == "continue"
        assert verdict.final_response is None
        assert messages[-1]["role"] == "user" and messages[-1]["_turn_contract_nudge"] is True
        assert agent._turn_contract_rejections == 1

    def test_contract_off_still_delivers_the_prose(self, tmp_path, monkeypatch):
        self._isolate(monkeypatch)
        agent = self._agent(monkeypatch, tmp_path, enabled=False, payload=None)
        messages = self._rows()

        verdict = self._run(agent, messages)

        assert verdict.action == "break"
        assert verdict.final_response == self._PROSE
        assert messages[-1]["content"] == self._PROSE


class TestRejectedDraftIsNotDurable:
    """A REJECTed prose ending (and its nudge row) must not reach state.db: the close's summary is
    the reply, so persisting the draft too stored the same answer twice (134 rows / 120 sessions
    by 2026-12-07)."""

    def test_the_rejected_draft_and_its_nudge_are_ephemeral(self):
        from session_rules.turns import _is_ephemeral_scaffolding

        draft = {"role": "assistant", "content": "Here is the answer.", "_turn_contract_nudge": True}
        nudge = {"role": "user", "content": "nudge", "_turn_contract_nudge": True}
        assert _is_ephemeral_scaffolding(draft)
        assert _is_ephemeral_scaffolding(nudge)

    def test_the_nudge_is_user_role_scaffolding_for_compression(self):
        try:  # the release's compaction move; older trees keep the module at the old path
            from agent.compaction._scaffolding import is_user_role_scaffolding
        except ImportError:
            from agent.conversation_compression_scaffolding import is_user_role_scaffolding

        assert is_user_role_scaffolding({"role": "user", "content": "x", "_turn_contract_nudge": True})

    def test_every_loop_scaffolding_flag_is_also_non_durable(self):
        # The loop pops these rows from `messages` at turn end; persistence keeps its own copy of
        # the list. A flag known to the loop but not to persistence is committed to state.db —
        # the bug that stored every rejected end_turn draft twice.
        from agent.turn_final_response import _EPHEMERAL_SCAFFOLDING_FLAGS as loop_flags
        from session_rules.turns import _EPHEMERAL_SCAFFOLDING_FLAGS as durable_flags

        assert set(loop_flags) <= set(durable_flags)


class TestMidTurnClose:
    """An ``end_turn`` payload recorded in a tool round — the model called end_turn and then
    kept calling tools (the mid-turn steer: wait released, end_turn(answer), wait again) — is
    judged at the end of that round. Held to a text-only ending it was overwritten by the
    next end_turn, so the answer the operator was owed never reached them (2026-12-29
    00:06:44, "Why would I boot back to macOS?")."""

    @staticmethod
    def _agent(tmp_path, monkeypatch):
        import types

        from agent import end_turn as et

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "tc.json")
        agent = types.SimpleNamespace(
            _turn_contract_enabled=True, _turn_contract_rejections=0,
            _turn_continuations=0, _turn_continuations_budget=MAX_TURN_CONTINUATIONS,
            model="m", provider="p", statuses=[],
        )
        agent._emit_diagnostic_status = agent.statuses.append
        agent.interims = []
        agent._emit_interim_assistant_message = lambda msg: agent.interims.append(msg.get("content"))
        return agent

    @staticmethod
    def _rows(*extra):
        return [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "terminal", "content": "ok"},
            *extra,
        ]

    @staticmethod
    def _verdict(messages):
        from agent.turn_tool_round import ToolRoundVerdict

        return ToolRoundVerdict(
            action="continue", messages=messages, conversation_history=[], active_system_prompt="",
            compression_attempts=0, final_response=None, failed=False, _turn_exit_reason=None,
            truncated_tool_call_retries=0, current_turn_user_idx=0,
        )

    def test_a_mid_turn_done_close_is_the_reply(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_mid_turn_close

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(status="done", summary="You wouldn't — I only floated it.", open_items=[], agent=agent)
        messages = self._rows()
        verdict = apply_mid_turn_close(agent, messages=messages, verdict=self._verdict(messages))
        assert verdict.action == "break"
        assert verdict.final_response == "You wouldn't — I only floated it."
        assert verdict._turn_exit_reason == "text_response(finish_reason=stop)"
        assert end_turn_payload(agent) is None          # consumed, cannot leak into a later close
        assert agent.interims == []                      # the reply is delivered, not interim text
        assert et.read_turn_contract_stats() == {"closed": 1}

    def test_a_mid_turn_deferred_close_hands_back_and_shows_its_summary(self, tmp_path, monkeypatch):
        from agent import end_turn as et
        from agent.turn_final_response_contract import apply_mid_turn_close

        agent = self._agent(tmp_path, monkeypatch)
        end_turn_tool(
            status="deferred", summary="Yes — those are firmware not shipped in the image.",
            open_items=[{"item": "Finish the drm_aurora.ko build", "owner": "agent"}], agent=agent,
        )
        messages = self._rows()
        base = self._verdict(messages)
        verdict = apply_mid_turn_close(agent, messages=messages, verdict=base)
        assert verdict is base and verdict.action == "continue" and verdict.final_response is None
        assert end_turn_payload(agent) is None
        # The answer the model wrote into the tool call is shown now, as interim commentary.
        assert agent.interims == [render_summary({"status": "deferred",
                                                  "summary": "Yes — those are firmware not shipped in the image.",
                                                  "open_items": [{"item": "Finish the drm_aurora.ko build",
                                                                  "owner": "agent", "needs": None}],
                                                  "blocker": None})]
        assert "Yes — those are firmware" in agent.interims[0]
        assert messages[-1]["role"] == "user" and messages[-1]["_turn_contract_nudge"] is True
        assert "1. Finish the drm_aurora.ko build" in messages[-1]["content"]
        assert et.read_turn_contract_stats() == {"continued": 1}

    def test_no_pending_payload_is_a_no_op(self, tmp_path, monkeypatch):
        from agent.turn_final_response_contract import apply_mid_turn_close

        agent = self._agent(tmp_path, monkeypatch)
        messages = self._rows()
        before = [dict(m) for m in messages]
        base = self._verdict(messages)
        assert apply_mid_turn_close(agent, messages=messages, verdict=base) is base
        assert messages == before
        assert agent.interims == []


class TestMidTurnCloseWiring:
    """``run_tool_round`` judges an ``end_turn`` payload the tools it ran left behind: a STOP
    close breaks the turn with the summary as the reply, a WORK_OPEN close continues with the
    nudge and shows the summary as interim commentary."""

    @staticmethod
    def _agent(tmp_path, monkeypatch):
        import types

        from agent import end_turn as et

        monkeypatch.setattr(et, "STATS_PATH", tmp_path / "tc.json")
        agent = types.SimpleNamespace(
            quiet_mode=True, log_prefix="", verbose_logging=False, provider="p", model="m",
            session_id="s1", valid_tool_names={"end_turn"}, _tool_guardrail_halt_decision=None,
            stream_delta_callback=None, _turn_contract_enabled=True, _turn_contract_rejections=0,
            _turn_continuations=0, _turn_continuations_budget=MAX_TURN_CONTINUATIONS, statuses=[],
        )
        agent._emit_diagnostic_status = agent.statuses.append
        agent.interims = []
        agent._emit_interim_assistant_message = lambda msg: (
            agent.interims.append(msg.get("content")) if str(msg.get("content") or "").strip() else None)
        agent._deduplicate_tool_calls = lambda calls: calls
        agent._cap_delegate_task_calls = lambda calls: calls
        agent._flush_messages_to_session_db = lambda messages, history: True
        agent._touch_activity = lambda note: None
        return agent

    def _run(self, agent, monkeypatch, payload):
        import inspect
        from contextlib import nullcontext
        from types import SimpleNamespace

        try:  # the release's compaction move; older trees keep the module at the old path
            import agent.compaction.prepared_compaction as prepared
        except ImportError:
            import agent.prepared_compaction as prepared
        import agent.tool_attempts as attempts
        import agent.turn_tool_round as round_module
        import hermes_cli.observability.shared_metrics_harness as metrics

        monkeypatch.setattr(round_module, "validate_tool_calls",
                            lambda *a, **k: SimpleNamespace(action="ok", mixed_invalid_batch=False))
        monkeypatch.setattr(round_module, "repair_turn_tool_ids", lambda *a, **k: None)
        monkeypatch.setattr(round_module, "stage_tool_call_message", lambda agent, **k: (
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "end_turn", "arguments": "{}"}}]},
            False))
        monkeypatch.setattr(round_module, "compress_after_tool_results", lambda agent, **k: SimpleNamespace(
            messages=k["messages"], active_system_prompt="", conversation_history=[],
            compression_attempts=0, final_response=None, turn_exit_reason=None,
            current_turn_user_idx=0, end_turn=False))
        monkeypatch.setattr(prepared, "maybe_prepare", lambda *a, **k: None)
        monkeypatch.setattr(attempts, "record_tool_attempts", lambda *a, **k: nullcontext())
        monkeypatch.setattr(metrics, "finish_tool_round", lambda *a, **k: None)

        def _execute(assistant_message, messages, task_id, api_call_count):
            end_turn_tool(**payload, agent=agent)
            messages.append({"role": "tool", "tool_call_id": "c1", "name": "end_turn", "content": "{}"})
        agent._execute_tool_calls = _execute

        messages = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c0", "type": "function", "function": {"name": "terminal", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c0", "name": "terminal", "content": "ok"},
        ]
        call = SimpleNamespace(id="c1", type="function",
                               function=SimpleNamespace(name="end_turn", arguments="{}"))
        extra = {}
        if "turn_compaction_guard" in inspect.signature(round_module.run_tool_round).parameters:
            # the release's in-turn convergence guard: an open, idle guard pauses nothing
            extra["turn_compaction_guard"] = SimpleNamespace(paused=False, observe_tool_rows=lambda rows: None)
        verdict = round_module.run_tool_round(
            agent, assistant_message=SimpleNamespace(content="", tool_calls=[call]),
            finish_reason="tool_calls", messages=messages, conversation_history=[],
            api_call_count=2, effective_task_id="t", user_message="go", system_message="",
            active_system_prompt="", compression_attempts=0, max_compression_attempts=1,
            final_response=None, failed=False, _turn_exit_reason=None, truncated_tool_call_retries=0,
            current_turn_user_idx=0, **extra,
        )
        return verdict, messages

    def test_a_mid_turn_done_close_breaks_the_turn_with_the_summary(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)
        verdict, _messages = self._run(agent, monkeypatch,
                                       {"status": "done", "summary": "You wouldn't — I floated it.", "open_items": []})
        assert verdict.action == "break"
        assert verdict.final_response == "You wouldn't — I floated it."
        assert verdict._turn_exit_reason == "text_response(finish_reason=stop)"
        assert agent.interims == []
        assert end_turn_payload(agent) is None

    def test_a_mid_turn_deferred_close_continues_and_shows_its_summary(self, tmp_path, monkeypatch):
        agent = self._agent(tmp_path, monkeypatch)
        verdict, messages = self._run(agent, monkeypatch, {
            "status": "deferred", "summary": "Yes — firmware not shipped.",
            "open_items": [{"item": "Finish the build", "owner": "agent"}]})
        assert verdict.action == "continue"
        assert verdict.final_response is None
        assert agent.interims and "Yes — firmware not shipped." in agent.interims[0]
        assert messages[-1]["role"] == "user" and messages[-1]["_turn_contract_nudge"] is True
        assert "1. Finish the build" in messages[-1]["content"]
        assert end_turn_payload(agent) is None
