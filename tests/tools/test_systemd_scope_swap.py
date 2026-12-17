"""Capped gateway child scopes must make MemoryMax a kill line, not a swap spill wall.

``_systemd_scope_argv(memory_max=True)`` caps a terminal-session scope at (usually) 4 GiB.
Without ``MemorySwapMax=0`` the kernel answers an over-cap allocation by swapping the job's
own pages in and out for as long as it keeps touching them: scopes were logged at "4G memory
peak, 19.8G memory swap peak" while the host had ~40 GB free. ``worker_cgroup.py`` already
sets the same property for managed workers.
"""


def test_capped_scope_carries_memory_swap_max_zero(monkeypatch):
    from gateway import systemd_scope

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemd-run")
    argv = systemd_scope._build_systemd_scope_argv(
        ["/bin/bash", "-lc", "true"], unit_suffix="test", memory_max=True,
    )
    properties = [argv[i + 1] for i, token in enumerate(argv) if token == "--property"]
    assert "MemorySwapMax=0" in properties
    assert any(p.startswith("MemoryMax=") for p in properties)


def test_foreground_scope_stays_uncapped_and_keeps_swap(monkeypatch):
    from gateway import systemd_scope

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/systemd-run")
    argv = systemd_scope._build_systemd_scope_argv(
        ["/bin/bash", "-lc", "true"], unit_suffix="test", memory_max=False,
    )
    properties = [argv[i + 1] for i, token in enumerate(argv) if token == "--property"]
    assert not any(p.startswith("MemoryMax=") for p in properties)
    assert "MemorySwapMax=0" not in properties
