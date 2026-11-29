"""``delegation.auto_route.mandatory``: the router chooses, the agent may not.

The auto-route router can only decide for a task the caller left OPEN. An explicit
``agent_type`` is BINDING (2026-10-13), and an explicit ``model`` has always won — so an
agent that names either has, in effect, chosen the delegation role/model itself. The
owner's rule is that it must not be able to: memory cannot enforce that, code can.

These are behavior contracts through the REAL ``_resolve_task_routes`` and the real
router (``_classify``, the LLM boundary, is the only stub):

* mandatory + an explicit role / model / provider → the WHOLE batch is refused before
  the classifier runs, and the error names the setting, the offending field+value and
  the allowed form (``agent_type="auto"``, or omit).
* mandatory + ``agent_type="auto"`` or no choice at all → proceeds and the router runs.
* mandatory + a role listed in ``mandatory_allow`` → proceeds with that role (the
  owner's escape hatch, so "use model X for this review" keeps working).
* mandatory OFF → today's behavior unchanged: an explicit role is binding.
* the caller argument is what separates the agent-facing path from internal callers;
  an internal caller keeps its deliberately-set route.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

import hermes_cli.personas as ruflo
import tools.delegation_router as dr
from tools.delegate_tool import _resolve_task_routes

PROVIDER = "p-test"
CREDS_MODEL = "m-batch-default"
ROUTED_MODEL = "m-routed-from-classifier"
ROLE_MODEL_MAP = {
    "researcher": "m-light",
    "coder": ROUTED_MODEL,
    "system-architect": "m-deep",
    "mid-coder": "m-mid",
}
ROLE_ENTRY_MAP = {role: {"model": model} for role, model in ROLE_MODEL_MAP.items()}
_GOAL = "Refactor the retry helper to use the new backoff API"


def _cfg(*, mandatory=False, allow=None, enabled=True):
    """delegation cfg with auto-route wired to the fake provider, mandatory as given."""
    auto_route = {
        "enabled": enabled,
        "providers": [PROVIDER],
        "classify_persona": False,
        "mandatory": mandatory,
    }
    if allow is not None:
        auto_route["mandatory_allow"] = list(allow)
    return {"model": CREDS_MODEL, "provider": PROVIDER, "auto_route": auto_route}


def _make_parent(provider=PROVIDER):
    parent = MagicMock()
    parent.provider = provider
    parent.model = "parent-model"
    parent.base_url = None
    parent.api_key = "sk-test"
    parent._delegate_depth = 0
    return parent


@pytest.fixture
def classify_calls(monkeypatch):
    """Stub the classifier; return the list of indices each call was asked about."""
    calls = []

    def _classify(pending, **_kw):
        calls.append([i for i, _ in pending])
        return {i: ("standard", "why", "") for i, _ in pending}

    monkeypatch.setattr(dr, "_classify", _classify)
    monkeypatch.setattr(ruflo, "get_role_model_map", lambda: dict(ROLE_MODEL_MAP))
    monkeypatch.setattr(ruflo, "get_role_entry_map", lambda: dict(ROLE_ENTRY_MAP))
    return calls


def _routes(*, cfg, task=None, caller="agent", call_level=None, tasks=None):
    creds = {
        "model": CREDS_MODEL, "provider": PROVIDER, "base_url": None,
        "api_key": "k", "api_mode": None,
    }
    routes, err = _resolve_task_routes(
        tasks if tasks is not None else [task or {"goal": _GOAL}],
        creds, cfg=cfg, parent_agent=_make_parent(), top_role="leaf",
        roster_warnings=[], caller=caller, call_level=call_level,
    )
    return routes, err


# ── mandatory ON: explicit choices are refused, atomically and before routing ──


def test_explicit_role_refused_with_actionable_message(classify_calls):
    routes, err = _routes(cfg=_cfg(mandatory=True), task={"goal": _GOAL, "agent_type": "mid-coder"})

    assert routes == []
    assert "delegation.auto_route.mandatory" in err
    assert "agent_type='mid-coder' (task 0)" in err
    assert 'agent_type="auto"' in err
    assert "delegation.auto_route.mandatory_allow" in err
    # The gate runs BEFORE classification: a refused batch must not cost a classifier call.
    assert classify_calls == []


@pytest.mark.parametrize("field", ["model", "provider"])
def test_per_task_model_or_provider_refused(classify_calls, field):
    routes, err = _routes(
        cfg=_cfg(mandatory=True), task={"goal": _GOAL, field: "caller-chosen"}
    )

    assert routes == []
    assert f"{field}='caller-chosen' (task 0)" in err
    assert "delegation.auto_route.mandatory" in err
    assert classify_calls == []


@pytest.mark.parametrize("field", ["model", "provider"])
def test_call_level_model_or_provider_refused(classify_calls, field):
    """A call-level value is attributed as such, never silently folded into task 0."""
    routes, err = _routes(
        cfg=_cfg(mandatory=True), call_level={field: "caller-chosen"}
    )

    assert routes == []
    assert f"{field}='caller-chosen' (call-level {field})" in err
    assert classify_calls == []


def test_explicit_model_refused_even_for_an_allowed_role(classify_calls):
    """The escape hatch is role-shaped: an allowed role may not smuggle a model pin."""
    routes, err = _routes(
        cfg=_cfg(mandatory=True, allow=["mid-coder"]),
        task={"goal": _GOAL, "agent_type": "mid-coder", "model": "m-smuggled"},
    )

    assert routes == []
    assert "model='m-smuggled' (task 0)" in err


def test_one_offending_task_refuses_the_whole_batch(classify_calls):
    tasks = [
        {"goal": "Summarize the delegation section of AGENTS.md for the team"},
        {"goal": "Refactor the retry helper", "agent_type": "mid-coder"},
    ]
    routes, err = _routes(cfg=_cfg(mandatory=True), tasks=tasks)

    assert routes == []
    assert "(task 1)" in err
    assert classify_calls == []


# ── mandatory ON: the allowed forms proceed and the router decides ─────────


def test_auto_agent_type_proceeds_and_is_routed(classify_calls):
    routes, err = _routes(
        cfg=_cfg(mandatory=True), task={"goal": _GOAL, "agent_type": "auto"}
    )

    assert err is None
    assert routes[0]["model"] == ROUTED_MODEL
    assert routes[0]["route_info"] is not None
    assert routes[0]["route_info"]["role"] == "coder"
    assert classify_calls


def test_omitted_choice_proceeds_and_is_routed(classify_calls):
    routes, err = _routes(cfg=_cfg(mandatory=True), task={"goal": _GOAL})

    assert err is None
    assert routes[0]["model"] == ROUTED_MODEL
    assert routes[0]["route_info"] is not None
    assert classify_calls


def test_omission_warning_does_not_advise_a_refused_choice(classify_calls):
    """Under mandatory mode the 'pass agent_type=/model=' hint would be a trap."""
    creds = {"model": CREDS_MODEL, "provider": PROVIDER, "base_url": None, "api_key": "k", "api_mode": None}
    warns = []
    _routes_out, err = _resolve_task_routes(
        [{"goal": _GOAL}], creds, cfg=_cfg(mandatory=True), parent_agent=_make_parent(),
        top_role="leaf", roster_warnings=warns, caller="agent",
    )

    assert err is None
    omission = [w for w in warns if "no agent_type= and no model=" in w]
    assert len(omission) == 1, warns
    assert "delegation.auto_route.mandatory is on" in omission[0]
    assert "do not pass a role or a model" in omission[0]


def test_allowed_role_proceeds_with_that_role(classify_calls):
    routes, err = _routes(
        cfg=_cfg(mandatory=True, allow=["mid-coder"]),
        task={"goal": _GOAL, "agent_type": "mid-coder"},
    )

    assert err is None
    assert routes[0]["agent_type"] == "mid-coder"
    assert routes[0]["model"] == "m-mid"


def test_allowed_role_match_is_case_insensitive(classify_calls):
    routes, err = _routes(
        cfg=_cfg(mandatory=True, allow=["Mid-Coder"]),
        task={"goal": _GOAL, "agent_type": "mid-coder"},
    )

    assert err is None
    assert routes[0]["agent_type"] == "mid-coder"


# ── mandatory OFF: today's behavior, unchanged ─────────────────────────────


def test_mandatory_off_keeps_an_explicit_role_binding(classify_calls):
    routes, err = _routes(
        cfg=_cfg(mandatory=False), task={"goal": _GOAL, "agent_type": "mid-coder"}
    )

    assert err is None
    assert routes[0]["agent_type"] == "mid-coder"
    assert routes[0]["model"] == "m-mid"


def test_mandatory_defaults_to_off_when_the_key_is_absent(classify_calls):
    cfg = {"model": CREDS_MODEL, "provider": PROVIDER, "auto_route": {"enabled": True, "providers": [PROVIDER]}}
    routes, err = _routes(cfg=cfg, task={"goal": _GOAL, "agent_type": "mid-coder"})

    assert err is None
    assert routes[0]["agent_type"] == "mid-coder"


# ── the gate is agent-facing only ──────────────────────────────────────────


def test_internal_caller_keeps_its_deliberate_role(classify_calls):
    """The continue/lifecycle path and internal credentials_cfg owners are not gated."""
    routes, err = _routes(
        cfg=_cfg(mandatory=True), task={"goal": _GOAL, "agent_type": "mid-coder"},
        caller="internal",
    )

    assert err is None
    assert routes[0]["agent_type"] == "mid-coder"
    assert routes[0]["model"] == "m-mid"


def test_internal_caller_keeps_a_deliberate_model(classify_calls):
    routes, err = _routes(
        cfg=_cfg(mandatory=True), task={"goal": _GOAL, "model": "m-internal"},
        caller="internal",
    )

    assert err is None
    assert routes[0]["model"] == "m-internal"


# ── end-to-end through the real delegate_task entry ────────────────────────
# The routing-level tests above prove the decision; these prove the tool actually
# refuses before it builds or dispatches anything, and that call-level values are
# attributed to the call rather than to task 0 (where batch seeding copies them).

_G0 = "first real task with enough length"
_G1 = "second real task with enough length"
_E2E_CREDS = {
    "model": "claude-sonnet-5", "provider": "anthropic", "base_url": None,
    "api_key": "sk-test", "api_mode": None,
}


def _dispatch_e2e(tasks=None, *, cfg=None, routes=None, **kwargs):
    from tools.delegate_tool_routes import TaskRoute
    from tools.delegate_tool import delegate_task

    captured = []

    def _fake_build(**kw):
        captured.append({
            "task_index": kw.get("task_index"), "agent_type": kw.get("agent_type"),
            "model": kw.get("model"), "role": kw.get("role"),
        })
        child = MagicMock()
        child.model = kw.get("model")
        return child

    def _route_all(task_list, _cfg, _parent):
        return [TaskRoute(creds=dict(_E2E_CREDS), routing_cfg={}) for _ in task_list], None

    delegation_cfg = cfg if cfg is not None else {
        "model": "claude-sonnet-5", "provider": "anthropic",
        "auto_route": {"enabled": True, "providers": ["anthropic"], "mandatory": True},
    }
    parent = MagicMock()
    parent.model = "PARENT-MODEL"
    parent.provider = "anthropic"
    parent.base_url = None
    parent.api_key = "sk-test"
    parent._delegate_depth = 0

    with patch("tools.delegate_tool_config._load_config", return_value=dict(delegation_cfg)), \
         patch("tools.delegate_tool_routes.resolve_task_routes", side_effect=_route_all), \
         patch("tools.delegate_tool_routes.route_for_config",
               return_value=TaskRoute(creds=dict(_E2E_CREDS), routing_cfg={})), \
         patch("hermes_cli.personas.get_role_model_map",
               return_value={"mid-coder": "m-mid", "coder": "m-coder"}), \
         patch("hermes_cli.personas.get_role_entry_map",
               return_value={"mid-coder": {"model": "m-mid"}}), \
         patch("tools.delegation_router.route_task_models", return_value=dict(routes or {})), \
         patch("tools.delegate_tool._build_child_preserving_parent_tools", side_effect=_fake_build), \
         patch("tools.async_delegation.dispatch_async_delegation_batch",
               return_value={"status": "dispatched", "delegation_id": "d"}) as dispatch_mock:
        result = delegate_task(tasks=tasks, parent_agent=parent, background=True, **kwargs)
    return json.loads(result), captured, dispatch_mock


def test_tool_refuses_call_level_agent_type_before_any_child():
    result, captured, dispatch = _dispatch_e2e(tasks=[{"goal": _G0}], agent_type="mid-coder")

    assert "delegation.auto_route.mandatory" in result["error"]
    assert "agent_type='mid-coder' (call-level agent_type)" in result["error"]
    assert 'agent_type="auto"' in result["error"]
    assert captured == []
    dispatch.assert_not_called()


def test_tool_refuses_one_offending_task_atomically():
    result, captured, dispatch = _dispatch_e2e(tasks=[
        {"goal": _G0},
        {"goal": _G1, "model": "claude-opus-5"},
    ])

    assert "model='claude-opus-5' (task 1)" in result["error"]
    assert captured == []
    dispatch.assert_not_called()


def test_tool_refuses_call_level_model():
    result, captured, _dispatch_mock = _dispatch_e2e(
        tasks=[{"goal": _G0}], model="claude-opus-5"
    )

    assert "model='claude-opus-5' (call-level model)" in result["error"]
    assert captured == []


def test_tool_refuses_a_per_task_provider():
    result, captured, _dispatch_mock = _dispatch_e2e(tasks=[
        {"goal": _G0, "provider": "anthropic"},
    ])

    assert "provider='anthropic' (task 0)" in result["error"]
    assert captured == []


def test_tool_lets_the_router_decide_for_auto():
    result, captured, _dispatch_mock = _dispatch_e2e(
        tasks=[{"goal": _G0}], agent_type="auto",
        routes={0: {"tier": "standard", "role": "coder", "model": "m-routed", "reason": "why"}},
    )

    assert "error" not in result
    assert len(captured) == 1
    # tier 'standard' -> role 'coder' -> its model_by_role model: the router decided.
    assert captured[0]["model"] == "m-coder"


def test_tool_lets_the_router_decide_when_no_choice_is_stated():
    result, captured, _dispatch_mock = _dispatch_e2e(
        tasks=[{"goal": _G0}],
        routes={0: {"tier": "standard", "role": "coder", "model": "m-routed", "reason": "why"}},
    )

    assert "error" not in result
    assert captured[0]["model"] == "m-coder"


def test_tool_keeps_an_explicit_role_binding_when_mandatory_is_off():
    cfg = {
        "model": "claude-sonnet-5", "provider": "anthropic",
        "auto_route": {"enabled": True, "providers": ["anthropic"], "mandatory": False},
    }
    result, captured, _dispatch_mock = _dispatch_e2e(
        tasks=[{"goal": _G0}], cfg=cfg, agent_type="mid-coder"
    )

    assert "error" not in result
    assert captured[0]["agent_type"] == "mid-coder"
    assert captured[0]["model"] == "m-mid"


def test_tool_spawns_normally_for_an_internal_credentials_cfg_caller():
    """The system caller path (/review-style credentials_cfg owner) is not gated."""
    result, captured, _dispatch_mock = _dispatch_e2e(
        tasks=[{"goal": _G0}], agent_type="mid-coder",
        credentials_cfg={"model": "review-model", "provider": "anthropic"},
    )

    assert "error" not in result
    assert captured[0]["agent_type"] == "mid-coder"

