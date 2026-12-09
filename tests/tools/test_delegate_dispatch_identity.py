"""The dispatched persona/profile identity of a subagent must be answerable after the fact.

Ported from the fork's ``tests/tools/test_delegate_dispatch_identity.py`` onto
v1.0.0's structure. Two of that file's contracts survive the port and are pinned here:

1. ``_build_child_agent`` stamps ``child._delegate_agent_type`` from the task's
   route label (the model-map ``option`` name; the fork's ``agent_type``) and the
   progress relay carries it with every event.
2. The model-visible result entry carries ``role``/``agent_type`` alongside
   ``model``.

Dropped from the fork test: the per-turn ``conversation turn:`` log contract
(``agent/turn_context.py``) — the fork's extra ``agent_type=%s role=%s`` fields are
an S1 RETIRE unit, so asserting them here would fail on the merged tree.

Why it matters: a PM dispatched a coder-tier task and the only per-child signal
was ``model=glm-5.3 provider=ollama-cloud`` — ambiguous because several routes
share one model. The Desktop composer roster reads the same two fields to render
"model · persona · profile".
"""

import unittest
from unittest.mock import MagicMock, patch

from agent.subagents.progress import _build_child_progress_callback
from agent.subagents.spawn import _build_child_agent, _run_single_child


def _make_parent(depth=0):
    parent = MagicMock()
    parent.base_url = "https://api.openrouter.ai/api/v1"
    parent.api_key = "parent-key"
    parent.provider = "openrouter"
    parent.api_mode = "chat_completions"
    parent.model = "glm-5.3"
    parent.platform = "cli"
    parent.enabled_toolsets = ["terminal", "file"]
    parent.disabled_toolsets = None
    parent.providers_allowed = None
    parent.providers_ignored = None
    parent.providers_order = None
    parent.provider_sort = None
    parent._session_db = None
    parent._delegate_depth = depth
    parent._active_children = []
    parent._active_children_lock = None  # builder guards on lock truthiness
    return parent


def _build(parent, **overrides):
    """Run _build_child_agent with the AIAgent constructor mocked out."""
    kwargs = dict(
        task_index=0,
        goal="test goal",
        context=None,
        toolsets=None,
        model=None,
        max_iterations=10,
        parent_agent=parent,
        task_count=1,
    )
    kwargs.update(overrides)
    with patch("run_agent.AIAgent") as MockAgent:
        MockAgent.return_value = MagicMock()
        _build_child_agent(**kwargs)
        return MockAgent.return_value


class TestDispatchIdentityStash(unittest.TestCase):
    """_build_child_agent stamps WHO the child was dispatched as."""

    @patch("agent.subagents.config._load_config", return_value={})
    def test_route_label_is_stashed_as_agent_type(self, _cfg):
        child = _build(_make_parent(), route_label="sr-coder")
        self.assertEqual(child._delegate_agent_type, "sr-coder")
        self.assertEqual(child._delegate_role, "leaf")

    @patch("agent.subagents.config._load_config", return_value={})
    def test_unlabelled_dispatch_stashes_empty_string(self, _cfg):
        child = _build(_make_parent())
        self.assertEqual(child._delegate_agent_type, "")

    @patch("agent.subagents.config._load_config", return_value={"max_spawn_depth": 2})
    def test_orchestrator_keeps_its_role(self, _cfg):
        parent = _make_parent()
        with patch("agent.subagents.spawn._get_orchestrator_enabled", return_value=True):
            child = _build(parent, role="orchestrator", route_label="mid-coder")
        self.assertEqual(child._delegate_role, "orchestrator")
        self.assertEqual(child._delegate_agent_type, "mid-coder")


class TestProgressRelayIdentity(unittest.TestCase):
    """Every relayed subagent event names the persona and profile it runs as."""

    def _relay(self, **kwargs):
        parent = MagicMock()
        parent._delegate_spinner = None
        parent.tool_progress_callback = MagicMock()
        cb = _build_child_progress_callback(0, "goal", parent, 1, model="glm-5.3", **kwargs)
        return cb

    def test_identity_kwargs_carry_agent_type_and_profile(self):
        cb = self._relay(agent_type="sr-coder", profile="comma-pm")
        identity = cb._identity_kwargs()
        self.assertEqual(identity["agent_type"], "sr-coder")
        self.assertEqual(identity["profile"], "comma-pm")
        self.assertEqual(identity["model"], "glm-5.3")

    def test_identity_kwargs_omit_unset_identity(self):
        cb = self._relay()
        identity = cb._identity_kwargs()
        self.assertNotIn("agent_type", identity)
        self.assertNotIn("profile", identity)

    def test_events_reach_the_parent_callback_with_identity(self):
        cb = self._relay(agent_type="route-reviewer", profile="default")
        parent_cb = cb.parent_cb
        cb("tool.started", "terminal", "ls", {})
        kwargs = parent_cb.call_args.kwargs
        self.assertEqual(kwargs["agent_type"], "route-reviewer")
        self.assertEqual(kwargs["profile"], "default")
        self.assertNotIn("subagent_id", kwargs)  # unset identity is omitted, not sent as None


class TestResultEntryIdentity(unittest.TestCase):
    """The model-visible result entry carries role/agent_type."""

    def _child(self, agent_type="", role="leaf"):
        child = MagicMock()
        child._delegate_agent_type = agent_type
        child._delegate_role = role
        child.model = "glm-5.3"
        child.session_prompt_tokens = 0
        child.session_completion_tokens = 0
        child.session_estimated_cost_usd = 0.0
        child.session_reasoning_tokens = 0
        child.tool_trace = []
        child.session_cost_status = "unknown"
        return child

    def _run(self, child):
        def _run_conversation(*_a, **_k):
            return {"final_response": "done", "completed": True, "api_calls": 1, "messages": []}

        child.run_conversation = _run_conversation
        with patch("agent.subagents.config._load_config", return_value={}):
            return _run_single_child(0, "goal", child, _make_parent())

    def test_success_entry_carries_identity(self):
        entry = self._run(self._child(agent_type="sr-coder", role="leaf"))
        self.assertEqual(entry["role"], "leaf")
        self.assertEqual(entry["agent_type"], "sr-coder")

    def test_success_entry_identity_none_for_untagged_child(self):
        entry = self._run(self._child())
        # role is always stashed by _build_child_agent ("leaf" is the post-degradation default);
        # only agent_type is absent for a bare, persona-less dispatch.
        self.assertEqual(entry["role"], "leaf")
        self.assertIsNone(entry["agent_type"])


if __name__ == "__main__":
    unittest.main()
