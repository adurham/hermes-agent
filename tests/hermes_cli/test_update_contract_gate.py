"""Tests for the fork contract gate in ``hermes update`` (kanban t_51a9259b).

v0.23.5 took upstream's ``_admission_store.py`` wholesale and dropped the
fork's ``order=`` keyword; the merge resolved cleanly, no Python CI ran, and
every gateway boot died with ``TypeError`` for 19 h 36 m.  The pre-push hook
runs the contract + boot-path list, but it is bypassable and does not run for
a GitHub-side merge.  The updater is the layer that makes "cannot reach
deployed main" literal: it runs the same list against the tree it pulled and
rolls back (or refuses to restart) when it is red.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from hermes_cli import main as hermes_main
from hermes_cli import update_cmd, update_contract_gate

PATH_KEYS = update_contract_gate.CONTRACT_TEST_PATHS


def _seed_repo(root) -> None:
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "test@example.invalid")
    _git(root, "config", "user.name", "Test")
    # Hermetic: a host with commit.gpgsign=true would otherwise make the fixture
    # commits depend on a signing key the sandbox does not have.
    _git(root, "config", "commit.gpgsign", "false")


def _git(root, *args):
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.strip()


def _seed_paths(root: Path) -> None:
    for rel in PATH_KEYS:
        path = root / rel
        if rel.endswith(".py"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
        else:
            path.mkdir(parents=True, exist_ok=True)
            (path / "test_ok.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")


def _fake_runner(root: Path, *, body: str) -> Path:
    runner = root / update_contract_gate.RUNNER
    runner.parent.mkdir(parents=True, exist_ok=True)
    runner.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    runner.chmod(0o755)
    return runner


def test_green_run_passes_every_existing_path_and_wins(tmp_path, monkeypatch):
    _seed_paths(tmp_path)
    argv_file = tmp_path / "argv.txt"
    monkeypatch.setenv("CONTRACT_GATE_ARGV", str(argv_file))
    _fake_runner(tmp_path, body='printf "%s\\n" "$@" > "$CONTRACT_GATE_ARGV"\necho "930 passed"\nexit 0\n')

    ok, reason, tail = update_contract_gate.run_contract_gate(tmp_path)

    assert ok is True and tail == ""
    assert f"{len(PATH_KEYS)} path(s) green" in reason  # every listed path, whatever the list holds
    assert argv_file.read_text(encoding="utf-8").splitlines() == list(PATH_KEYS)


def test_one_missing_path_is_named_and_skipped_not_failed(tmp_path):
    _seed_paths(tmp_path)
    (tmp_path / PATH_KEYS[0]).unlink()
    _fake_runner(tmp_path, body="exit 0\n")

    ok, reason, _ = update_contract_gate.run_contract_gate(tmp_path)

    assert ok is True
    assert f"missing here, not run: {PATH_KEYS[0]}" in reason


def test_a_red_run_is_red_and_carries_the_output_tail(tmp_path):
    _seed_paths(tmp_path)
    _fake_runner(tmp_path, body='echo "FAILED test_queued_head_order_parity.py::test_order" >&2\nexit 3\n')

    ok, reason, tail = update_contract_gate.run_contract_gate(tmp_path)

    assert ok is False
    assert "exited 3" in reason
    assert "FAILED test_queued_head_order_parity.py::test_order" in tail


def test_a_hung_run_is_red_not_a_pass(tmp_path):
    _seed_paths(tmp_path)
    _fake_runner(tmp_path, body="sleep 5\n")

    ok, reason, _ = update_contract_gate.run_contract_gate(tmp_path, timeout=0.2)

    assert ok is False
    assert "timed out" in reason


def test_a_checkout_without_the_runner_is_skipped_not_bricked(tmp_path):
    _seed_paths(tmp_path)

    ok, reason, _ = update_contract_gate.run_contract_gate(tmp_path)

    assert ok is True
    assert "skipped" in reason and update_contract_gate.RUNNER in reason


def test_the_pull_rolls_the_tree_back_when_the_contract_list_is_red(tmp_path, monkeypatch, capsys):
    _seed_repo(tmp_path)
    _seed_paths(tmp_path)
    _fake_runner(tmp_path, body="echo 'TypeError: unexpected keyword argument order'\nexit 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "working")
    previous = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "CHANGELOG.md").write_text("a release merge\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "the merge that drops order=")
    merged = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", merged)
    _git(tmp_path, "reset", "--hard", previous)
    monkeypatch.setattr(hermes_main, "PROJECT_ROOT", tmp_path)

    with pytest.raises(SystemExit) as failure:
        update_cmd._pull_updates(
            ["git"], "main", None, prompt_for_restore=False, gw_input_fn=None,
            discard_local_changes=False, keep_stash=False, contract_gate=True,
        )

    assert failure.value.code == 1
    output = capsys.readouterr().out
    assert "fork contract gate" in output
    assert "unexpected keyword argument order" in output
    assert "Rollback complete" in output
    assert _git(tmp_path, "rev-parse", "HEAD") == previous


def test_the_pull_accepts_a_green_contract_list(tmp_path, monkeypatch):
    _seed_repo(tmp_path)
    _seed_paths(tmp_path)
    _fake_runner(tmp_path, body='echo "930 passed"\nexit 0\n')
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "working")
    previous = _git(tmp_path, "rev-parse", "HEAD")
    (tmp_path / "CHANGELOG.md").write_text("a release merge\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "the merge")
    merged = _git(tmp_path, "rev-parse", "HEAD")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", merged)
    _git(tmp_path, "reset", "--hard", previous)
    monkeypatch.setattr(hermes_main, "PROJECT_ROOT", tmp_path)

    update_cmd._pull_updates(
        ["git"], "main", None, prompt_for_restore=False, gw_input_fn=None,
        discard_local_changes=False, keep_stash=False, contract_gate=True,
    )

    assert _git(tmp_path, "rev-parse", "HEAD") == merged


def test_the_no_op_path_refuses_to_restart_a_red_checkout(monkeypatch, capsys):
    monkeypatch.setattr(update_contract_gate, "run_contract_gate",
                        lambda root, **kwargs: (False, "scripts/run_tests.sh exited 1", "TypeError: order"))

    with pytest.raises(SystemExit) as failure:
        update_cmd._refuse_contract_restart()

    assert failure.value.code == 1
    output = capsys.readouterr().out
    assert "will not restart into it" in output
    assert "TypeError: order" in output


def test_the_hook_the_workflow_and_the_updater_run_the_same_list():
    """A path added to one gate and forgotten in another leaves a lane unguarded; the three
    layers are only one gate if they name the same files.

    v1.0.0 does not ship the fork's pre-push hook or workflow; S7 ports both
    (``lefthook.yml`` + ``.github/workflows/fork-contract-gate.yml``).  Every layer that exists
    must name the same list; on a tree where neither has landed the updater list is asserted
    against the module constant instead (a vacuous pass here is the only option until S7 merges,
    and the merge cannot weaken this test because it only ever adds a layer to check).
    """
    root = Path(update_cmd.__file__).resolve().parents[1]
    assert isinstance(PATH_KEYS, tuple) and PATH_KEYS, "the updater must carry a non-empty gate list"
    layers = [
        root / "lefthook.yml",
        root / ".github/workflows/fork-contract-gate.yml",
    ]
    carried = [path for path in layers
               if path.is_file() and update_contract_gate.RUNNER in path.read_text(encoding="utf-8")]
    for path in carried:
        body = path.read_text(encoding="utf-8")
        for rel in PATH_KEYS:
            assert rel in body, f"{path.name} lost {rel}"
    workflow = root / ".github/workflows/fork-contract-gate.yml"
    if workflow in carried:
        body = workflow.read_text(encoding="utf-8")
        # The workflow is cheap only because it is fork-scoped and one job; keep both true.
        assert "github.repository == 'adurham/hermes-agent'" in body
        assert "branches: [main]" in body
