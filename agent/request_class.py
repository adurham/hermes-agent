"""Explicit request class for a local inference lane (opt-in per provider, off unless configured).

A provider entry may name a header (``request_class_header: X-MLX-Class``) that tells the endpoint WHO a request is for, so a
shared local server can admit a human's turn ahead of a job nobody is waiting on instead of guessing from ``stream``:

    interactive  a human is waiting on this turn (CLI/TUI/chat-platform entry points only)
    normal       a job with a deadline that no human watches (memory extraction, cron, unknown work)
    background   nobody waits (post-turn review fork, delegated child, cache warming, titles)

Fail-closed: nothing is ``interactive`` unless it is a top-level agent on a human platform, and a call can never be
more urgent than the agent that made it (an aux call inside a review fork is background whatever its task).
Hermes never sends the header to an endpoint that did not ask for one.
"""

from __future__ import annotations

import contextvars
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

CLASSES = ("background", "normal", "interactive")           # ascending urgency
_RANK = {name: i for i, name in enumerate(CLASSES)}

# Platforms where a person is typing and waiting. Everything else (cron, subagent, batch, webhook, api_server, relay...) is not.
HUMAN_PLATFORMS = frozenset({
    "cli", "tui", "desktop", "local", "telegram", "discord", "slack", "signal", "whatsapp", "whatsapp_cloud", "matrix",
    "mattermost", "sms", "email", "bluebubbles", "weixin",
})

# Auxiliary tasks. A task listed ``interactive`` blocks a live user turn, but is still capped by the agent that made the call.
AUX_TASK_CLASS = {
    "memory_extraction": "normal",
    "background_review": "background", "cache_warm": "background", "title_generation": "background", "curator": "background",
    "plugin_fork": "background", "moa_reference": "background", "moa_aggregator": "background", "consult": "background",
    "compression": "interactive", "vision": "interactive", "session_search": "interactive", "approval": "interactive",
    "mcp": "interactive", "voice_chat": "interactive", "plugin_side_question": "interactive",
}

_AMBIENT: contextvars.ContextVar[str] = contextvars.ContextVar("hermes_request_class", default="")
_WARNED_TASKS: set[str] = set()


def _lower(a: str, b: str) -> str:
    return a if _RANK[a] <= _RANK[b] else b


def class_for_agent(agent: Any) -> str:
    """The class of the turns an agent runs. An explicit ``agent._request_class`` wins (review forks set it)."""
    explicit = getattr(agent, "_request_class", None)
    if explicit in _RANK:
        return explicit
    if getattr(agent, "_delegate_depth", 0):
        return "background"        # a delegated child is a long multi-turn loop, not a human turn; measured before it gets more
    platform = str(getattr(agent, "platform", "") or "").strip().lower()
    return "interactive" if platform in HUMAN_PLATFORMS else "normal"


def set_ambient_class(value: str) -> None:
    """Bind the running agent's class to this context so the auxiliary calls it makes inherit it (never raises)."""
    _AMBIENT.set(value if value in _RANK else "")


def class_for_aux(task: Optional[str]) -> str:
    """Class of an auxiliary call: the task's own class, capped by the owning agent's class (``normal`` when there is none)."""
    key = (task or "").strip().lower()
    own = AUX_TASK_CLASS.get(key)
    if own is None:
        own = "normal"
        if key not in _WARNED_TASKS and len(_WARNED_TASKS) < 64:
            _WARNED_TASKS.add(key)
            logger.info("request class: auxiliary task %r has no class mapping; sending 'normal'", key or "<none>")
    return _lower(own, _AMBIENT.get() or "normal")


def merge_request_class_header(kwargs: dict[str, Any], base_url: Optional[str], request_class: str) -> dict[str, Any]:
    """Add the provider's request-class header to ``kwargs["extra_headers"]`` (in place) when the route declares one.
    A caller-pinned header of the same name (any case) wins; routes that did not opt in are untouched."""
    if request_class not in _RANK or not base_url:
        return kwargs
    try:
        from hermes_cli.config_providers import get_custom_provider_request_class_header
        header = get_custom_provider_request_class_header(str(base_url))
    except Exception:
        return kwargs
    if not header:
        return kwargs
    existing = kwargs.get("extra_headers")
    merged = dict(existing) if isinstance(existing, dict) else {}
    if not any(str(k).lower() == header.lower() for k in merged):
        merged[header] = request_class
    kwargs["extra_headers"] = merged
    return kwargs
