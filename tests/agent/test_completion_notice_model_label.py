"""Completion notices report the model a child ACTUALLY ran on.

The notice used to print the model the task was DISPATCHED with, so a child
that silently failed over to another provider's model was reported as if it ran
on its configured model.  ``_result_model_label`` resolves the live post-failover
identity (agent/failover_state.py), and a heterogeneous batch names each task's
model inline.
"""

from __future__ import annotations

from agent.completion_notices.rendering import (
    _batch_model_label,
    _batch_task_models,
    _format_async_delegation,
    _format_batch_delegation,
    _preamble,
    _single_completion_model_label,
)


def _role_model_line(text: str) -> str:
    return next(line for line in text.splitlines() if line.startswith("Role:"))


def test_single_completion_renders_the_post_failover_model():
    evt = {
        "delegation_id": "dlg-1", "completed_at": 1000.0, "status": "completed",
        "summary": "done", "goal": "g", "role": "leaf",
        "model": "glm-5.3", "fallback_active": True, "primary_model": "claude-opus-5",
    }
    assert _single_completion_model_label(evt) == "⚠ glm-5.3 (fallback from claude-opus-5)"
    assert "Model: ⚠ glm-5.3 (fallback from claude-opus-5)" in _format_async_delegation(evt)


def test_single_completion_without_failover_keeps_the_bare_slug():
    evt = {"delegation_id": "dlg-2", "completed_at": 1000.0, "status": "completed",
           "summary": "done", "goal": "g", "model": "glm-5.3"}
    assert _single_completion_model_label(evt) == "glm-5.3"
    assert "Model: glm-5.3" in _format_async_delegation(evt)


def test_batch_header_and_per_task_wall_name_a_heterogeneous_mix():
    results = [
        {"task_index": 0, "status": "completed", "summary": "a", "model": "m-one"},
        {"task_index": 1, "status": "completed", "summary": "b", "model": "m-two"},
    ]
    evt = {
        "delegation_id": "dlg-3", "completed_at": 1000.0, "is_batch": True,
        "results": results, "goals": ["g0", "g1"], "model": "m-one",
    }
    task_models = _batch_task_models(results)
    assert task_models == {0: "m-one", 1: "m-two"}
    assert _batch_model_label(task_models, "m-one") == "m-one (batch default; per-task varies)"
    text = _format_batch_delegation(evt, "dlg-3", 1000.0)
    assert "Model: m-one (batch default; per-task varies)" in text
    assert ", model=m-one" in text          # every task names its model when the mix is heterogeneous
    assert ", model=m-two" in text


def test_batch_of_one_model_keeps_the_plain_header():
    results = [
        {"task_index": 0, "status": "completed", "summary": "a", "model": "m-one"},
        {"task_index": 1, "status": "completed", "summary": "b", "model": "m-one"},
    ]
    task_models = _batch_task_models(results)
    assert _batch_model_label(task_models, "m-one") is None
    text = _format_batch_delegation(
        {"delegation_id": "dlg-4", "completed_at": 1000.0, "is_batch": True,
         "results": results, "goals": ["g0", "g1"], "model": "m-one"},
        "dlg-4", 1000.0,
    )
    assert "Model: m-one" in text
    assert "per-task varies" not in text
    assert ", model=" not in text


def test_preamble_model_label_overrides_the_dispatch_default():
    lines = _preamble({"role": "leaf", "model": "dispatched"},
                      "T", "I", 1000.0, with_goal=False, model_label="⚠ actual (fallback)")
    assert lines[-1] == "Role: leaf   Model: ⚠ actual (fallback)"
