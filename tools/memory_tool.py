#!/usr/bin/env python3
"""Memory Tool - persistent curated memory (MEMORY.md = agent notes, USER.md = user
profile). Both enter the system prompt as a FROZEN snapshot at session start;
mid-session writes hit disk but never change the prompt (prefix cache intact).
Single `memory` tool: add/patch/remove or a batch `operations` list."""

import copy
import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from hermes_constants import get_hermes_home
from collections.abc import Callable
from typing import Dict, Any, List, Optional, Tuple

from utils import is_truthy_value
from tools.registry import no_cache_check_fn

# fcntl is Unix-only; Windows uses msvcrt. MemoryStore reads both lazily from
# this module (tests patch ``memory_tool.fcntl``).
msvcrt = None
try:
    import fcntl
except ImportError:
    fcntl = None
    try:
        import msvcrt
    except ImportError:
        pass

logger = logging.getLogger(__name__)

# One tool-definition pass must use ONE config decision for availability and the
# dynamic target schema: the check_fn result flows to the immediately following
# dynamic_schema_overrides call; ContextVar isolates concurrent profile builds.
_memory_surface_flags: ContextVar[Optional[tuple[bool, bool]]] = ContextVar("memory_surface_flags", default=None)


def get_memory_dir() -> Path:
    """Profile-scoped memories dir, resolved per call (HERMES_HOME may switch after import)."""
    return get_hermes_home() / "memories"


from tools.memory_tool_store import (
    ENTRY_DELIMITER, FAILURE_CLASS, MEMORY_BLOCK_HEADERS, PATCH_DROP_HINT, MemoryStore, _scan_memory_content)


# FORK: warm-tier status block for the system prompt. Upstream extracted MemoryStore into
# tools/memory_tool_store.py, which has no knowledge of the fork's warm tier, so the fork's
# ``format_for_system_prompt("warm_status")`` extension is re-homed here as a thin override
# rather than by editing the extracted upstream module (keeps the fork delta in one file).
# Consumer: agent/system_prompt.py's warm-status block.
def _format_warm_status() -> Optional[str]:
    """Return a one-line warm-tier status block for the system prompt.

    Returns ``None`` when the warm tier is empty or unavailable — callers append the
    result conditionally so the system prompt stays clean for users who haven't migrated.

    Also ``None`` when ``memory.provider: holographic`` is registered: the provider
    contributes its own "# Holographic Memory" block over the very same facts, and
    advertising both would tell the model it has two memories when it has one.
    """
    try:
        from tools.memory_warm import get_warm_store, holographic_provider_is_registered
        if holographic_provider_is_registered():
            return None
        n = get_warm_store().count()
    except Exception:
        return None
    if n <= 0:
        return None
    return (
        "══════════════════════════════════════════════\n"
        f"WARM MEMORY: {n} facts indexed (search-only)\n"
        "══════════════════════════════════════════════\n"
        "Search via memory(action=\"recall\", query=\"...\") when the "
        "user references something cross-session, you suspect related "
        "context exists, or you're debugging a system covered in prior "
        "notes. ~50 tokens per call. Default tier for new entries is "
        "\"warm\" — use tier=\"hot\" only for facts that must influence "
        "every turn (user preferences, recurring corrections)."
    )


def _format_for_system_prompt(self, target: str) -> Optional[str]:
    """Frozen load-time snapshot (NOT live state — mid-session writes don't touch it,
    preserving the prefix cache); None if empty. Special target ``"warm_status"`` (fork)
    returns the warm-tier one-liner, which is safe to include every turn."""
    if target == "warm_status":
        return _format_warm_status()
    return self._system_prompt_snapshot.get(target, "") or None


MemoryStore.format_for_system_prompt = _format_for_system_prompt


def _get_warm_store_or_error():
    """Return the warm-tier store, or a ``tool_error`` JSON if unavailable.

    Refuses when ``memory.provider: holographic`` is registered. Both paths open the
    SAME ``memory_store.db`` and the SAME rows, so serving both to the model gives it
    two names for one memory (``memory(tier="warm", ...)`` and ``fact_store``) and it
    will double-write, or rate through one surface what it recalled through the other.
    The provider wins because it strictly dominates: search, probe, related, reason,
    contradict, plus automatic ``MemoryManager.prefetch_all`` push.

    Internal fork plumbing (hot-tier-audit demote, LLM extraction, session-pin,
    auto-feedback) deliberately bypasses this gate by calling ``get_warm_store()``
    directly — those are this process's own writes over shared rows, not a rival
    surface exposed to the model.
    """
    try:
        from tools.memory_warm import get_warm_store, holographic_provider_is_registered
        if holographic_provider_is_registered():
            return None, tool_error(
                "Warm-tier actions are disabled because memory.provider is set to "
                "'holographic', which serves the same facts through fact_store / "
                "fact_feedback (with entity probe, structural related, multi-entity "
                "reason and contradiction checks). Use those instead. Hot-tier "
                "memory actions are unaffected.",
                success=False,
            )
        return get_warm_store(), None
    except Exception as e:
        return None, tool_error(
            f"Warm-tier memory unavailable: {e}. Hot-tier writes still work.",
            success=False,
        )


@dataclass(frozen=True)
class _WarmArgs:
    """The model's arguments for one warm-tier action, as ``_handle_warm_action`` got them."""

    query: Optional[str]
    content: Optional[str]
    old_text: Optional[str]
    top_k: Optional[int]
    category: Optional[str]
    tags: Optional[str]
    fact_id: Optional[int]
    helpful: Optional[bool]
    target: Optional[str]
    hot_store: Optional[MemoryStore]


# Each warm action handler returns its result dict, or a finished error JSON string.
_WarmResult = dict[str, Any] | str


def _warm_add(warm, a: _WarmArgs) -> _WarmResult:
    if not a.content:
        return tool_error("content is required for warm add.", success=False)
    # Warm-tier content is also injected as recall results, so the same
    # injection-safety scan applies.
    scan_error = _scan_memory_content(a.content)
    if scan_error:
        return tool_error(scan_error, success=False)
    return warm.add(
        content=a.content,
        category=a.category or "general",
        tags=a.tags or "",
    )


def _warm_recall(warm, a: _WarmArgs) -> _WarmResult:
    if not a.query:
        return tool_error("query is required for recall.", success=False)
    rows = warm.recall(
        query=a.query,
        top_k=int(a.top_k) if a.top_k else 5,
        category=a.category,
    )
    if not rows:
        return {
            "success": True,
            "results": [],
            "count": 0,
            "message": (
                "No matches in warm tier. Try different keywords, or "
                "memory(action=\"read\", tier=\"warm\") to browse."
            ),
        }
    return {
        "success": True,
        "results": rows,
        "count": len(rows),
    }


def _warm_recall_related(warm, a: _WarmArgs) -> _WarmResult:
    seed = a.query or a.content or ""
    if not seed and a.fact_id:
        row = warm.get(int(a.fact_id))
        if row is None:
            return tool_error(
                f"No warm fact with id {a.fact_id}.", success=False,
            )
        seed = row["content"]
    if not seed:
        return tool_error(
            "recall_related requires query, content, or fact_id.",
            success=False,
        )
    rows = warm.recall_related(
        seed=seed, top_k=int(a.top_k) if a.top_k else 5,
    )
    return {"success": True, "results": rows, "count": len(rows)}


def _warm_read(warm, a: _WarmArgs) -> _WarmResult:
    rows = warm.list_facts(
        category=a.category,
        limit=int(a.top_k) if a.top_k else 50,
    )
    return {
        "success": True,
        "results": rows,
        "count": len(rows),
        "total_indexed": warm.count(),
    }


def _warm_remove(warm, a: _WarmArgs) -> _WarmResult:
    if a.fact_id is None:
        return tool_error(
            "fact_id is required for warm remove.", success=False,
        )
    return warm.remove(int(a.fact_id))


def _warm_replace(warm, a: _WarmArgs) -> _WarmResult:
    if a.fact_id is None:
        return tool_error(
            "fact_id is required for warm replace.", success=False,
        )
    if not a.content:
        return tool_error(
            "content is required for warm replace.", success=False,
        )
    scan_error = _scan_memory_content(a.content)
    if scan_error:
        return tool_error(scan_error, success=False)
    return warm.update(
        fact_id=int(a.fact_id),
        content=a.content,
        tags=a.tags,
        category=a.category,
    )


def _warm_feedback(warm, a: _WarmArgs) -> _WarmResult:
    if a.fact_id is None:
        return tool_error(
            "fact_id is required for feedback.", success=False,
        )
    if a.helpful is None:
        return tool_error(
            "helpful (true/false) is required for feedback.", success=False,
        )
    return warm.record_feedback(
        fact_id=int(a.fact_id), helpful=bool(a.helpful),
    )


def _warm_promote(warm, a: _WarmArgs) -> _WarmResult:
    # Move a warm fact to the hot tier. Fetch the row, write it to hot,
    # delete from warm only if hot write succeeded.
    #
    # Destination hot target is taken from ``target`` ('memory' or
    # 'user'), defaulting to 'memory'. Earlier versions overloaded
    # ``old_text`` for this — callers passing old_text='user' will
    # still get user-target promotion via the back-compat shim
    # below, but new code should use target=.
    hot_store = a.hot_store
    if hot_store is None:
        return tool_error(
            "Hot tier is not available; cannot promote.", success=False,
        )
    if a.fact_id is None:
        return tool_error(
            "fact_id is required for promote.", success=False,
        )
    row = warm.get(int(a.fact_id))
    if row is None:
        return tool_error(
            f"No warm fact with id {a.fact_id}.", success=False,
        )
    # Resolve destination target. Prefer the new explicit ``target``
    # arg; fall back to the legacy ``old_text`` overload only when
    # target wasn't explicitly set to a valid value.
    if a.target in ("memory", "user"):
        hot_target = a.target
    elif a.old_text in ("memory", "user"):
        hot_target = a.old_text  # legacy behavior — preserved
    else:
        hot_target = "memory"
    hot_result = hot_store.add(hot_target, row["content"])
    if not hot_result.get("success"):
        return json.dumps(hot_result, ensure_ascii=False)
    # Hot write succeeded — drop from warm.
    warm.remove(int(a.fact_id))
    return {
        "success": True,
        "message": f"Promoted warm fact {a.fact_id} to hot tier.",
        "hot_target": hot_target,
        "hot_state": hot_result,
    }


def _demote_targets(a: _WarmArgs) -> tuple[str, str]:
    """``(hot source target, warm category)`` for demote, honouring the legacy overload."""
    if a.target in ("memory", "user"):
        return a.target, a.category or "general"
    if a.category in ("memory", "user"):
        # Legacy overload — category was the source target. Preserved
        # for back-compat; new code should use target=.
        return a.category, "general"
    return "memory", a.category or "general"


def _warm_demote(warm, a: _WarmArgs) -> _WarmResult:
    # Move a hot entry to warm. Identified by old_text substring (same
    # rules as hot remove).
    #
    # Source hot target is taken from ``target`` ('memory' or 'user'),
    # defaulting to 'memory'. Earlier versions overloaded ``category``
    # for this, which clashed with category's documented meaning
    # ("warm-tier category for the new fact"). New code should use
    # target= for the source and category= for the new warm fact's
    # category. The legacy category-as-target overload is preserved
    # only when ``target`` wasn't explicitly set to a valid value
    # AND ``category`` happens to be 'memory'/'user'.
    hot_store = a.hot_store
    if hot_store is None:
        return tool_error(
            "Hot tier is not available; cannot demote.", success=False,
        )
    if not a.old_text:
        return tool_error(
            "old_text is required for demote.", success=False,
        )
    hot_target, warm_category = _demote_targets(a)
    # Find the hot entry first (without removing it), so we don't
    # delete-without-write if warm add fails.
    # v2026.9.14 extracted MemoryStore into tools/memory_tool_store.py and
    # dropped ``_reload_target`` (its reload is inlined in ``_mutate``), so the
    # old call raised AttributeError and demote was dead. Re-read from disk the
    # way ``_mutate`` does — same lock, same raw snapshot, same de-dup — so a
    # concurrently-edited MEMORY.md can't hand us a stale in-memory entry list.
    _hot_path = hot_store._path_for(hot_target)  # type: ignore[attr-defined]
    with hot_store._file_lock(_hot_path):  # type: ignore[attr-defined]
        _raw, _read_ok = hot_store._read_raw_checked(_hot_path)  # type: ignore[attr-defined]
        if not _read_ok:
            return tool_error(
                f"Could not read {_hot_path.name}; refusing to demote.", success=False,
            )
        entries = list(dict.fromkeys(hot_store._parse_entries(_raw)))  # type: ignore[attr-defined]
        hot_store._set_entries(hot_target, entries)  # type: ignore[attr-defined]
        matches = [e for e in entries if a.old_text in e]
    if not matches:
        return tool_error(
            f"No hot entry matched '{a.old_text}'.", success=False,
        )
    if len(set(matches)) > 1:
        return tool_error(
            f"Multiple hot entries matched '{a.old_text}'. Be more specific.",
            success=False,
        )
    content = matches[0]
    warm_result = warm.add(
        content=content,
        category=warm_category,
        tags=a.tags or "demoted-from-hot",
    )
    if not warm_result.get("success"):
        return json.dumps(warm_result, ensure_ascii=False)
    # Warm write OK — drop from hot.
    hot_store.remove(hot_target, a.old_text)
    return {
        "success": True,
        "message": f"Demoted hot entry to warm fact {warm_result.get('fact_id')}.",
        "warm_state": warm_result,
        "hot_target": hot_target,
        "warm_category": warm_category,
    }


_WARM_ACTIONS: dict[str, Callable[[Any, _WarmArgs], _WarmResult]] = {
    "add": _warm_add,
    "recall": _warm_recall,
    "recall_related": _warm_recall_related,
    "read": _warm_read,
    "remove": _warm_remove,
    "replace": _warm_replace,
    "feedback": _warm_feedback,
    "promote": _warm_promote,
    "demote": _warm_demote,
}


def _session_pin_action(memory_session_pin, action: str, agent: Any,
                        fact_id: Optional[int]) -> _WarmResult:
    if action == "pinned":
        return memory_session_pin.list_pinned(agent)
    if fact_id is None:
        return tool_error(
            f"fact_id is required for {action}.", success=False,
        )
    if action == "pin":
        return memory_session_pin.pin_fact(agent, int(fact_id))
    return memory_session_pin.unpin_fact(agent, int(fact_id))


def _handle_warm_action(
    action: str,
    args_query: Optional[str],
    args_content: Optional[str],
    args_old_text: Optional[str],
    args_top_k: Optional[int],
    args_category: Optional[str],
    args_tags: Optional[str],
    args_fact_id: Optional[int],
    args_helpful: Optional[bool],
    args_target: Optional[str],
    hot_store: Optional[MemoryStore],
    agent: Optional[Any] = None,
) -> str:
    """Dispatch warm-tier actions. Always returns a JSON string.

    ``agent`` is optional — when provided, voluntary ``recall`` calls
    reset the memory-recall-reminder counter (so the agent doesn't get a
    redundant nudge on the next tool result). Pass ``None`` from tests
    or non-agent callers.
    """
    warm, err = _get_warm_store_or_error()
    if err is not None:
        return err

    if action not in ("pin", "unpin", "pinned"):
        handler = _WARM_ACTIONS.get(action)
        if handler is None:
            return tool_error(
                f"Unknown warm action '{action}'. Use: add, recall, recall_related, "
                f"read, replace, remove, feedback, promote, demote, "
                f"pin, unpin, pinned",
                success=False,
            )
        result = handler(warm, _WarmArgs(
            query=args_query, content=args_content, old_text=args_old_text, top_k=args_top_k,
            category=args_category, tags=args_tags, fact_id=args_fact_id, helpful=args_helpful,
            target=args_target, hot_store=hot_store,
        ))
        if isinstance(result, str):
            return result
        # Voluntary recall — reset the recall-reminder counter so the
        # agent doesn't get a nudge on the very next tool result.
        # Best-effort: skip silently when agent ref is unavailable.
        if action == "recall" and agent is not None:
            try:
                from agent.fork.memory_recall import record_voluntary_recall
                record_voluntary_recall(agent)
            except Exception:
                pass

    else:
        # Session-pin actions — keep a warm fact visible in the system
        # prompt for the rest of this session. See
        # ``agent.fork.memory_session_pin`` for semantics.
        if agent is None:
            return tool_error(
                "Session-pin requires an agent reference. This call must "
                "originate from the AIAgent runtime (not a subagent stub "
                "or test harness without agent= passed).",
                success=False,
            )
        try:
            from agent.fork import memory_session_pin
        except Exception as e:
            return tool_error(
                f"Session-pin module unavailable: {e}.", success=False,
            )

        result = _session_pin_action(memory_session_pin, action, agent, args_fact_id)
        if isinstance(result, str):
            return result

        # Pin/unpin mutate the system prompt — invalidate the cached
        # version so the next turn includes the change. Best-effort:
        # any failure here is non-fatal (worst case the pin shows up
        # one turn late).
        if action != "pinned" and result.get("success"):
            try:
                from agent.system_prompt import invalidate_system_prompt
                invalidate_system_prompt(agent)
            except Exception:
                pass

    return json.dumps(result, ensure_ascii=False, default=str)


def load_on_disk_store() -> MemoryStore:
    """Fresh on-disk MemoryStore with configured limits/flags for contexts with no live
    agent (gateway, Desktop, ``/memory``) so approvals enforce the SAME caps as
    ``agent_init``. Falls back to defaults if config can't load; never raises."""
    try:
        from hermes_cli.config import load_config
        config = load_config() or {}
        mem_cfg = get_builtin_memory_config(config)
        memory_enabled, user_profile_enabled = get_builtin_memory_store_flags(config)
        store = MemoryStore(int(mem_cfg.get("memory_char_limit", 2200)), int(mem_cfg.get("user_char_limit", 1375)),
                            memory_enabled=memory_enabled, user_profile_enabled=user_profile_enabled)
    except Exception:
        store = MemoryStore()  # config optional — fall back to defaults rather than break /memory
    store.load_from_disk()
    return store


def _pin_matched_entries(store: MemoryStore, payload: dict[str, Any]) -> Optional[str]:
    """Record on each staged replace/remove the FULL entry its old_text selects now. Approval
    then applies to exactly the entry the approver reviewed and refuses if it changed:
    re-running the old_text search at approve time could hit a newer entry that still
    contains it. Returns the JSON error when the search fails now, as the direct write would."""
    target = payload.get("target", "memory")
    if payload.get("action") == "batch":
        result = store.resolve_batch_entries(target, payload["operations"])
        if result.get("success"):
            payload["operations"] = [op if entry is None else {**op, "matched_entry": entry}
                                     for op, entry in zip(payload["operations"], result["matched_entries"])]
    elif payload.get("action") in _BG_DELETE_ACTIONS:
        result = store.resolve_entry(target, payload.get("old_text") or "", payload["action"])
        if result.get("success"):
            payload["matched_entry"] = result["matched_entry"]
    else:
        return None
    return None if result.get("success") else json.dumps(result, ensure_ascii=False)


def _gate_or_stage(store: MemoryStore, summary: str, detail: str, payload: dict[str, Any]) -> Optional[str]:
    """JSON tool-result string when the write must NOT proceed (blocked or staged
    for approval), None to proceed. Fails open if the gate module can't load."""
    try:
        from approval import write_approval as wa
    except Exception:
        return None
    decision = wa.evaluate_gate(wa.MEMORY, inline_summary=summary, inline_detail=detail)
    if decision.allow:
        return None
    if decision.blocked:
        FAILURE_CLASS.set("gate_refused")
        return tool_error(decision.message, success=False)
    if (unmatched := _pin_matched_entries(store, payload)) is not None:
        return unmatched
    FAILURE_CLASS.set("staged")
    record = wa.stage_write(wa.MEMORY, payload, summary=f"{summary}: {detail[:120]}", origin=wa.current_origin())
    return json.dumps({"success": True, "staged": True, "pending_id": record["id"], "message": decision.message},
                      ensure_ascii=False)


# action -> (store call, gate (summary, detail) text) for the live tool path and staged replay
# ('replace' only replays writes staged before it was removed from the tool).
_STORE_ACTIONS = {
    "add": (lambda store, target, content, old_text, entry=None: store.add(target, content),
            lambda label, content, old_text: (f"add to {label}", content or "")),
    "replace": (lambda store, target, content, old_text, entry=None: store.replace(target, old_text, content, entry),
                lambda label, content, old_text: (f"replace in {label}",
                                                  f"entry matching: {old_text}\nwhole entry becomes: {content}")),
    "remove": (lambda store, target, content, old_text, entry=None: store.remove(target, old_text, entry),
               lambda label, content, old_text: (f"remove from {label}", old_text or "")),
    "patch": (lambda store, target, content, old_text, entry=None: store.patch(target, old_text, content, entry),
              lambda label, content, old_text: (f"patch in {label}",
                                                f"entry matching: {old_text}\nspan '{old_text}' becomes: {content} "
                                                "(rest of the entry is kept)"))}


def _batch_op_line(op: dict[str, Any]) -> str:
    op = op or {}
    act, content, old = op.get("action", "?"), op.get("content") or op.get("new_text") or "", op.get("old_text", "")
    if act == "remove":
        return f"- remove: {old}"
    if act == "patch":
        return f"- patch span '{old}' -> '{content}' (rest of the entry is kept)"
    return f"- {act}: {content}"


def _apply_write_gate(store: MemoryStore, action: str, target: str, content: Optional[str],
                      old_text: Optional[str], operations: Optional[list[dict[str, Any]]] = None) -> Optional[str]:
    """Gate one mutating op, or (``operations`` set) a whole batch as a single unit."""
    label = "user profile" if target == "user" else "memory"
    if operations is not None:
        return _gate_or_stage(store, f"apply {len(operations)} op(s) to {label}",
                              "\n".join(_batch_op_line(op) for op in operations),
                              {"action": "batch", "target": target, "operations": operations})
    return _gate_or_stage(store, *_STORE_ACTIONS[action][1](label, content, old_text),
                          {"action": action, "target": target, "content": content, "old_text": old_text})


def _validate_single_op(store, action, target, content, old_text) -> Optional[str]:
    """Validate BEFORE the gate so an invalid write is rejected now, not at approve time.
    Missing ``old_text`` is recoverable (it can't be schema-required — needs a combinator
    the Codex backend rejects): return the inventory plus a retry instruction."""
    if action == "add" and not content:
        FAILURE_CLASS.set("missing_content")
        return tool_error("Content is required for 'add' action.", success=False)
    if action in ("remove", "patch") and not old_text:
        FAILURE_CLASS.set("missing_old_text")
        return json.dumps({
            "success": False,
            "error": (f"'{action}' needs old_text -- a short unique substring of the entry "
                      f"to {action}. None was provided. Reissue the {action} with old_text "
                      f"set to part of one of the current_entries below."),
            "current_entries": store._entries_for(target), "usage": store._usage(target)}, ensure_ascii=False)
    if action == "patch" and not content:
        FAILURE_CLASS.set("missing_content")
        return tool_error(f"content (the new text for the old_text span) is required for 'patch' action. "
                          f"{PATCH_DROP_HINT}", success=False)
    return None


# 'replace' is no longer offered to the model; it stays here so writes staged before its
# removal still pin, display and replay.
_BG_DELETE_ACTIONS = ("replace", "remove", "patch")
_REPLACE_REMOVED = ("'replace' is not available; use 'patch'. old_text is the exact span to change and "
                    "content is its new text; the rest of the entry is kept. To rewrite a whole entry, "
                    "set old_text to the whole entry. Nothing was written.")


def destructive_ops(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The replace/remove ops of a staged memory payload, single-op or batch shape."""
    ops = (payload.get("operations") or []) if payload.get("action") == "batch" else [payload]
    return [op for op in ops if (op or {}).get("action") in _BG_DELETE_ACTIONS]


def _background_delete_gate(store, action, operations, target="memory", content=None,
                            old_text=None) -> Optional[str]:
    """Fail-closed operation gate for unattended background-review forks (#105921): ``add``
    stays available (it is all any review prompt asks for), while ``patch``/``remove`` —
    single or inside a batch — are never applied unattended. The op is staged in the pending
    store instead of merely denied: the fork's own review summary is never published back, so
    a plain denial would drop the consolidation request with no surfacing path at all. A
    staging failure fails closed to a plain denial.

    ``memory.auto_apply`` (fork) disables the gate: the owner has opted the unattended
    review into full automatic memory management, so the op proceeds to the normal write
    path — where ``memory.write_approval`` still applies and, when on, still stages."""
    from tools.skill_provenance import is_unattended_review
    from approval import write_approval as wa

    if not is_unattended_review():
        return None
    if wa.auto_apply_enabled():
        return None
    payload = ({"action": "batch", "target": target, "operations": operations}
               if operations is not None else
               {"action": action, "target": target, "content": content, "old_text": old_text})
    if not destructive_ops(payload):
        return None
    detail = ("; ".join(_batch_op_line(op) for op in operations) if operations is not None
              else _batch_op_line({"action": action, "content": content, "old_text": old_text}))
    try:
        if (unmatched := _pin_matched_entries(store, payload)) is not None:
            return unmatched
        FAILURE_CLASS.set("staged")
        record = wa.stage_write(
            wa.MEMORY, payload,
            summary=(f"background review consolidation ({'batch' if operations is not None else action} "
                     f"on {target}): {detail}")[:200],
            origin=wa.current_origin())
        return json.dumps({
            "success": True, "staged": True, "proposal_staged": True, "pending_id": record["id"],
            "message": ("Background review may not delete memory entries unattended. The proposed "
                        f"{'batch' if operations is not None else action} was staged for your approval — "
                        "review it with /memory pending (approve to apply, discard to drop)."),
        }, ensure_ascii=False)
    except Exception:
        logger.warning("Failed to stage background-review consolidation; denying", exc_info=True)
        FAILURE_CLASS.set("gate_refused")
        return tool_error(
            "Background review may not delete memory entries ('patch'/'remove', including in a "
            "batch); 'add' is still available.", success=False)


def memory_tool(
    # action may be None when using the batch `operations` shape (upstream).
    # ``target`` keeps UPSTREAM's signature default of 'memory': a DIRECT Python call that
    # names no target gets 'memory' (tests, in-process helpers). The model-facing routes
    # (registry lambda, inline executor, staged replay) pass ``args.get("target")`` — an
    # EXPLICIT None when the model omitted it — which _memory_target_error REFUSES
    # (upstream: "require explicit top-level targets"), while warm promote/demote read that
    # None as "not specified". Do not re-default None anywhere in the hot path: that erases
    # the direct-vs-model distinction (tests/tools/test_memory_target_contract.py pins it).
    action: str | None = None,
    target: str = "memory",
    content: str | None = None,
    old_text: str | None = None,
    new_text: str | None = None,
    operations: Optional[list[dict[str, Any]]] = None,
    store: Optional[MemoryStore] = None,
    # Warm-tier extension (Phase 1 dynamic memory recall):
    tier: str = "hot",
    query: Optional[str] = None,
    top_k: Optional[int] = None,
    category: Optional[str] = None,
    tags: Optional[str] = None,
    fact_id: Optional[int] = None,
    helpful: Optional[bool] = None,
    # Agent reference for recall-reminder counter reset on voluntary
    # recall calls (see ``agent.fork.memory_recall``). Optional —
    # tests and non-agent callers pass None.
    agent: Optional[Any] = None,
) -> str:
    """Tool entry point; returns a JSON string. Dispatches to MemoryStore (hot tier) or
    WarmStore (warm tier) based on the ``tier`` arg or action.

    Hot tier: ``add``/``patch``/``remove``/``read`` — small, always-loaded, file-backed
    (MEMORY.md / USER.md), bounded by char_limit. Single op (action + content/old_text) or
    batch (``operations``, atomic against the final budget). ``new_text`` aliases ``content``;
    for 'patch' content replaces exactly the ``old_text`` span and the rest of the entry is
    kept. The whole-entry 'replace' action is no longer offered on the hot tier — it is
    refused with a pointer to 'patch' (see ``_REPLACE_REMOVED``); it survives only in the
    internal action tables so writes staged before its removal still replay.

    Warm tier: ``add``/``recall``/``recall_related``/``read``/``replace``/``remove``/
    ``feedback`` — unbounded, search-only via FTS5 + BM25, SQLite-backed at
    ``$HERMES_HOME/memory_store.db``. Warm ``replace`` (fact_id + content) rewrites a whole
    fact by id and is unrelated to hot ``patch``. Plus cross-tier: ``promote`` (warm → hot),
    ``demote`` (hot → warm).

    Only the hot tier (upstream's built-in store) records shared memory metrics; the
    fork-only warm tier returns before the metrics wrapper.
    """
    # Warm-tier-only actions route directly regardless of tier param.
    WARM_ONLY_ACTIONS = {
        "recall", "recall_related", "feedback", "promote", "demote",
        # Session-pin actions operate on the agent's session state but
        # are dispatched alongside warm-tier actions because they
        # reference warm-tier fact ids.
        "pin", "unpin", "pinned",
    }
    is_warm_action = (tier == "warm") or (action in WARM_ONLY_ACTIONS)

    if is_warm_action:
        # An omitted optional string can arrive as "" (#90468): let the new_text alias fill it.
        if not content and new_text:
            content = new_text
        return _handle_warm_action(
            action=action,
            args_query=query,
            args_content=content,
            args_old_text=old_text,
            args_top_k=top_k,
            args_category=category,
            args_tags=tags,
            args_fact_id=fact_id,
            args_helpful=helpful,
            args_target=target,
            hot_store=store,
            agent=agent,
        )

    # Hot-tier path.
    if store is None:
        return tool_error("Memory is not available. It may be disabled in config or this environment.", success=False)
    token = FAILURE_CLASS.set("other")
    try:
        outcome, result = _memory_tool(action, target, content, old_text, new_text, operations, store)
        failure_class = "none" if outcome == "success" else FAILURE_CLASS.get()
    finally:
        FAILURE_CLASS.reset(token)
    from hermes_cli.observability.shared_metrics_loop import record_builtin_memory_call
    record_builtin_memory_call(action, operations, outcome=outcome, failure_class=failure_class)
    return result


def _applied(result: dict[str, Any]) -> tuple[str, str]:
    return ("success" if result.get("success") else "failed"), json.dumps(result, ensure_ascii=False)


def _invalid(message: str) -> tuple[str, str]:
    FAILURE_CLASS.set("invalid_args")
    return "rejected", tool_error(message, success=False)


def _memory_tool(action, target, content, old_text, new_text, operations, store) -> tuple[str, str]:
    """``(outcome, result_json)``: ``rejected`` when refused or held before touching the store.
    Hot tier only (warm-tier actions are dispatched by :func:`memory_tool` before this)."""
    # An omitted optional string can arrive as "" (#90468): let the new_text alias fill it.
    if not content and new_text:
        content = new_text
    # ``target=None`` reaching here is the MODEL-FACING omission signal (registry/inline
    # pass an explicit None) and is refused by the validator below — never re-default it
    # to 'memory': direct Python callers already get 'memory' from the entry signature,
    # and re-defaulting would silently accept model calls that never named a store
    # (breaks tests/tools/test_memory_target_contract.py's rejection contract).
    target_error = _memory_target_error(store, target, operations)
    if target_error is not None:
        return "rejected", json.dumps(target_error)
    if operations:
        if not isinstance(operations, list):
            return _invalid("operations must be a list of {action, content?, old_text?} objects.")
        if any(isinstance(op, dict) and op.get("action") == "replace" for op in operations):
            return _invalid(_REPLACE_REMOVED)
        denied = _background_delete_gate(store, action, operations, target)
        if denied is not None:
            return "rejected", denied
        # Approval gate: stages (background/gateway) or prompts inline (CLI); off by default.
        gate_result = _apply_write_gate(store, "batch", target, None, None, operations)
        if gate_result is not None:
            return "rejected", gate_result
        return _applied(store.apply_batch(target, operations))
    # Reject calls with neither operations[] nor the legacy top-level action.
    # Without this guard the dispatch falls through to the generic
    # "Unknown action 'None'" error, which gives the model no signal about
    # *why* the call was malformed and can trigger repeated retries. (#64291)
    if not action and not operations:
        return _invalid(
            "Missing required parameter: 'operations', a list of {action: add/patch/remove, "
            "content?, old_text?} changes; a single change is a one-item list."
        )
    # FORK: hot-tier "read" returns live entries. _success_response() is deliberately
    # write-shaped (entries are withheld after add/patch/remove to avoid inviting the
    # model to re-issue redundant writes); a read has no such write to guard against and
    # its entire purpose is to surface the entries, so build the response directly.
    # See tests/tools/test_memory_warm.py::TestBackwardCompat::test_hot_read_returns_state.
    if action == "read":
        _entries = store._entries_for(target)
        _current, _limit = store._char_count(target), store._char_limit(target)
        _pct = min(100, int((_current / _limit) * 100)) if _limit > 0 else 0
        return "success", json.dumps({
            "success": True, "target": target, "entries": _entries, "entry_count": len(_entries),
            "usage": f"{_pct}% — {_current:,}/{_limit:,} chars",
            "message": "Hot tier entries returned."}, ensure_ascii=False)
    # Upstream dropped the whole-entry hot 'replace'. It stays in _STORE_ACTIONS so
    # writes staged before its removal still replay by action name, but it must never
    # run on the model-facing hot path. Only hot/absent-tier calls reach here: a
    # tier='warm' + action='replace' call was already dispatched to _handle_warm_action
    # by memory_tool() above, so warm replace (fact_id + content) is unaffected.
    if action == "replace":
        return _invalid(_REPLACE_REMOVED)
    if action not in _STORE_ACTIONS:
        return _invalid(
            f"Unknown action '{action}'. Hot-tier actions: add, patch, remove, read. "
            f"Warm-only actions (dispatched by name): recall, recall_related, feedback, "
            f"promote, demote, pin, unpin, pinned. Warm 'replace' (fact_id+content) needs "
            f"tier='warm'.")
    invalid = (_validate_single_op(store, action, target, content, old_text)
               or _background_delete_gate(store, action, None, target, content, old_text)
               or _apply_write_gate(store, action, target, content, old_text))
    if invalid is not None:
        return "rejected", invalid
    return _applied(_STORE_ACTIONS[action][0](store, target, content, old_text))


def get_builtin_memory_config(config: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Normalized ``memory`` config section ({} when missing/malformed → flags default to
    enabled). ``agent_init`` reads the same section so availability and store cannot diverge."""
    if config is None:
        try:
            from hermes_cli.config import load_config_readonly
            config = load_config_readonly()
        except Exception:
            logger.debug("Could not read memory config for availability", exc_info=True)
            return {}
    section = config.get("memory") if isinstance(config, dict) else None
    return section if isinstance(section, dict) else {}


def get_builtin_memory_store_flags(config: Optional[dict[str, Any]] = None) -> tuple[bool, bool]:
    """Return ``(memory_enabled, user_profile_enabled)`` from resolved config."""
    section = get_builtin_memory_config(config)
    return tuple(is_truthy_value(section.get(k), default=True) for k in ("memory_enabled", "user_profile_enabled"))


@no_cache_check_fn
def check_memory_requirements() -> bool:
    """Snapshot store flags and report whether the built-in tool is available."""
    _memory_surface_flags.set(None)
    flags = get_builtin_memory_store_flags()
    _memory_surface_flags.set(flags)
    return flags[0] or flags[1]


def _memory_target_error(
    store: MemoryStore, target: str | None, operations: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Validate one explicit store before writing, staging, or replaying a batch."""
    if target is None:
        FAILURE_CLASS.set("invalid_args")
        return {"success": False, "error": (
            "Missing required target. Retry with target='memory' or target='user' at the top level. "
            "For a batch, remove target from every operation; use separate calls for different stores. "
            "Nothing was written or staged.")}
    if not isinstance(target, str) or target not in {"memory", "user"}:
        from tools.registry import _bound_error_text
        FAILURE_CLASS.set("invalid_args")
        return {"success": False,
                "error": _bound_error_text(f"Invalid memory target '{target}'. Use 'memory' or 'user'.")}
    if isinstance(operations, list):
        for index, op in enumerate(operations, 1):
            # A nested target equal to the call's (or null) is redundant, not wrong; only a
            # different one asks for two stores in one call, which a batch cannot do.
            if isinstance(op, dict) and op.get("target") not in (None, target):
                FAILURE_CLASS.set("invalid_args")
                return {"success": False, "error": (
                    f"Operation {index} names a different target than the one at the top level. "
                    "One call writes one store: retry with separate calls for different stores. "
                    "Nothing was written or staged.")}
    if store.target_enabled(target):
        return None
    label = "USER.md" if target == "user" else "MEMORY.md"
    FAILURE_CLASS.set("disabled")
    return {"success": False, "error": f"Built-in {label} writes are disabled in memory config.", "target": target}


def _apply_extraction_proposal(payload: dict[str, Any], store: Optional["MemoryStore"]) -> dict[str, Any]:
    """Replay a staged LLM-extraction proposal (``/memory approve`` on a session-exit review).

    Unlike the hot-tier actions around it, a warm proposal is applied through the
    extraction pipeline's conflict resolver so DUPLICATE/REFINEMENT/CONTRADICTION
    still do the right thing (dedupe / merge into the matched fact / supersede it)
    instead of blindly appending a new row.

    The verdict is rehydrated from the record, never recomputed: the user approved
    the verdict they were SHOWN at stage time, and the classifier is an LLM whose
    second roll can disagree with its first (see ``conflict.verdict_to_dict``).

    ``store`` may be None when only warm-tier proposals are replayed (the session-exit
    auto-apply path, ``memory.auto_apply``); a tier=hot payload then fails cleanly
    instead of dereferencing it.
    """
    content = (payload.get("content") or "").strip()
    if not content:
        return {"success": False, "error": "Staged proposal has no content."}

    # tier=hot proposals are ordinary MEMORY.md/USER.md adds — no warm store involved.
    if (payload.get("tier") or "warm").lower() == "hot":
        if store is None:
            return {"success": False,
                    "error": "Hot-tier proposal replayed without a memory store; left un-applied."}
        return _STORE_ACTIONS["add"][0](store, payload.get("target") or "memory", content, "")

    try:
        from tools.memory_extraction import conflict
    except Exception as e:
        return {"success": False, "error": f"Memory extraction unavailable: {e}"}

    verdict = conflict.verdict_from_dict(payload.get("conflict"))
    try:
        # auto_commit=True: the review already happened (at stage time, and again
        # when the user ran /memory approve) — a CONTRADICTION must now be applied,
        # not deferred back into a second pending state.
        outcome = conflict.apply_verdict(verdict, {
            "content": content,
            "category": payload.get("category") or "general",
            "tags": payload.get("tags") or "",
        }, auto_commit=True)
    except Exception as e:
        logger.warning("Failed to apply staged memory proposal: %s", e, exc_info=True)
        return {"success": False, "error": str(e)}
    return {"success": True, "tier": "warm", "verdict": verdict.verdict,
            "outcome": outcome.get("action"), "fact_id": outcome.get("fact_id")}


def apply_memory_pending(payload: dict[str, Any], store: Optional[MemoryStore]) -> dict[str, Any]:
    """Replay a staged write against the store, bypassing the gate (/memory approve). A
    replace/remove applies to exactly its pinned ``matched_entry`` or is refused; a record
    staged before pinning has no verifiable target, so it is refused rather than replayed by
    old_text (which could hit a newer entry the approver never saw).

    ``store`` may be None when only warm-tier payloads are replayed (the session-exit
    auto-apply path, ``memory.auto_apply``); a payload that needs the hot store is refused
    instead of dereferencing it."""
    action, target = payload.get("action"), payload.get("target")
    # Warm-tier extraction proposals don't write through MemoryStore at all, so the
    # hot-tier target check below doesn't apply to them (their 'target' is unset, and the
    # merged _memory_target_error now rejects a missing target rather than defaulting it).
    # tier='hot' proposals are ordinary MEMORY.md/USER.md adds and DO carry an explicit
    # target; they fall through to the second extraction branch below, after the check.
    if action == "extraction_proposal" and (payload.get("tier") or "warm").lower() != "hot":
        return _apply_extraction_proposal(payload, store)
    if store is None:
        return {"success": False,
                "error": "This pending write needs the hot-tier store; none was available."}
    target_error = _memory_target_error(store, target, payload.get("operations"))
    if target_error is not None:
        return target_error
    if action == "extraction_proposal":
        return _apply_extraction_proposal(payload, store)
    if any(not op.get("matched_entry") for op in destructive_ops(payload)):
        return {"success": False, "error": "This destructive pending write predates entry pinning and cannot be "
                                           "verified; nothing was applied. Reject it and recreate the change."}
    if action == "batch":
        return store.apply_batch(target, payload.get("operations") or [])
    if action not in _STORE_ACTIONS:
        return {"success": False, "error": f"Unknown staged action '{action}'."}
    return _STORE_ACTIONS[action][0](store, target, payload.get("content") or "", payload.get("old_text") or "",
                                     payload.get("matched_entry"))


MEMORY_SCHEMA = {
    "name": "memory",
    "description": (
        "Save durable information to persistent memory and recall it across sessions. "
        "TWO TIERS, ONE TOOL — pick the right tier per fact.\n\n"
        "HOT TIER (tier='hot', the default for add/patch/remove with target='memory' or 'user'):\n"
        "  - Always loaded into the system prompt at session start. Costs tokens every turn forever.\n"
        "  - SMALL CAP (~600+400 chars combined). Use only for facts that MUST influence every turn.\n"
        "  - Best fit: user preferences, recurring corrections, routing rules, hot environment quirks.\n"
        "  - Targets: 'memory' (your notes) or 'user' (who the user is).\n\n"
        "WARM TIER (tier='warm' on add, or use any warm-only action):\n"
        "  - Searchable via memory(action='recall', query='...'). Not in the prompt by default.\n"
        "  - UNBOUNDED. SQLite + FTS5 keyword search with trust scoring.\n"
        "  - Best fit: factual reference (TDS internals, MCP procedures), debugging notes, "
        "project conventions, lessons learned. Anything you'd otherwise jam into hot tier and run out of room.\n"
        "  - DEFAULT for new content unless it genuinely belongs in hot tier — when in doubt, warm.\n\n"
        "BATCH (hot tier): make multiple hot-tier changes in ONE call via an 'operations' array "
        "(each item: {action, content?, old_text?}). The batch applies atomically and the hot-tier "
        "char limit is checked only on the FINAL result — so a single call can remove/patch stale "
        "entries to free room AND add new ones, even when an add alone would overflow. Use the bare "
        "action/content/old_text fields only for a single lone change.\n\n"
        "WHEN TO SAVE (proactively, don't wait):\n"
        "- User corrects you or says 'remember this'\n"
        "- User shares a preference / personal detail → HOT (target='user')\n"
        "- You discover environment / project / API quirks → WARM\n"
        "- You learn a stable fact useful in future sessions → WARM unless it's a recurring correction\n\n"
        "ACTIONS:\n"
        "  HOT-TIER: add (target+content), patch (target+old_text+content) — content replaces "
        "exactly the old_text span and the rest of the entry is kept, remove (target+old_text), "
        "read (target). 'replace' is NOT available on the hot tier: use 'patch' (set old_text to "
        "the whole entry to rewrite it). Batch via 'operations'.\n"
        "  WARM-TIER: add (content [+category +tags]), recall (query [+top_k +category]), "
        "recall_related (query OR fact_id), read ([+category +top_k]), "
        "replace (fact_id+content) — replaces a whole warm fact by id, remove (fact_id), "
        "feedback (fact_id+helpful) — train trust scores by rating retrieved facts.\n"
        "  SESSION-PIN: pin (fact_id) — keep a warm fact visible in the system prompt "
        "for the rest of THIS session; unpin (fact_id); pinned — list current pins. "
        "Use pin when a fact applies to your whole current investigation; gone on session restart.\n"
        "  CROSS-TIER: promote (fact_id [+target]) — move warm fact to hot tier "
        "(target='memory' or 'user', defaults to 'memory'); "
        "demote (old_text [+target +category]) — move hot entry to warm "
        "(target picks the source hot tier; category sets the new warm category).\n\n"
        "RECALL: use memory(action='recall', query='...') when the user references something cross-session, "
        "you suspect related context exists from prior work, or you're debugging a system covered in older notes. "
        "It's keyword search (BM25), so use exact terms / proper nouns when possible. ~50 tokens per call.\n\n"
        "IF FULL: a hot-tier add is rejected with the current entries shown. Reissue as ONE batch "
        "that removes or shortens enough stale entries and adds the new one together.\n\n"
        "Do NOT save task progress, session outcomes, completed-work logs, or temporary TODO state. "
        "Use session_search for those. If you've solved a non-trivial problem worth reusing, save it as a skill.\n\n"
        "SKIP: trivial/obvious info, things easily re-discovered, raw data dumps, and temporary task state."
    ),
    # Each field is advertised once, inside operations[]. The handler still ACCEPTS the
    # top-level single-op shape (action/content/old_text) and the new_text alias: models
    # drift and older transcripts replay them.
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "add", "patch", "remove", "read",
                    "recall", "recall_related",
                    "feedback", "promote", "demote",
                    "pin", "unpin", "pinned",
                    "replace",
                ],
                "description": (
                    "The action to perform (single-op shape). Omit when using the "
                    "hot-tier 'operations' batch array. Hot-tier edit actions are "
                    "'add'/'patch'/'remove' ('patch' replaces exactly the old_text span; "
                    "set old_text to the whole entry to rewrite it). Hot 'replace' is not "
                    "available — use 'patch'. The 'replace' enum member is WARM-tier only "
                    "(fact_id + content)."
                ),
            },
            "tier": {
                "type": "string",
                "enum": ["hot", "warm"],
                "description": (
                    "Which tier to write/read. Defaults to 'hot' for backward compat. "
                    "Use 'warm' for new content unless it must be always-loaded. "
                    "Warm-only actions (recall, recall_related, feedback, promote, demote) "
                    "ignore this param."
                ),
            },
            "target": {
                "type": "string",
                "enum": ["memory", "user"],
                "description": (
                    "'memory' for personal notes, 'user' for user profile. "
                    "Hot tier (add/patch/remove/read): which file to operate on — REQUIRED "
                    "for a hot write (a call that omits it is refused; retry with "
                    "target='memory' or target='user'). Cross-tier promote: which hot file "
                    "the fact lands in (defaults to 'memory'). Cross-tier demote: which hot "
                    "file the fact comes from (defaults to 'memory'). Ignored for "
                    "warm-tier-only actions (add/recall/recall_related/read/replace/remove/feedback)."
                ),
            },
            "content": {
                "type": "string",
                "description": (
                    "The entry content. Required for 'add' and 'patch' (hot tier) and for "
                    "warm 'add'/'replace'. For hot 'patch' it is the text that replaces the "
                    "old_text span — the rest of the entry is kept. For warm 'replace' it is "
                    "the COMPLETE new fact text, applied by fact_id. "
                    "Alias: 'new_text' is also accepted."
                ),
            },
            "old_text": {
                "type": "string",
                "description": (
                    "REQUIRED for 'patch' and 'remove' (single-op shape). For 'patch': text "
                    "from one entry that replaces exactly this span (the span must occur once "
                    "in the entry). For 'remove': a short unique substring IDENTIFYING the "
                    "entry to delete (it locates the entry, it is not spliced out). Omit only "
                    "for 'add'. Hot tier (and cross-tier demote) use this substring; it is "
                    "ignored for the warm tier (warm uses fact_id)."
                ),
            },
            "new_text": {
                "type": "string",
                "description": "Alias for 'content'. If both are set, 'content' wins."
            },
            "operations": {
                "type": "array",
                "description": (
                    "Hot-tier batch shape: a list of operations applied atomically in one call "
                    "against the final char budget. Preferred when making multiple hot-tier "
                    "changes or consolidating to make room. Each item is {action, content?, old_text?}."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "action": {"type": "string", "enum": ["add", "patch", "remove"]},
                        "content": {
                            "type": "string",
                            "description": ("Required for 'add' and 'patch'. For 'add', the new entry. For 'patch', "
                                            "the text that replaces old_text; the rest of the entry is kept."),
                        },
                        "old_text": {
                            "type": "string",
                            "description": ("REQUIRED for 'patch' and 'remove': text from one entry. 'patch' replaces "
                                            "exactly this span (it must occur once in the entry); 'remove' deletes the "
                                            "whole entry. Omit for 'add'."),
                        },
                    },
                    "required": ["action"],
                    "additionalProperties": False,
                },
            },
            "query": {
                "type": "string",
                "description": (
                    "Warm-tier search query. Required for 'recall'. Used as the seed for "
                    "'recall_related' if no fact_id is given. Plain text — keyword search."
                ),
            },
            "top_k": {
                "type": "integer",
                "description": "Warm-tier max results (default 5, max 25). For 'read' max 200.",
            },
            "category": {
                "type": "string",
                "description": (
                    "Warm-tier category filter / assignment. Free-form string "
                    "(e.g. 'tanium', 'debugging', 'preferences'). Defaults to 'general' on add."
                ),
            },
            "tags": {
                "type": "string",
                "description": (
                    "Warm-tier tags on add/replace. Comma-separated free-form (e.g. 'tds,mcp,review')."
                ),
            },
            "fact_id": {
                "type": "integer",
                "description": (
                    "Warm-tier fact id. Required for 'replace'/'remove'/'feedback'/'promote'. "
                    "Returned by 'add'/'recall'."
                ),
            },
            "helpful": {
                "type": "boolean",
                "description": (
                    "Warm-tier feedback flag. True → trust+0.05, helpful_count+1. "
                    "False → trust-0.10. Helps the recall ranker prefer reliable facts."
                ),
            },
        },
    },
}

# FORK: advertise ONE shape (upstream v0.22.7 narrowed this to target + operations[]).
# The fork's warm-tier actions and their fields stay reachable by folding them into the
# operations[] item; the legacy single-op shape stays handler-accepted but never advertised.
_MEMORY_LEGACY_PROPS = dict(MEMORY_SCHEMA["parameters"]["properties"])
_ops_item = _MEMORY_LEGACY_PROPS["operations"]["items"]
_ops_item["properties"]["action"]["enum"] = list(_MEMORY_LEGACY_PROPS["action"]["enum"])
for _extra_key in ("tier", "query", "top_k", "fact_id", "entity", "entities", "keywords",
                   "min_trust", "limit", "category", "tags", "trust_delta", "supersedes",
                   "helpful"):
    _extra_prop = _MEMORY_LEGACY_PROPS.get(_extra_key)
    if _extra_prop is not None:
        _ops_item["properties"].setdefault(_extra_key, _extra_prop)
MEMORY_SCHEMA["parameters"]["properties"] = {
    "target": _MEMORY_LEGACY_PROPS["target"],
    "operations": _MEMORY_LEGACY_PROPS["operations"],
}



# Schema text when only one built-in store is enabled: (target description, TARGETS replacement).
_SINGLE_TARGET_TEXT = {
    ("memory",): ("The enabled built-in store: 'memory' for personal notes.",
                  "TARGET: only 'memory' is enabled for personal notes (environment, conventions, "
                  "tool quirks, lessons)."),
    ("user",): ("The enabled built-in store: 'user' for user profile.",
                "TARGET: only 'user' is enabled for user profile facts (name, role, preferences, style).")}


# ── warm-surface withdrawal (holographic provider registered) ────────────────────
# When ``memory.provider: holographic``, the warm tier withdraws its model-facing
# surface (see _get_warm_store_or_error). Withdrawing it only at CALL time left the
# tool still ADVERTISING nine warm actions, ``tier: ['hot', 'warm']`` and every
# warm-only parameter — so the model dutifully called memory(action='recall') and got
# a hard ✗ instead of the fact_store surface that serves those same rows. The
# advertised schema has to match the enforced one: the enum is the mechanical gate,
# the description rewrite stops the prose from sending the model back to the
# withdrawn surface.
_HOT_ONLY_ACTIONS = ("add", "patch", "remove", "read")
_WARM_ONLY_PARAMS = ("query", "top_k", "category", "tags", "fact_id", "helpful")

_WARM_WITHDRAWN_NOTICE = (
    "\n\nWARM TIER — SERVED ELSEWHERE IN THIS SESSION: memory.provider is 'holographic', so "
    "the warm-tier facts (the unbounded, searchable tier) live behind the fact_store / "
    "fact_feedback tools: fact_store(action='search'|'probe'|'related'|'reason') to recall, "
    "fact_store(action='add') to save, fact_feedback to rate. This tool's warm-tier actions "
    "(recall, recall_related, feedback, promote, demote, pin, unpin, pinned, replace) are "
    "withdrawn — calling one errors. HOT-TIER actions (add/patch/remove/read against "
    "target='memory'|'user') are unaffected."
)

# (anchor, replacement) — hot-tier prose stays; every line that would send the model back
# to memory(action='recall'/'add', tier='warm') is repointed at fact_store.
_WARM_DESCRIPTION_REWRITES = (
    ("TWO TIERS, ONE TOOL — pick the right tier per fact.",
     "TWO TIERS, TWO TOOLS — this one owns the hot tier; fact_store / fact_feedback own the "
     "warm tier (do not save warm-tier facts here)."),
    ("WARM TIER (tier='warm' on add, or use any warm-only action):",
     "WARM TIER (served by fact_store / fact_feedback in this session — NOT by this tool):"),
    ("  - Searchable via memory(action='recall', query='...'). Not in the prompt by default.",
     "  - Searchable via fact_store(action='search', query='...'). Not in the prompt by default."),
    ("  - DEFAULT for new content unless it genuinely belongs in hot tier — when in doubt, warm.",
     "  - The default home for new content that does not belong in hot tier."),
    ("- You discover environment / project / API quirks → WARM",
     "- You discover environment / project / API quirks → fact_store(action='add')"),
    ("- You learn a stable fact useful in future sessions → WARM unless it's a recurring correction",
     "- You learn a stable fact useful in future sessions → fact_store(action='add') unless it's "
     "a recurring correction"),
    ("RECALL: use memory(action='recall', query='...') when the user references something cross-session, ",
     "RECALL: use fact_store(action='search', query='...') when the user references something cross-session, "),
)

_WARM_ACTIONS_BLOCK_START = "  WARM-TIER: add (content [+category +tags])"
_WARM_ACTIONS_BLOCK_END = "category sets the new warm category)."
_WARM_ACTIONS_BLOCK_REPLACEMENT = (
    "  WARM-TIER: WITHDRAWN in this session — save with fact_store(action='add'), recall with "
    "fact_store(action='search'|'probe'|'related'|'reason'), rate with fact_feedback. "
    "SESSION-PIN (pin/unpin/pinned) and CROSS-TIER (promote/demote) need the warm-tier tool "
    "surface too, so they are unavailable while the provider is registered."
)


def _warm_surface_withdrawn() -> bool:
    """True when the holographic provider owns the warm-tier rows (mutual exclusion).

    Fails OPEN (False) on any error: the runtime gate in ``_get_warm_store_or_error``
    still refuses warm calls, so a config-read failure degrades to the previous
    (over-advertised) schema instead of hiding the warm tier from a config that might
    legitimately own it.
    """
    try:
        from tools.memory_warm import holographic_provider_is_registered
    except ImportError:  # fork plumbing absent in a stripped install: advertise as before
        return False
    # The predicate itself already fails closed to False on a config-read error.
    return bool(holographic_provider_is_registered())


def _withdraw_warm_tool_surface(parameters: dict[str, Any], description: str) -> str:
    """Narrow the advertised `memory` schema to the hot tier. Returns the new description."""
    props = parameters["properties"]
    # FORK: the schema advertises ONE shape (target + operations[]), so the per-op surface
    # lives on the operations ITEM — narrow it there, not on removed top-level keys.
    item = props.get("operations", {}).get("items", {}).get("properties", {})
    if "action" in item:
        hot = [a for a in item["action"].get("enum") or [] if a in _HOT_ONLY_ACTIONS]
        item["action"]["enum"] = hot or list(_HOT_ONLY_ACTIONS)
        item["action"]["description"] = (
            "The action to perform (HOT tier only in this session — the warm tier is served by "
            "fact_store / fact_feedback, not by this tool). 'patch' replaces exactly the "
            "old_text span (set old_text to the whole entry to rewrite it)."
        )
    if "tier" in item:
        item["tier"]["enum"] = ["hot"]
        item["tier"]["description"] = (
            "Only 'hot' is available here in this session; warm-tier facts are served by "
            "fact_store / fact_feedback."
        )
    props["target"]["description"] = (
        "'memory' for personal notes, 'user' for user profile. REQUIRED for a hot write "
        "(a call that omits it is refused; retry with target='memory' or target='user')."
    )
    for name in _WARM_ONLY_PARAMS:
        item.pop(name, None)
        props.pop(name, None)

    for anchor, replacement in _WARM_DESCRIPTION_REWRITES:
        if anchor not in description:
            # Not fatal — the enum above is the hard gate and the notice below is
            # unconditional — but a drifted anchor means stale warm-tier advice survived.
            logger.warning("memory schema warm-withdrawal anchor missing: %r", anchor[:70])
            continue
        description = description.replace(anchor, replacement, 1)

    start = description.find(_WARM_ACTIONS_BLOCK_START)
    end = description.find(_WARM_ACTIONS_BLOCK_END, start) if start >= 0 else -1
    if start >= 0 and end >= 0:
        description = (description[:start] + _WARM_ACTIONS_BLOCK_REPLACEMENT
                       + description[end + len(_WARM_ACTIONS_BLOCK_END):])
    else:
        logger.warning("memory schema warm action-block markers not found; block left intact")

    return description + _WARM_WITHDRAWN_NOTICE


def _build_memory_schema_overrides() -> dict[str, Any]:
    """Narrow the advertised surface: enabled targets, and the warm tier when the
    holographic provider serves those rows."""
    flags = _memory_surface_flags.get() or get_builtin_memory_store_flags()
    _memory_surface_flags.set(None)
    targets = [t for t, on in zip(("memory", "user"), flags) if on]
    parameters = copy.deepcopy(MEMORY_SCHEMA["parameters"])
    description = MEMORY_SCHEMA["description"]
    # Before the single-target narrowing: this sets a generic hot-only 'target'
    # description, which the one-store text below then overrides.
    if _warm_surface_withdrawn():
        description = _withdraw_warm_tool_surface(parameters, description)
    target_schema = parameters["properties"]["target"]
    target_schema["enum"] = targets
    # Fork note: upstream narrows the advertised target by str.replace()-ing a verbatim
    # "TARGETS: 'user' = ... 'memory' = ..." sentence out of its own description. The fork
    # rewrote that description wholesale for the hot/warm two-tier surface, so upstream's
    # anchor sentence does not exist here and the replace() silently no-ops — the model
    # would still be told both stores exist while the enum advertises one. Append an
    # explicit notice instead: same information, no dependence on either side's prose.
    if narrowed := _SINGLE_TARGET_TEXT.get(tuple(targets)):
        target_schema["description"] = narrowed[0]
        description += (
            f"\n\nSTORE AVAILABILITY: {narrowed[1][len('TARGET: '):]} "
            f"The other built-in store is disabled — do not pass it as target.")

    return {"description": description, "parameters": parameters}


from tools.registry import registry, tool_error

registry.register(
    name="memory",
    toolset="memory",
    schema=MEMORY_SCHEMA,
    handler=lambda args, **kw: memory_tool(
        action=args.get("action", ""),
        # target=None means "not specified": memory_tool treats None as a signal to the
        # warm promote/demote branches, and the hot-tier path now REQUIRES an explicit
        # target (the merged _memory_target_error rejects None — no silent default).
        target=args.get("target"),
        store=kw.get("store"),
        **{k: args.get(k) for k in ("content", "old_text", "new_text", "operations",
                                    "query", "top_k", "category", "tags", "fact_id", "helpful")},
        tier=args.get("tier", "hot"),
    ),
    check_fn=check_memory_requirements,
    emoji="🧠",
    # Flat single-op shape from old transcripts; memory_tool words its own missing-field errors.
    compat_args=("action", "content", "old_text", "new_text"), self_checked_args=("target", "operations"),
    dynamic_schema_overrides=_build_memory_schema_overrides)
