"""Config default for skills.lazy_listing.

The pointer branch of the system-prompt builder is ported with the S1 agent-core slice (the
skills index grows to ~15k chars with the owner's 176 skills). Seed the key here so the switch
exists and ``hermes config`` can show it; default false keeps v1's current index.
"""

from __future__ import annotations

from hermes_cli.config_defaults import DEFAULT_CONFIG


def test_skills_block_carries_lazy_listing_and_defaults_off():
    assert DEFAULT_CONFIG["skills"]["lazy_listing"] is False
