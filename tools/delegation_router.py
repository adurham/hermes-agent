"""Auto-route delegated tasks to the right model tier (fork feature).

Problem this solves: the operator's main chat model is deliberately a cheap
model (cost control), and real work is meant to fan out through
``delegate_task`` onto the *right* model per task — Haiku-class for retrieval,
Sonnet-class for bounded coding, Opus-class for architecture/security-sensitive
work.  The routing knobs for that already exist (``delegation.model_by_role`` +
the ``agent_type`` param), but they only fire when the calling model remembers
to set ``agent_type`` — an in-context judgment call that observably gets
skipped (the exact failure: three coding tasks dispatched with no
``agent_type``/``model``, all silently inheriting the parent model, including
one auth/session-surface task that warranted the top tier).

This module closes that gap mechanically: when a task arrives with neither an
explicit per-task ``model`` nor an ``agent_type``, a cheap auxiliary LLM call
classifies the task into a tier (light / standard / deep), the tier maps to a
role (config: ``delegation.auto_route.tier_roles``), and the role resolves to
a model through the existing ``delegation.model_by_role`` map — the same
single source of truth the explicit path uses.

Precedence (documented in tools/delegate_tool.py): explicit per-task
``model`` → ``agent_type`` role-map → **auto-route (this module)** →
``delegation.model`` / ``delegation.by_provider.<p>.model`` → parent's model.
Auto-route sits *above* the config-level model pin because that pin is a
blanket cost-guard default ("children default cheap"), which is exactly the
default this router refines per-task; it sits *below* anything the caller
stated explicitly, because a stated choice is intent.

Fail-open by design: any failure here (classifier unavailable, timeout,
garbage output, unmapped role, disabled feature) yields NO routing for the
affected task — the task falls through to the existing precedence chain,
i.e. exactly the behavior before this module existed.  A routing decision is
never worse than the status quo, and every decision (including fallbacks) is
surfaced in the delegation result metadata so silent misrouting can't hide.

Two ways in, one classifier call
--------------------------------
A task with NEITHER ``model`` nor ``agent_type`` (or one that explicitly
opts in with ``agent_type="auto"``) is fully routed by the classifier —
tier → role → model, as described above.

A task that DOES carry an explicit ``agent_type`` is no longer excluded
outright: it rides along in the SAME batch classifier call (no extra API
call, no extra latency) purely so its tier recommendation can be compared
against the tier the caller actually picked. That comparison is
**ADVISORY-ONLY** (2026-10-13): when the classifier's tier ranks HIGHER than
the stated role's tier, the mismatch is surfaced as an advisory the caller
can report — the stated role is **never replaced**. An explicit
``agent_type`` is BINDING: the classifier can only ever move a task UP the
ladder when the caller left the choice OPEN (no ``agent_type``, or the
explicit opt-in ``agent_type="auto"``). Ranks come from
``hermes_cli.model_tiers`` and resolve on EITHER ladder — the Anthropic one
(``family_of``/``tier_rank_map``) or the local/non-Anthropic one
(``local_ladder``, anchored on jr-coder=0/mid-coder=1/sr-coder=2/pm=2) —
which matters because a role whose primary model is an ollama-cloud slug has
no Anthropic family at all. When a rank cannot be resolved for either side,
the task yields no advisory (not an error). Toggleable via
``delegation.auto_route.escalate_only`` (default True); setting it ``false``
excludes stated-``agent_type`` tasks from classification entirely, producing
no advisory at all.

An explicit per-task ``model`` bypasses BOTH paths — full auto-route and the
escalate-only check — and is never sent to the classifier at all. A stated
model is intent; nothing here overrides it.

Classification also optionally picks a ruflo persona (``agent_type``) for a
task, using the SAME single aux call — no second LLM round-trip. When the
classifier confidently matches a task to a discovered persona (name
validated against the real catalog; hallucinated/unknown names are dropped),
this module returns that ``agent_type`` alongside the tier/role/model. The
caller (``tools/delegate_tool.py``) feeds it into the same ``task_agent_type``
variable used for an explicit, caller-supplied ``agent_type`` — so it gets
BOTH pre-existing effects of that variable for free: ruflo persona-prompt
injection (``_build_child_system_prompt``) AND per-role model resolution
(``_role_model_map``/``delegation.model_by_role``), without duplicating
either mechanism here. This module never injects prompts itself and never
picks a model outside ``model_by_role`` — it only supplies the *label*.

Persona classification is a strict refinement of tier classification, not a
separate pass: the persona pick, when present, sits in front of the tier→
role→model fallback the same way an explicit ``agent_type`` sits in front of
auto-route today, i.e. the precedence chain becomes: explicit ``model`` →
explicit ``agent_type`` role-map → auto-route persona pick (this module) →
auto-route tier→role→model (this module) → ``delegation.model`` → parent's
model. Persona classification is independently toggleable via
``delegation.auto_route.classify_persona`` (default True) so a user can keep
tier-based model routing while disabling automatic persona/prompt injection
for cost or behavior-stability reasons; disabling it degrades exactly to the
pre-persona auto-route behavior, never worse.

Only personas that already resolve to a model via ``delegation.model_by_role``
are offered to the classifier — an unroutable persona pick would be a no-op
at best and a confusing partial match at worst, so the catalog is trimmed to
the working set the rest of the system can actually act on. The persona
catalog is discovered from disk once per process (``discover_personas()`` is
a filesystem walk) and cached at module scope.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# Auxiliary task key for provider/model resolution (auxiliary.delegation_router
# in config.yaml). Registered in hermes_cli/config.py DEFAULT_CONFIG and the
# task-first key sets; resolves through the standard aux chain, so it lands on
# the provider's cheap default (e.g. auxiliary.anthropic.default) unless the
# user pins something else.
AUX_TASK = "delegation_router"

TIERS = ("light", "standard", "deep")

#: Literal ``agent_type`` value meaning "let auto-route decide". It behaves
#: EXACTLY like omitting ``agent_type`` for routing purposes (the task is
#: fully classified), but it is an explicit, visible caller choice rather
#: than a silent omission — so ``tools/delegate_tool.py`` does not emit its
#: silent-omission warning for it. Kept here (the module that owns
#: auto-routing semantics) so the tool and the router can never disagree
#: about the spelling; delegate_tool imports it with a literal fallback.
AUTO_AGENT_TYPE = "auto"

# tier → role defaults; overridable via delegation.auto_route.tier_roles.
# The role then resolves to a model via delegation.model_by_role — reusing the
# user's existing per-role pins rather than inventing a second model map.
DEFAULT_TIER_ROLES: dict[str, str] = {
    "light": "researcher",
    "standard": "coder",
    "deep": "system-architect",
}

# Providers whose model_by_role entries make sense to auto-apply. model_by_role
# values are model slugs for a specific provider family (typically claude-*);
# blindly routing them onto an exo/ollama/openrouter child would 404. Guarded
# rather than clever; extend via delegation.auto_route.providers.
DEFAULT_PROVIDERS = ("anthropic",)

_MAX_TASK_CHARS_DEFAULT = 1500
_TIMEOUT_DEFAULT = 20

# Cause strings already logged at WARNING this process — a per-turn delegation
# on a broken classifier must not repeat the same line every time. Cleared
# only by a process restart (the point is "you have been told once").
_CLASSIFIER_FAILURE_WARNED: set = set()


def _warn_classifier_failure(reason: str) -> None:
    """Log a classifier FAILURE at WARNING, once per process per cause.

    Fail-open is correct, but until now the only trace of a completely
    non-functional classifier was a DEBUG line — invisible in a normal run,
    and therefore indistinguishable from "auto-route had nothing to do".
    """
    key = reason.split(":", 1)[0].strip().lower()
    if key in _CLASSIFIER_FAILURE_WARNED:
        return
    _CLASSIFIER_FAILURE_WARNED.add(key)
    logger.warning(
        "delegation auto-route classifier unavailable (%s); tasks fall back to the "
        "configured delegation default. Further occurrences of this cause are logged at DEBUG.",
        reason,
    )


# Per-persona description excerpt length in the catalog sent to the
# classifier -- keeps the prompt bounded even with ~90 personas.
_PERSONA_DESC_CHARS = 100

_BASE_SYSTEM_PROMPT = """You are a dispatcher classifying delegated agent tasks by the model capability they need. For each task, pick exactly one tier:

- "light": retrieval, lookup, grep/search, summarizing documents, extracting data, simple triage. No novel reasoning.
- "standard": bounded code changes that follow existing patterns in a codebase, code review, writing tests, debugging with a clear reproducer, focused analysis with clear success criteria (tests/typecheck).
- "deep": designing NEW architecture or subsystem plumbing that doesn't already exist, anything touching auth/session/cookie/security/data-integrity surfaces, work whose correctness can NOT be verified by automated tests, or genuinely open-ended/ambiguous design work.

Escalate to "deep" if ANY deep criterion applies, even when the task otherwise looks like standard coding. When genuinely uncertain between two tiers, pick the higher one."""

_TIER_ONLY_SUFFIX = """

Respond with ONLY a JSON array, no prose, one entry per task:
[{"index": <int>, "tier": "light"|"standard"|"deep", "reason": "<one short clause>"}]"""

_PERSONA_SUFFIX_TEMPLATE = """

You may ALSO pick a specialist persona from this catalog if -- and only if --
one is a clearly, specifically better fit than the generic tier role. When
uncertain, or when no persona stands out, leave "agent_type" empty; a bad
persona match is worse than no match.

PERSONA CATALOG (name -- category -- description):
{catalog}

Respond with ONLY a JSON array, no prose, one entry per task:
[{{"index": <int>, "tier": "light"|"standard"|"deep", "agent_type": "<persona-name-or-empty>", "reason": "<one short clause>"}}]"""


_PERSONA_CATALOG_CACHE: Optional[list[tuple[str, str, str]]] = None


def _entry_model(value: Any) -> str:
    """Return the model string from a ``model_by_role`` value.

    Entries are normally bare model strings, but a ``delegation.model_by_role``
    entry may also be a dict (``{model: ..., provider: ...}``). Callers of
    :func:`route_task_models` (plugins, tests) may hand either form in, and
    ``route["model"]`` must always end up a string. Anything else yields "".
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        model = value.get("model")
        return model if isinstance(model, str) else ""
    return ""


def _entry_provider(value: Any) -> str:
    """Provider declared by a dict-form ``model_by_role`` entry, else ""."""
    if isinstance(value, dict):
        provider = value.get("provider")
        return provider if isinstance(provider, str) else ""
    return ""


def _persona_catalog(role_model_map: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Return ``(name, category, description)`` tuples for classifiable personas.

    Discovered once per process (filesystem walk) and cached at module scope.
    Trimmed to personas whose name already resolves to a model via
    ``delegation.model_by_role`` — a persona pick that can't resolve to a
    model would be a confusing partial routing decision, so it's excluded
    from the catalog offered to the classifier entirely.

    ``role_model_map`` values may be bare model strings or dict-form entries;
    only roles that actually carry a model are considered routable.
    """
    global _PERSONA_CATALOG_CACHE
    if _PERSONA_CATALOG_CACHE is None:
        try:
            from hermes_cli.personas import discover_personas

            personas = discover_personas()
        except Exception:
            personas = []
        _PERSONA_CATALOG_CACHE = [
            (p.name, p.category, (p.description or "")[:_PERSONA_DESC_CHARS])
            for p in personas
        ]
    if not role_model_map:
        return []
    routable = {r for r, v in role_model_map.items() if _entry_model(v)}
    return [entry for entry in _PERSONA_CATALOG_CACHE if entry[0] in routable]


def _excerpt(task: dict[str, Any], max_chars: int) -> str:
    goal = str(task.get("goal") or "").strip()
    context = str(task.get("context") or "").strip()
    # Goal carries the intent; give it priority, then fill with context.
    if len(goal) >= max_chars:
        return goal[:max_chars]
    remaining = max_chars - len(goal)
    if context:
        return f"{goal}\n[context] {context[:remaining]}"
    return goal


def _auto_route_cfg(cfg: dict) -> dict:
    raw = cfg.get("auto_route") if isinstance(cfg, dict) else None
    return raw if isinstance(raw, dict) else {}


def _parse_classifier_json(text: str) -> Optional[list[dict]]:
    """Parse the classifier reply defensively.

    Accepts a bare JSON array, or an array embedded in fenced/prose output
    (models occasionally wrap despite instructions). Returns None when no
    parsable array is found — caller fails open.
    """
    if not text:
        return None
    candidates = [text.strip()]
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if m:
        candidates.append(m.group(0))
    for cand in candidates:
        try:
            parsed = json.loads(cand, strict=False)
        except Exception:
            continue
        if isinstance(parsed, list):
            return parsed
    return None


def _norm_model(model: Any) -> str:
    """Strip a provider prefix and normalize whitespace for rank lookups.

    Mirrors ``hermes_cli.model_tiers._normalize_model`` (which is private to
    that module) so the keys we look up match the keys both ladders are
    built with. Pure string handling — no tier logic lives here.
    """
    m = str(model or "").strip()
    if "/" in m:
        m = m.rsplit("/", 1)[-1]
    return m


def _rank_maps() -> tuple[dict[str, int], dict[str, int]]:
    """Return ``(anthropic_ranks, local_ranks)`` resolved once per delegation.

    Both ladders live in :mod:`hermes_cli.model_tiers` and both resolve from
    the LIVE config on every call (a file read), so they are resolved once
    here and threaded through the per-task comparison rather than re-read
    per task. Either map is ``{}`` when its ladder can't be built — that
    degrades to "rank unknown", which fails open at the comparison site.
    """
    try:
        from hermes_cli.model_tiers import local_ladder, tier_rank_map
    except Exception:
        return {}, {}
    try:
        anthropic = dict(tier_rank_map())
    except Exception:
        anthropic = {}
    try:
        local = dict(local_ladder())
    except Exception:
        local = {}
    return anthropic, local


def _model_rank(
    model: str,
    anthropic_ranks: dict[str, int],
    local_ranks: dict[str, int],
) -> Optional[int]:
    """Rank ``model`` on whichever ladder recognizes it, else ``None``.

    Anthropic ladder first (exact roster-current model via
    ``tier_rank_map()``, then the family regex via ``family_of()`` so a
    dated/variant id like ``claude-haiku-4-5-20251001`` still ranks), then
    the local/non-Anthropic ladder (``local_ladder()``, anchored on
    jr-coder=0 / mid-coder=1 / sr-coder=2 / pm=2). The two ladders are
    disjoint by construction — ``local_ladder()`` excludes anything with an
    Anthropic tier family — so the order only decides which lookup answers
    first, never which answer is correct.

    ``None`` means "this ladder pair does not recognize the model": the
    caller must fail open rather than guess a rank.
    """
    norm = _norm_model(model)
    if not norm:
        return None
    rank = anthropic_ranks.get(norm)
    if rank is not None:
        return rank
    try:
        from hermes_cli.model_tiers import TIER_NAMES, family_of

        family = family_of(norm)
        if family in TIER_NAMES:
            return TIER_NAMES.index(family)
    except Exception:
        pass
    return local_ranks.get(norm)


def _role_rank(
    role: str,
    role_model_map: dict[str, Any],
    anthropic_ranks: dict[str, int],
    local_ranks: dict[str, int],
) -> Optional[int]:
    """Rank the model a role resolves to, or ``None`` when unrankable.

    ``None`` covers both "the role has no ``model_by_role`` entry" and "its
    model is on neither ladder" — indistinguishable to the caller on
    purpose, since both mean the same thing: no comparison is possible.
    """
    if not role:
        return None
    return _model_rank(
        _entry_model(role_model_map.get(role)), anthropic_ranks, local_ranks
    )


def _gate_providers(ar: dict) -> tuple[str, ...]:
    """Providers whose sessions want auto-routing (``auto_route.providers``)."""
    providers_raw = ar.get("providers")
    return (
        tuple(str(p).strip().lower() for p in providers_raw if str(p).strip())
        if isinstance(providers_raw, (list, tuple)) and providers_raw
        else DEFAULT_PROVIDERS
    )


def _partition_tasks(
    task_list: list[dict[str, Any]], escalate_only: bool
) -> tuple[list[int], dict[int, str]]:
    """Split tasks into the two populations one classifier call serves.

      pending  — no model AND (no agent_type, or the explicit opt-in
                 agent_type="auto"). Fully routed: tier→role→model.
      escalate — no model AND an explicit agent_type. Classified only
                 to compare tiers and produce an advisory; the result
                 can never change the task's route.

    An explicit per-task model is in NEITHER population — a stated
    model is intent and always wins, so it is never even classified.
    """
    pending: list[int] = []
    escalate: dict[int, str] = {}
    for i, t in enumerate(task_list):
        if str(t.get("model") or "").strip():
            continue
        stated = str(t.get("agent_type") or "").strip()
        if not stated or stated.lower() == AUTO_AGENT_TYPE:
            pending.append(i)
        elif escalate_only:
            escalate[i] = stated
    return pending, escalate


def _tier_roles(ar: dict) -> dict[str, str]:
    """``DEFAULT_TIER_ROLES`` overlaid with valid ``auto_route.tier_roles`` entries."""
    tier_roles_raw = ar.get("tier_roles")
    tier_roles = dict(DEFAULT_TIER_ROLES)
    if isinstance(tier_roles_raw, dict):
        for k, v in tier_roles_raw.items():
            if isinstance(k, str) and k in TIERS and isinstance(v, str) and v.strip():
                tier_roles[k] = v.strip()
    return tier_roles


def _classify_limits(ar: dict) -> tuple[Any, Any]:
    """(max_chars, timeout) from ``auto_route``, defaulting non-positive/invalid values."""
    max_chars = ar.get("max_chars")
    max_chars = (
        max_chars
        if isinstance(max_chars, int) and max_chars > 0
        else _MAX_TASK_CHARS_DEFAULT
    )
    timeout = ar.get("timeout")
    timeout = (
        timeout if isinstance(timeout, (int, float)) and timeout > 0 else _TIMEOUT_DEFAULT
    )
    return max_chars, timeout


def _unpack_verdict(result: tuple) -> tuple[Any, Any, Any]:
    """(tier, reason, agent_type) from one classifier verdict.

    Tolerates legacy 2-tuple (tier, reason) results — e.g. tests or
    callers that monkeypatch _classify pre-persona-support — as well as
    the current 3-tuple (tier, reason, agent_type).
    """
    if len(result) == 3:
        tier, reason, agent_type = result
    else:
        tier, reason = result
        agent_type = ""
    return tier, reason, agent_type


def _advisory_entry(
    idx: int,
    stated_role: str,
    tier: str,
    reason: str,
    role: str,
    model: str,
    role_model_map: dict[str, Any],
    anthropic_ranks: dict[str, int],
    local_ranks: dict[str, int],
) -> Optional[dict[str, Any]]:
    """Escalate-check path: ADVISORY-ONLY entry, or None when there is nothing to report.

    A stated agent_type is BINDING. We still compare tiers so a
    clearly-too-shallow choice can be reported, but the entry we
    return carries NO model/agent_type — the caller must not
    apply it, only surface the advisory.
    """
    if not model:
        # The recommended tier's role has no model — nothing to
        # advise TO. Fail open, no advisory.
        return None
    stated_rank = _role_rank(stated_role, role_model_map, anthropic_ranks, local_ranks)
    rec_rank = _role_rank(role, role_model_map, anthropic_ranks, local_ranks)
    if stated_rank is None or rec_rank is None:
        # Rank unresolvable on EITHER ladder for one side — fail
        # open for this task (no advisory, no error).
        logger.debug(
            "delegation escalate-check: task %s rank unresolved "
            "(stated %r -> %r, recommended %r -> %r); no advisory",
            idx, stated_role, stated_rank, role, rec_rank,
        )
        return None
    if rec_rank <= stated_rank:
        # Equal or lower — never a mismatch worth reporting.
        return None
    return {
        "advisory": True,
        "recommended_agent_type": role,
        "recommended_tier": tier,
        "recommended_rank": rec_rank,
        "stated_agent_type": stated_role,
        "stated_rank": stated_rank,
        "reason": reason,
    }


def _full_route(
    idx: int,
    tier: str,
    reason: str,
    agent_type: str,
    role: str,
    model: str,
    persona_names: set[str],
    role_model_map: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Full tier→role→model route for a pending task, or None when its role is unmapped."""
    if not model:
        # Unmapped role — fail open for this task, but say so.
        logger.debug(
            "delegation auto-route: task %s classified %r but role %r has "
            "no model_by_role entry; inheriting default",
            idx, tier, role,
        )
        return None
    route: dict[str, Any] = {
        "model": model,
        "tier": tier,
        "role": role,
        "reason": reason,
    }
    logger.info(
        "delegation auto-route: task %s tier=%s role=%s model=%s",
        idx, tier, role, model,
    )
    # Validate the persona pick against the actual catalog offered —
    # a hallucinated/unrecognized name is dropped, never passed
    # through blindly (falls back to tier/model-only routing).
    if agent_type and agent_type in persona_names:
        route["agent_type"] = agent_type
        # A persona is a role: it carries its own model and provider. Without
        # this the pick only injected a prompt while the tier role's model did
        # the work — so a persona pinned to a local endpoint was never honoured.
        if role_model_map:
            persona_entry = role_model_map.get(agent_type)
            persona_model = _entry_model(persona_entry)
            if persona_model:
                route["model"] = persona_model
                persona_provider = _entry_provider(persona_entry)
                if persona_provider:
                    route["provider"] = persona_provider
                route["reason"] = f"{reason} [persona {agent_type}]"
    elif agent_type:
        logger.debug(
            "delegation auto-route: task %s classifier picked unknown "
            "persona %r; dropping (tier/model routing still applies)",
            idx, agent_type,
        )
    return route


def route_task_models(
    task_list: list[dict[str, Any]],
    role_model_map: dict[str, Any],
    delegation_cfg: dict,
    active_provider: Optional[str],
    diagnostics: Optional[dict[str, Any]] = None,
) -> dict[int, dict[str, Any]]:
    """Classify unrouted tasks and return per-index model/persona routing.

    Args:
        task_list: the normalized delegate_task task dicts (goal/context/
            model/agent_type/...). Read-only — never mutated here.
        role_model_map: ``delegation.model_by_role`` (already loaded by the
            caller; passed in so config is read once per delegation). Values
            are normally bare model strings; dict-form entries
            (``{model: ..., provider: ...}``) are tolerated and read via
            their ``model`` key.
        delegation_cfg: the ``delegation`` config block (for ``auto_route``).
        active_provider: the provider the routing decision is keyed on — the
            provider of the SESSION that is dispatching (the parent agent),
            NOT the provider this batch's children were resolved onto. A
            ``delegation.by_provider`` block or a ``delegation.provider`` pin
            can send children to a different provider than the parent's;
            ``delegation.auto_route.providers`` lists the providers whose
            SESSIONS want auto-routing, so the gate must see the parent's.
        diagnostics: optional caller-owned dict. When the router does NOT
            return routes, it is filled with ``{"skipped": <reason>}`` and
            cause-specific keys, so the caller can say WHY routing did not
            happen instead of only reporting the fallback that ran. Reasons:
            ``"auto_route disabled"``, ``"provider gate closed"`` (with
            ``provider`` + ``allowed``), ``"no tier role has a model"``,
            ``"no routable task"``, ``"classifier returned nothing"`` (with
            ``classifier_error``), ``"no route could be resolved"`` and
            ``"auto-route failed"`` (with ``classifier_error``). Never
            contains a reason when routes WERE returned.

    Returns:
        ``{task_index: {"model": ..., "tier": ..., "role": ..., "reason": ...,
        "agent_type": ...}}`` for every task the router confidently routed.
        ``agent_type`` is present (non-empty) only when the classifier
        confidently matched a discovered, model-routable persona; absent
        otherwise, in which case the caller should treat the entry as
        tier/model-only routing. Tasks absent from the map fall through to
        the existing precedence chain (fail-open). Never raises.

        ADVISORY entries (a task that stated an explicit ``agent_type`` whose
        configured tier ranks BELOW the classifier's recommendation)
        additionally carry ``advisory: True``, ``recommended_agent_type``
        (the deeper tier's role), ``recommended_tier``,
        ``recommended_rank``, ``stated_agent_type`` and ``stated_rank``, and
        a ``reason``. They deliberately carry NO ``model`` and NO
        ``agent_type``: an explicit ``agent_type`` is BINDING, so the caller
        must NOT apply anything from an advisory entry — it exists only so
        the mismatch can be reported. An equal-or-lower recommendation
        produces no entry at all.
    """
    def _skip(reason: str, **extra: Any) -> dict[int, dict[str, Any]]:
        logger.debug("delegation auto-route skipped: %s %s", reason, extra or "")
        if diagnostics is not None:
            diagnostics.clear()
            diagnostics.update({"skipped": reason, **extra})
        return {}

    try:
        ar = _auto_route_cfg(delegation_cfg)
        if not ar.get("enabled", True):
            return _skip("auto_route disabled")

        providers = _gate_providers(ar)
        if (active_provider or "").strip().lower() not in providers:
            return _skip(
                "provider gate closed",
                provider=(active_provider or ""), allowed=list(providers),
            )

        # Escalate-check (ADVISORY-ONLY) for tasks that DID state an agent_type.
        # On by default; delegation.auto_route.escalate_only: false excludes
        # stated-agent_type tasks from classification entirely (pre-2026-09-04).
        # NOTE (2026-10-13): a stated agent_type is BINDING. This check no longer
        # rewrites it — a strictly-deeper recommendation is returned as an
        # advisory entry the caller reports, never applies. See route_task_models.
        escalate_only = bool(ar.get("escalate_only", True))

        pending, escalate = _partition_tasks(task_list, escalate_only)
        if not pending and not escalate:
            return _skip("no routable task")

        tier_roles = _tier_roles(ar)

        # If no tier's role resolves to a model, classification is pointless.
        if not any(_entry_model(role_model_map.get(r)) for r in tier_roles.values()):
            logger.debug(
                "delegation auto-route: no tier role has a model_by_role entry; skipping"
            )
            return _skip("no tier role has a model")

        max_chars, timeout = _classify_limits(ar)

        classify_persona = bool(ar.get("classify_persona", True))
        persona_catalog = _persona_catalog(role_model_map) if classify_persona else []
        persona_names = {name for name, _cat, _desc in persona_catalog}

        # One call for BOTH populations — escalate-check tasks ride along
        # with full-route tasks, so adding the check costs zero extra API
        # calls and zero extra latency.
        classify_indices = sorted(set(pending) | set(escalate))
        classify_failure: dict[str, Any] = {}
        results = _classify(
            [(i, _excerpt(task_list[i], max_chars)) for i in classify_indices],
            timeout=float(timeout),
            persona_catalog=persona_catalog,
            failure=classify_failure,
        )
        if not results:
            return _skip(
                "classifier returned nothing",
                classifier_error=classify_failure.get("error") or "no usable verdicts",
            )

        # Ladder maps resolved ONCE per delegation (each is a live config
        # read), only when there is actually an escalate-check to run.
        _anthropic_ranks: dict[str, int] = {}
        _local_ranks: dict[str, int] = {}
        if escalate:
            _anthropic_ranks, _local_ranks = _rank_maps()

        routes: dict[int, dict[str, Any]] = {}
        for idx, result in results.items():
            tier, reason, agent_type = _unpack_verdict(result)
            role = tier_roles.get(tier, "")
            model = _entry_model(role_model_map.get(role)) if role else ""

            if idx in escalate:
                entry = _advisory_entry(
                    idx, escalate[idx], tier, reason, role, model,
                    role_model_map, _anthropic_ranks, _local_ranks,
                )
            elif idx in pending:  # else: classifier hallucinated an index
                entry = _full_route(idx, tier, reason, agent_type, role, model, persona_names, role_model_map)
            else:
                entry = None
            if entry is not None:
                routes[idx] = entry
        if not routes:
            # Classified, but no task got a usable route (unmapped role, unknown
            # indices, ...) — say so rather than reporting "classifier ran".
            return _skip("no route could be resolved")
        return routes
    except Exception as exc:
        # Absolute fail-open: a router bug must never break delegation itself.
        logger.debug("delegation auto-route failed; inheriting defaults", exc_info=True)
        return _skip("auto-route failed", classifier_error=f"{type(exc).__name__}: {exc}")


def _classify(
    pending: list[tuple[int, str]],
    *,
    timeout: float,
    persona_catalog: Optional[list[tuple[str, str, str]]] = None,
    failure: Optional[dict[str, Any]] = None,
) -> dict[int, tuple[str, str, str]]:
    """One auxiliary LLM call classifying every pending task.

    Returns ``{index: (tier, reason, agent_type)}``; ``agent_type`` is ""
    when no persona was picked. Empty dict on any failure — the cause (when
    there is one) is written to ``failure["error"]`` so the caller can report
    WHY nothing was routed instead of silently falling back. A classifier
    FAILURE (call raised, client unavailable, unparsable reply) also logs a
    WARNING once per process per cause: fail-open is correct, but a router
    that never runs is indistinguishable from one that has nothing to do.

    Deliberately does NOT change the classifier model, prompt, max_tokens or
    timeout — this function's job is the routing decision, not the model.
    """
    def _failed(reason: str) -> dict[int, tuple[str, str, str]]:
        if failure is not None:
            failure["error"] = reason
        _warn_classifier_failure(reason)
        return {}

    try:
        from agent.auxiliary_client import get_text_auxiliary_client
    except Exception as exc:
        return _failed(f"auxiliary client import failed: {exc}")
    try:
        client, model = get_text_auxiliary_client(AUX_TASK)
    except Exception as exc:
        return _failed(f"auxiliary client resolution failed: {exc}")
    if client is None or not model:
        return _failed("no auxiliary client available")

    lines = [f"Task {i}:\n{text}" for i, text in pending]
    user_msg = "\n\n---\n\n".join(lines)

    if persona_catalog:
        catalog_lines = "\n".join(
            f"- {name} ({category}): {desc}" if desc else f"- {name} ({category})"
            for name, category, desc in persona_catalog
        )
        system_prompt = _BASE_SYSTEM_PROMPT + _PERSONA_SUFFIX_TEMPLATE.format(
            catalog=catalog_lines
        )
    else:
        system_prompt = _BASE_SYSTEM_PROMPT + _TIER_ONLY_SUFFIX

    try:
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_msg},
            ],
            max_tokens=100 + 80 * len(pending),
            temperature=0,
            timeout=timeout,
        )
        text = (resp.choices[0].message.content or "") if resp.choices else ""
    except Exception as exc:
        logger.debug("delegation auto-route classifier call failed", exc_info=True)
        return _failed(f"classifier call failed: {type(exc).__name__}: {exc}")

    parsed = _parse_classifier_json(text)
    if parsed is None:
        logger.debug("delegation auto-route: unparsable classifier reply: %.200s", text)
        return _failed(f"unparsable classifier reply: {text[:200]!r}")

    out: dict[int, tuple[str, str, str]] = {}
    for item in parsed:
        if not isinstance(item, dict):
            continue
        idx = item.get("index")
        tier = str(item.get("tier") or "").strip().lower()
        if isinstance(idx, int) and tier in TIERS:
            agent_type = str(item.get("agent_type") or "").strip()
            out[idx] = (tier, str(item.get("reason") or "").strip()[:200], agent_type)
    return out

