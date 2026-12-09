"""The STARTUP recovery read one v0.23.5 merge killed 1 060 gateway boots on.

``recover_detached_sessions`` runs on the boot path
(``run_startup._start_finish_wiring`` -> ``recover_gateway_native_sessions`` ->
``recover_profile_native_sessions``). Its preclaim read goes through the storage shim
``admissions.list``, which forwards the fork's ``order=`` to
``_admission_store.list_session_admissions``. The v0.23.5 merge (9d704e2848) took upstream's store
wholesale and dropped the kwarg, so every boot that found a detached session died ~6 s in with
``TypeError: list_session_admissions() got an unexpected keyword argument 'order'`` — before the
embedded kanban dispatcher was ever started, for 19 h 36 m (t_a90fbecc). The instance was repaired
by hand (4b92188a1a) with no test; this drives the real startup function and the real drain-side
listing over a real ``state.db`` so the class fails in CI instead of on the operator's host.
"""
from types import SimpleNamespace

from gateway.session_detached import recover_detached_sessions
from tests.fixtures.storage_seed import seed_admission, seed_session


def test_boot_recovery_reads_a_queued_detached_admission_through_the_real_store(owner, monkeypatch):
    """The boot path's own read: a queued detached admission is found, restored and scheduled.

    Before the repair, the shim's ``order=`` forward hit a store without the kwarg and this call
    raised TypeError, so the boot never reached ``restore_routed_session`` at all.
    """
    db = owner.persistence
    seed_session(db, 'detached-at-boot', 'telegram')
    seed_admission(db, 'detached-at-boot', 'queued-input', status='queued')

    restored, scheduled = [], []

    def restore(authority, session_id):
        restored.append(session_id)
        authority.sessions[session_id] = SimpleNamespace(detached=True)
        return SimpleNamespace(session_id=session_id)

    # The startup function imports the mount plan at call time; stub only the mount, not the read.
    monkeypatch.setattr('gateway.session_route_recovery.restore_routed_session', restore)
    monkeypatch.setattr(owner, '_schedule', scheduled.append)

    assert recover_detached_sessions(owner, {'detached-at-boot'}) == ['detached-at-boot']
    assert restored == ['detached-at-boot']
    assert [ref.session_id for ref in scheduled] == ['detached-at-boot']


def test_boot_recovery_leaves_a_session_with_no_queued_input_alone(owner, monkeypatch):
    """A lost (unknown) turn waits for /discard: no queued row, so nothing is restored or scheduled."""
    db = owner.persistence
    seed_session(db, 'lost-at-boot', 'telegram')
    seed_admission(db, 'lost-at-boot', 'claimed-input', status='unknown')

    restored = []
    monkeypatch.setattr('gateway.session_route_recovery.restore_routed_session',
                        lambda authority, session_id: restored.append(session_id))
    monkeypatch.setattr(owner, '_schedule', lambda ref: None)

    assert recover_detached_sessions(owner, {'lost-at-boot'}) == []
    assert restored == []


def test_the_drain_preclaim_listing_takes_the_fork_order_the_store_must_keep(owner):
    """The drain asks for the claim's own order by name (``session_authority.py:1144``).

    ``order`` is fork-only — upstream's store does not have it — so this listing is the exact
    contract a merge resolution can silently break. A store without the kwarg fails here with the
    TypeError the operator saw, rather than at the next gateway boot.
    """
    db = owner.persistence
    seed_session(db, 'drain-listing', 'telegram')
    epoch = db.runtime.begin_epoch(instance_id='drain')
    wake = db.admissions.admit(epoch=epoch, principal_id='automation:agent:main:local:dm:x',
                               session_id='drain-listing', request_id='wake', payload={'text': 'wake'})
    person = db.admissions.admit(epoch=epoch, principal_id='messaging:telegram:42',
                                 session_id='drain-listing', request_id='person', payload={'text': 'person'})

    assert [row.admission_id for row in db.admissions.list(session_id='drain-listing', order='head')] \
        == [person[0].admission_id, wake[0].admission_id]
