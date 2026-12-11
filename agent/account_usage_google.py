"""Google AI Ultra plan usage for the status bar and ``/usage``.

Kept apart from ``agent.account_usage`` (snapshot types and the other providers' fetchers), like the Nous
sibling: only this provider reads Google's per-user-quota endpoint or this machine's token ledger.

Google publishes NO usage meter for the Ultra plan's third-party allowance that is known to answer today:
``GET /v1alpha/models/<model>:getUsagePerUserQuota`` exists and Google's docs say apps can show the remaining
allowance, but it answers ``200 {}`` on this account (and on others, see oh-my-pi#22437). So the snapshot has two
sources, in this order:

1. **Live.** When that endpoint returns ``quotaItems`` (``remainingPercentage`` 0..100 + ``resetTime`` per
   model/type) the reading is Google's own: a plain "Monthly N%" window with the real reset, nothing marked
   estimated.
2. **This machine's ledger.** Otherwise the tokens this install sent to the plan over the last 30 days, read from
   ``session_model_usage`` in the root home and every profile. With a cap in config
   (``google_ai_ultra.allowance_tokens``) that is an ESTIMATED percent; without one it is a token count and no
   percent — the cap is not published, and a percent against a guessed cap would be invented.
"""

from __future__ import annotations

import concurrent.futures
import logging
import math
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

logger = logging.getLogger(__name__)

PROVIDER = "google-ai-ultra"
# Every spelling the ledger's ``billing_provider`` carries for this route.
_LEDGER_PROVIDERS = (PROVIDER, "google-account", "solstice", "solstice-oauth")
QUOTA_HOST = "https://generativelanguage.googleapis.com"
# The models this endpoint serves; they draw from one shared monthly pool, but Google reports per model.
MODELS = ("gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon", "gemini-3.5-flash-lite")
WINDOW_DAYS = 30
_QUOTA_TIMEOUT_S = 5.0
_LEDGER_TIMEOUT_S = 1.0
_LEDGER_BUDGET_S = 5.0
_MONTHLY_LABEL = "Monthly"
_COUNTER_LABEL = "Gemini"
_REFRESH_MARGIN_S = 60


@dataclass(frozen=True)
class QuotaItem:
    model: str
    kind: str
    used_percent: float
    reset_at: Optional[datetime]


@dataclass(frozen=True)
class LedgerUse:
    fresh_tokens: int  # input (non-cached) + output + thought tokens
    cached_tokens: int
    calls: int
    databases: int
    failed: int


# ── live endpoint ─────────────────────────────────────────────────────────────────────────────


def parse_quota_items(model: str, payload: Any) -> list[QuotaItem]:
    """The well-formed ``quotaItems`` of one model's reply. Proto3 omits a zero scalar, so an item with a
    real ``type`` and no ``remainingPercentage`` is 0% remaining; a blank type or an out-of-range or
    non-finite percentage is malformed and dropped rather than read as exhaustion."""
    from agent.account_usage import _parse_dt

    items = payload.get("quotaItems") if isinstance(payload, dict) else None
    out: list[QuotaItem] = []
    for raw in items if isinstance(items, list) else ():
        if not isinstance(raw, dict):
            continue
        kind = str(raw.get("type") or "").strip()
        if not kind:
            continue
        remaining = raw.get("remainingPercentage", 0)
        if isinstance(remaining, bool) or not isinstance(remaining, (int, float)):
            continue
        if not math.isfinite(float(remaining)) or not 0.0 <= float(remaining) <= 100.0:
            continue
        out.append(QuotaItem(model, kind, 100.0 - float(remaining), _parse_dt(raw.get("resetTime"))))
    return out


def binding_item(items: list[QuotaItem]) -> Optional[QuotaItem]:
    """The fullest item (the one that blocks first); of equals, the one that frees up last."""
    if not items:
        return None
    return max(items, key=lambda item: (item.used_percent, item.reset_at.timestamp() if item.reset_at else 0.0))


def _client_headers(token: str) -> dict[str, str]:
    from hermes_cli.version_info import hermes_user_agent

    agent = hermes_user_agent("hermes-agent")
    return {"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": agent,
            "x-goog-api-client": agent}


def _get_quota(model: str, token: str) -> dict:
    from agent.account_usage import _get_json

    return _get_json(f"{QUOTA_HOST}/v1alpha/models/{model}:getUsagePerUserQuota", _client_headers(token),
                     timeout=_QUOTA_TIMEOUT_S)


def _pool_credential() -> tuple[Optional[Any], str]:
    """(pool entry, its access token) for the signed-in account, or (None, '')."""
    from agent.credential_pool import AUTH_TYPE_OAUTH, load_pool

    try:
        for entry in load_pool(PROVIDER).entries():
            token = str(getattr(entry, "runtime_api_key", "") or getattr(entry, "access_token", "") or "").strip()
            if token and entry.auth_type == AUTH_TYPE_OAUTH:
                return entry, token
    except Exception:  # health: allow BLE001 -- no pool is the same answer as no credential here
        logger.debug("Google AI Ultra usage: credential pool unavailable", exc_info=True)
    return None, ""


def _refreshed_token(entry: Any, stale: str) -> str:
    """The token after one pool-owned refresh (locked and single-use safe), or ''. Never raises."""
    try:
        refreshed = _pool_for_refresh().try_refresh_matching(api_key_hint=stale, credential_id=entry.id)
    except Exception:  # health: allow BLE001
        logger.debug("Google AI Ultra usage: refresh through the pool failed", exc_info=True)
        return ""
    token = str(getattr(refreshed, "runtime_api_key", "") or getattr(refreshed, "access_token", "") or "").strip()
    return token if token and token != stale else ""


def _pool_for_refresh():
    from agent.credential_pool import load_pool

    return load_pool(PROVIDER)


def fetch_live_items(api_key: Optional[str]) -> tuple[list[QuotaItem], Optional[str]]:
    """(items, problem). *problem* names why no reading came back; an empty list with no problem is Google
    answering with no quota items. An explicit *api_key* belongs to its caller and is never rotated here."""
    import httpx

    explicit = str(api_key or "").strip()
    entry, token = (None, explicit) if explicit else _pool_credential()
    if not token:
        return [], "no Google AI Ultra sign-in"
    items: list[QuotaItem] = []
    try:
        first = MODELS[0]
        try:
            payloads = {first: _get_quota(first, token)}
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 401 or explicit or entry is None:
                raise
            token = _refreshed_token(entry, token)
            if not token:
                raise
            payloads = {first: _get_quota(first, token)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(MODELS) - 1) as pool:
            futures = {pool.submit(_get_quota, model, token): model for model in MODELS[1:]}
            for future, model in futures.items():
                try:
                    payloads[model] = future.result(timeout=_QUOTA_TIMEOUT_S + 2)
                except Exception:  # health: allow BLE001 -- the other models still describe the one pool
                    logger.debug("Google AI Ultra usage: %s quota read failed", model, exc_info=True)
        for model, payload in payloads.items():
            items.extend(parse_quota_items(model, payload))
    except httpx.HTTPStatusError as exc:
        return [], f"HTTP {exc.response.status_code}"
    except Exception as exc:  # health: allow BLE001 -- fail open to the ledger; name the class only
        return [], type(exc).__name__
    return items, None


# ── this machine's ledger ─────────────────────────────────────────────────────────────────────


def ledger_paths() -> list[Path]:
    """Every ``state.db`` of the root home and its profiles, deduplicated by real path."""
    from hermes_constants import get_default_hermes_root

    root = get_default_hermes_root()
    seen: set[Path] = set()
    out: list[Path] = []
    for path in [root / "state.db", *sorted(root.glob("profiles/*/state.db"))]:
        try:
            real = path.resolve()
        except OSError:
            continue
        if real in seen or not real.is_file():
            continue
        seen.add(real)
        out.append(real)
    return out


def read_ledger(since_epoch: float, *, paths: Optional[list[Path]] = None) -> LedgerUse:
    """Tokens sent to the plan since *since_epoch*. ``session_model_usage`` only: the ``sessions`` table
    carries a billing provider that a switched chat can leave behind on a Claude session. A session that
    straddles the window start is counted whole (its row is cumulative)."""
    marks = ",".join("?" for _ in _LEDGER_PROVIDERS)
    sql = (f"select coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0), coalesce(sum(reasoning_tokens),0),"
           f" coalesce(sum(cache_read_tokens),0), coalesce(sum(api_call_count),0) from session_model_usage"
           f" where billing_provider in ({marks}) and lower(model) like 'gemini%' and last_seen >= ?")
    fresh = cached = calls = databases = failed = 0
    deadline = time.monotonic() + _LEDGER_BUDGET_S
    for path in paths if paths is not None else ledger_paths():
        if time.monotonic() > deadline:
            failed += 1
            continue
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=_LEDGER_TIMEOUT_S)
            try:
                row = conn.execute(sql, (*_LEDGER_PROVIDERS, since_epoch)).fetchone()
            finally:
                conn.close()
        except sqlite3.Error:
            failed += 1
            continue
        databases += 1
        fresh += int(row[0]) + int(row[1]) + int(row[2])
        cached += int(row[3])
        calls += int(row[4])
    return LedgerUse(fresh, cached, calls, databases, failed)


def _config_section() -> dict:
    try:
        from hermes_cli.config import load_config_readonly

        section = (load_config_readonly() or {}).get("google_ai_ultra")
        return section if isinstance(section, dict) else {}
    except Exception:  # health: allow BLE001 -- no readable config is the same as no cap set
        return {}


def configured_cap(section: Optional[dict] = None) -> tuple[Optional[int], float]:
    """(allowance in tokens or None, weight of a cached token). The cap is the owner's own number: Google
    does not publish it."""
    section = _config_section() if section is None else section
    cap = section.get("allowance_tokens")
    cap = int(cap) if isinstance(cap, (int, float)) and not isinstance(cap, bool) and cap > 0 else None
    weight = section.get("cached_token_weight")
    weight = float(weight) if isinstance(weight, (int, float)) and not isinstance(weight, bool) else 1.0
    return cap, min(1.0, max(0.0, weight))


def format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 10_000:
        return f"{count / 1_000:.0f}K"
    if count >= 1_000:
        return f"{count / 1_000:.1f}K"
    return str(count)


# ── snapshot ──────────────────────────────────────────────────────────────────────────────────


def _window(**kwargs: Any) -> AccountUsageWindow:
    from agent.account_usage import AccountUsageWindow

    return AccountUsageWindow(**kwargs)


def _snapshot(source: str, window: AccountUsageWindow, details: list[str]) -> AccountUsageSnapshot:
    from agent.account_usage import _snapshot as snapshot

    return snapshot(PROVIDER, source, [window], details, title="Google AI Ultra plan", plan="Google AI Ultra plan")


def snapshot_from_items(items: list[QuotaItem]) -> Optional[AccountUsageSnapshot]:
    item = binding_item(items)
    if item is None:
        return None
    window = _window(label=_MONTHLY_LABEL, used_percent=item.used_percent, reset_at=item.reset_at,
                     detail=f"{item.model}, {item.kind.lower()}")
    return _snapshot("getUsagePerUserQuota", window, ["Source: Google's own per-user quota reading."])


def snapshot_from_ledger(use: LedgerUse, *, live_problem: Optional[str], cap: Optional[int],
                         cached_weight: float) -> Optional[AccountUsageSnapshot]:
    if use.databases == 0:
        return None
    counted = use.fresh_tokens + round(use.cached_tokens * cached_weight)
    why = f"Google reports no allowance ({live_problem or 'no quota items returned'})"
    if cap:
        percent = min(100.0, 100.0 * counted / cap)
        note = (f"Estimate against your configured cap, from this machine's usage over {WINDOW_DAYS} days; {why}. "
                "Other devices on the plan are not counted.")
        window = _window(label=_MONTHLY_LABEL, used_percent=percent, reset_at=None, detail=note, estimated=True)
        cap_line = f"Cap: {format_tokens(cap)} tokens (google_ai_ultra.allowance_tokens)."
        if counted > cap:
            cap_line += " Local usage already exceeds it: the configured cap looks too small."
    else:
        note = (f"Tokens this machine sent to the plan over {WINDOW_DAYS} days (cached ones not included). {why}, so "
                "there is no percent; other devices on the plan are not counted.")
        window = _window(label=_COUNTER_LABEL, used_percent=None, reset_at=None, detail=note, estimated=True,
                         gauge_text=f"{format_tokens(use.fresh_tokens)} tok · {WINDOW_DAYS}d")
        cap_line = "No cap known: set google_ai_ultra.allowance_tokens to turn this count into an estimated percent."
    details = [f"{format_tokens(use.fresh_tokens)} fresh + {format_tokens(use.cached_tokens)} cached tokens over "
               f"{WINDOW_DAYS} days, {use.calls} call(s), {use.databases} ledger(s) read.", cap_line]
    if use.failed:
        details.append(f"{use.failed} ledger(s) could not be read.")
    return _snapshot("local-ledger", window, details)


def fetch_google_ai_ultra_usage(base_url: Optional[str] = None, api_key: Optional[str] = None
                                ) -> Optional[AccountUsageSnapshot]:
    """Live reading when Google returns one, else this machine's ledger; None when neither exists."""
    items, problem = fetch_live_items(api_key)
    if (live := snapshot_from_items(items)) is not None:
        return live
    cap, weight = configured_cap()
    since = (datetime.now(UTC) - timedelta(days=WINDOW_DAYS)).timestamp()
    return snapshot_from_ledger(read_ledger(since), live_problem=problem, cap=cap, cached_weight=weight)
