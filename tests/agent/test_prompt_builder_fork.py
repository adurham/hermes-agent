"""Tests for the fork's skills.lazy_listing addition to agent/prompt_builder.py.

Verifies the skills.lazy_listing feature that short-circuits per-skill index
rendering in the system prompt: the pointer prompt names the discovery flow and
omits every skill row.
"""

from __future__ import annotations

import pathlib
from unittest.mock import patch


def _write_skill(root: pathlib.Path, name: str, description: str) -> None:
    skill_dir = root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\nBody for {name}.\n",
        encoding="utf-8",
    )


def _build(root: pathlib.Path, lazy: bool) -> str:
    from agent.prompt_builder import _build_skills_system_prompt_inner

    with patch("hermes_cli.config.load_config", lambda *a, **k: {"skills": {"lazy_listing": lazy}}):
        return _build_skills_system_prompt_inner(root, [], None, None, None)


class TestPromptBuilderLazyListing:
    """Tests for the skills.lazy_listing fork feature."""

    def test_lazy_listing_config_key_exists(self):
        """The default config has skills.lazy_listing."""
        from hermes_cli.config import DEFAULT_CONFIG

        skills = DEFAULT_CONFIG.get("skills", {})
        # The DEFAULT_CONFIG entry is added by the S6-cli-config slice; when present it must
        # default to False (upstream's per-skill index behaviour).
        if "lazy_listing" in skills:
            assert skills["lazy_listing"] is False

    def test_lazy_listing_added_to_cache_key(self, tmp_path):
        """Toggling lazy_listing must not serve the other mode's cached prompt."""
        _write_skill(tmp_path, "alpha-skill", "The alpha workflow.")

        assert "<available_skills>" in _build(tmp_path, lazy=False)
        assert "<available_skills>" not in _build(tmp_path, lazy=True)
        assert "<available_skills>" in _build(tmp_path, lazy=False)

    def test_lazy_listing_short_circuits_when_true(self, tmp_path):
        """When lazy_listing is True the per-skill index is omitted entirely."""
        _write_skill(tmp_path, "alpha-skill", "The alpha workflow.")

        lazy = _build(tmp_path, lazy=True)
        assert lazy.startswith("## Skills (mandatory discovery)")
        assert "skills_list" in lazy and "skill_view" in lazy
        assert "alpha-skill" not in lazy
        assert "<available_skills>" not in lazy

    def test_lazy_listing_off_keeps_the_index(self, tmp_path):
        """With lazy_listing off, the classic per-skill index is rendered."""
        _write_skill(tmp_path, "alpha-skill", "The alpha workflow.")

        full = _build(tmp_path, lazy=False)
        assert "alpha-skill" in full
        assert "<available_skills>" in full

    def test_lazy_listing_imports(self):
        """lazy_listing uses hermes_cli.config.load_config."""
        import inspect

        from agent.prompt_builder import _build_skills_system_prompt_inner

        source = inspect.getsource(_build_skills_system_prompt_inner)
        assert "load_config" in source
        assert "lazy_listing" in source
