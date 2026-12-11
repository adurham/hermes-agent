"""Google AI Ultra plan usage: Google's own reading when it exists, this machine's ledger otherwise.

Google publishes no usage meter that answers today (``getUsagePerUserQuota`` returns ``200 {}``), so the
status-bar pill must be honest about its source: a real percent only from ``quotaItems``, a token count with no
percent when no cap is known, and a ``~`` percent only against a cap the owner configured.
"""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent import account_usage_google as google
from agent.account_usage import AccountUsageWindow, fetch_account_usage
from agent.account_usage_cache import remember_account_usage

_DAY = 86_400.0


def _ledger(path: Path, rows: list[tuple]) -> Path:
    conn = sqlite3.connect(path)
    conn.execute(
        "create table session_model_usage (session_id text, model text, billing_provider text, "
        "api_call_count integer, input_tokens integer, output_tokens integer, cache_read_tokens integer, "
        "reasoning_tokens integer, last_seen real)")
    conn.executemany("insert into session_model_usage values (?,?,?,?,?,?,?,?,?)", rows)
    conn.commit()
    conn.close()
    return path


def test_quota_items_read_percent_remaining_and_reset():
    items = google.parse_quota_items("gemini-4-hydrogen", {"quotaItems": [
        {"type": "TOKENS", "remainingPercentage": 91, "resetTime": "2026-12-20T00:00:00Z"}]})
    assert [(i.kind, i.used_percent) for i in items] == [("TOKENS", 9.0)]
    assert items[0].reset_at == datetime(2026, 12, 20, tzinfo=UTC)


def test_an_item_with_a_type_and_no_percentage_is_zero_remaining():
    """Proto3 omits a zero scalar: a typed item without ``remainingPercentage`` is an exhausted allowance."""
    (item,) = google.parse_quota_items("m", {"quotaItems": [{"type": "TOKENS"}]})
    assert item.used_percent == 100.0


@pytest.mark.parametrize("payload", [
    {}, None, {"quotaItems": []}, {"quotaItems": ["x"]},
    {"quotaItems": [{"remainingPercentage": 50}]},                      # no type
    {"quotaItems": [{"type": "TOKENS", "remainingPercentage": -1}]},    # out of range
    {"quotaItems": [{"type": "TOKENS", "remainingPercentage": 101}]},
    {"quotaItems": [{"type": "TOKENS", "remainingPercentage": float("nan")}]},
    {"quotaItems": [{"type": "TOKENS", "remainingPercentage": True}]},
])
def test_empty_or_malformed_replies_yield_no_items_not_exhaustion(payload):
    assert google.parse_quota_items("m", payload) == []


def test_the_binding_item_is_the_fullest_then_the_one_that_frees_up_last():
    soon, late = datetime(2026, 12, 15, tzinfo=UTC), datetime(2026, 12, 25, tzinfo=UTC)
    items = [google.QuotaItem("a", "TOKENS", 40.0, late), google.QuotaItem("b", "TOKENS", 70.0, soon),
             google.QuotaItem("c", "TOKENS", 70.0, late)]
    assert google.binding_item(items).model == "c"
    assert google.binding_item([]) is None


def test_the_ledger_counts_only_gemini_rows_on_this_route_inside_the_window(tmp_path):
    now = time.time()
    root = _ledger(tmp_path / "state.db", [
        ("s1", "gemini-4-hydrogen", "google-ai-ultra", 3, 1_000, 200, 5_000, 50, now - _DAY),       # counted
        ("s2", "gemini-4-neon", "google-ai-ultra", 1, 10, 0, 0, 0, now - 40 * _DAY),                # too old
        ("s3", "claude-sonnet-5-5[1m]", "google-ai-ultra", 9, 9_999_999, 9_999_999, 0, 0, now),     # mis-tagged Claude
        ("s4", "gemini-4-hydrogen", "nous", 9, 9_999_999, 0, 0, 0, now),                            # another route
    ])
    use = google.read_ledger(now - 30 * _DAY, paths=[root])
    assert (use.fresh_tokens, use.cached_tokens, use.calls, use.databases, use.failed) == (1_250, 5_000, 3, 1, 0)


def test_an_unreadable_ledger_is_reported_not_fatal(tmp_path):
    good = _ledger(tmp_path / "state.db", [("s", "gemini-4-hydrogen", "google-ai-ultra", 1, 7, 0, 0, 0, time.time())])
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database")
    use = google.read_ledger(0, paths=[good, broken])
    assert (use.fresh_tokens, use.databases, use.failed) == (7, 1, 1)


def test_with_no_cap_the_ledger_is_a_count_and_no_percent():
    use = google.LedgerUse(fresh_tokens=3_100_000, cached_tokens=8_200_000, calls=47, databases=2, failed=0)
    snap = google.snapshot_from_ledger(use, live_problem=None, cap=None, cached_weight=1.0)
    (window,) = snap.windows
    assert window.used_percent is None and window.estimated is True
    assert window.gauge_text == "3.1M tok · 30d"
    assert "other devices" in window.detail
    assert any("allowance_tokens" in line for line in snap.details)


def test_with_a_configured_cap_the_ledger_is_an_estimated_percent_that_weights_cached_tokens():
    use = google.LedgerUse(fresh_tokens=800, cached_tokens=400, calls=1, databases=1, failed=0)
    snap = google.snapshot_from_ledger(use, live_problem="HTTP 403", cap=2_000, cached_weight=0.5)
    (window,) = snap.windows
    assert window.used_percent == pytest.approx(50.0)  # (800 + 400 * 0.5) / 2000
    assert window.estimated is True and window.reset_at is None
    assert "HTTP 403" in window.detail


def test_a_cap_the_local_use_already_exceeds_is_flagged_and_clamped():
    use = google.LedgerUse(fresh_tokens=5_000, cached_tokens=0, calls=1, databases=1, failed=0)
    snap = google.snapshot_from_ledger(use, live_problem=None, cap=1_000, cached_weight=1.0)
    assert snap.windows[0].used_percent == 100.0
    assert any("too small" in line for line in snap.details)


def test_no_readable_ledger_means_no_snapshot():
    use = google.LedgerUse(fresh_tokens=0, cached_tokens=0, calls=0, databases=0, failed=2)
    assert google.snapshot_from_ledger(use, live_problem=None, cap=None, cached_weight=1.0) is None


def test_the_configured_cap_and_cached_weight_are_read_defensively():
    assert google.configured_cap({}) == (None, 1.0)
    assert google.configured_cap({"allowance_tokens": 5_000_000, "cached_token_weight": 0.25}) == (5_000_000, 0.25)
    assert google.configured_cap({"allowance_tokens": "lots", "cached_token_weight": 9}) == (None, 1.0)
    assert google.configured_cap({"allowance_tokens": -5, "cached_token_weight": True}) == (None, 1.0)


def test_google_own_reading_wins_and_is_never_marked_estimated(monkeypatch):
    reset = datetime.now(UTC) + timedelta(days=9)
    monkeypatch.setattr(google, "fetch_live_items", lambda api_key: (
        [google.QuotaItem("gemini-4-hydrogen", "TOKENS", 12.0, reset)], None))
    monkeypatch.setattr(google, "read_ledger", lambda since: pytest.fail("the ledger is the fallback only"))
    snap = fetch_account_usage("google-ai-ultra")
    (window,) = snap.windows
    assert (window.label, window.used_percent, window.reset_at, window.estimated) == ("Monthly", 12.0, reset, False)
    assert snap.source == "getUsagePerUserQuota"


def test_an_empty_google_reply_falls_back_to_the_ledger(monkeypatch, tmp_path):
    ledger = _ledger(tmp_path / "state.db", [
        ("s", "gemini-4-hydrogen", "google-ai-ultra", 2, 2_000, 0, 0, 0, time.time())])
    monkeypatch.setattr(google, "fetch_live_items", lambda api_key: ([], None))
    monkeypatch.setattr(google, "ledger_paths", lambda: [ledger])
    monkeypatch.setattr(google, "_config_section", dict)
    snap = fetch_account_usage("google-ai-ultra")
    assert snap.source == "local-ledger" and snap.windows[0].gauge_text == "2.0K tok · 30d"


def test_the_pill_text_and_estimate_reach_the_gateway_gauge():
    """Through the real cache → ``_account_window_gauge`` path the status bar reads."""
    from agent import account_usage
    from gateway.session_usage import _account_window_gauge

    def _stored(window: AccountUsageWindow):
        remember_account_usage("google-ai-ultra", account_usage._snapshot(
            "google-ai-ultra", "local-ledger", [window], []))
        return _account_window_gauge("google-ai-ultra")

    counter = _stored(AccountUsageWindow(label="Gemini", detail="this machine only", estimated=True,
                                         gauge_text="3.1M tok · 30d"))
    assert counter == {"id": "window", "label": "Gemini", "used_bp": 0, "resets_at_ms": None,
                       "text": "3.1M tok · 30d", "estimated": True, "note": "this machine only"}

    estimate = _stored(AccountUsageWindow(label="Monthly", used_percent=9.1, detail="this machine only",
                                          estimated=True))
    assert estimate == {"id": "month", "label": "Monthly", "used_bp": 910, "resets_at_ms": None,
                        "estimated": True, "note": "this machine only"}

    google_reading = _stored(AccountUsageWindow(label="Monthly", used_percent=9.1,
                                                reset_at=datetime.now(UTC) + timedelta(days=3)))
    assert set(google_reading) == {"id", "label", "used_bp", "resets_at_ms"}  # a real reading: exact old shape
    assert google_reading["used_bp"] == 910


def test_a_text_window_never_shadows_a_percent_window():
    from agent import account_usage
    from gateway.session_usage import _account_window_gauge

    remember_account_usage("google-ai-ultra", account_usage._snapshot("google-ai-ultra", "x", [
        AccountUsageWindow(label="Gemini", gauge_text="1K tok"),
        AccountUsageWindow(label="Monthly", used_percent=40.0)], []))
    gauge = _account_window_gauge("google-ai-ultra")
    assert gauge["used_bp"] == 4_000 and "text" not in gauge


def test_a_window_without_a_percent_or_text_stays_off_the_bar():
    from agent import account_usage
    from gateway.session_usage import _account_window_gauge

    remember_account_usage("google-ai-ultra", account_usage._snapshot(
        "google-ai-ultra", "x", [AccountUsageWindow(label="Whatever")], []))
    assert _account_window_gauge("google-ai-ultra") is None
