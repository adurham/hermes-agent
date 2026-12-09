"""``restart_safe_scope_available``: the public fresh probe the kanban dispatcher gates on."""
from gateway import systemd_scope


def test_the_public_probe_forwards_to_the_cached_probe(monkeypatch):
    seen = []

    def probe():
        seen.append(systemd_scope._SYSTEMD_SCOPE_AVAILABLE)
        return True

    monkeypatch.setattr(systemd_scope, '_systemd_run_user_scope_available', probe)
    monkeypatch.setattr(systemd_scope, '_SYSTEMD_SCOPE_AVAILABLE', False)
    assert systemd_scope.restart_safe_scope_available() is True
    assert seen == [False], 'a plain call keeps the cached verdict'


def test_fresh_discards_the_cached_verdict_before_probing(monkeypatch):
    """A recovery probe must not answer from a cached False taken inside the outage."""
    seen = []

    def probe():
        seen.append(systemd_scope._SYSTEMD_SCOPE_AVAILABLE)
        return True

    monkeypatch.setattr(systemd_scope, '_systemd_run_user_scope_available', probe)
    monkeypatch.setattr(systemd_scope, '_SYSTEMD_SCOPE_AVAILABLE', False)
    assert systemd_scope.restart_safe_scope_available(fresh=True) is True
    assert seen == [None], 'fresh clears the cache before the probe runs'
