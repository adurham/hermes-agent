"""Boundary walk for ``agent.usage_pricing.format_duration_compact``.

The status bar's ``duration`` segment used to round the RAW value and then
compare it to the unit boundary, so a field could land ON its own boundary:
``59.5s`` rendered ``60s`` and ``3599s`` rendered ``60m``.  The unit is now
selected from the ROUNDED value and ``59m`` covers the 3570-3599s window that
rounds up to the hour boundary.

(The fork's wider rollover file also walked the CLI dock/subagent formatters and
the KawaiiSpinner repaint width; those are other slices' units or RETIREd, so
only the usage_pricing half is pinned here.)
"""

from __future__ import annotations

import re

from agent.usage_pricing import format_duration_compact

_SECONDS_AT_BOUNDARY = re.compile(r"(?:^|\D)60s$")
_MINUTES_AT_BOUNDARY = re.compile(r"(?:^|\D)60m(?:\D|$)")


def test_exact_boundary_strings():
    assert format_duration_compact(0) == "0s"
    assert format_duration_compact(59.4) == "59s"
    assert format_duration_compact(59.5) == "1m"      # was "60s"
    assert format_duration_compact(60) == "1m"
    assert format_duration_compact(3570) == "59m"    # rounds to the hour boundary: keep minutes < 60
    assert format_duration_compact(3599) == "59m"    # was "60m"
    assert format_duration_compact(3600) == "1h"
    assert format_duration_compact(86399) == "23h 59m"
    assert format_duration_compact(86400) == "1.0d"
    assert format_duration_compact(-5) == "0s"


def test_no_rendered_field_reaches_its_own_boundary():
    seconds = 0.0
    while seconds <= 7200.0:
        out = format_duration_compact(seconds)
        assert not _SECONDS_AT_BOUNDARY.search(out), f"{seconds}s -> {out!r} (seconds >= 60)"
        assert not _MINUTES_AT_BOUNDARY.search(out), f"{seconds}s -> {out!r} (minutes >= 60)"
        assert "ss" not in out and "mm" not in out, f"{seconds}s -> {out!r} (doubled suffix)"
        seconds += 0.5
