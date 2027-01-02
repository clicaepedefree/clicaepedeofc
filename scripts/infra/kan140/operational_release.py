"""Dependency-only release; no CLI, network, data or route writers.

Caller commits migration/data/owner/routes BEFORE commit(proof), holding the real
backup.lock. Then releases that lock and calls restore() on this SAME instance.
No restart/resume API: any interrupted intent requires manual reconciliation.

Main must bind real policy/guard stores, ProductionRead.read, FixedSystemctlRunner,
and independent completion_check(proof) that freshly checks committed evidence
and returns literal True. An acknowledgement lambda is NOT production evidence.
extra_path/Entry must be the reviewed owner-specific Evo deny-only guard (not a
canonical route). Store contracts are maintenance_fence.Store, including ABA CAS.
journal.read()/write(expected, value) use a separate private root-owned JSON file,
atomic CAS + file/directory fsync, no symlinks, bounded reads, never deletion.
lock.held() authenticates THIS caller's real backup.lock; lock.acquire(timeout=1)
is a bounded context manager. Exclusion of config/non-timer writers continues
outside lock, while Persistent timer jobs may run and finish there. All callbacks
must be bounded. No host safety is inferred from injected objects alone.
"""
import copy
from dataclasses import asdict, replace
import json
import re
import time

import maintenance_fence as m


class TwoPhaseRelease:
    PREPARATION_PROTOCOL = 2
    def __init__(self, fence, extra_guardstore, extra_path, extra_entry,
                 completion_check, journal, lock, timers_read, runner, *,
                 clock=time.monotonic, sleep=time.sleep, wait_seconds=120):
        m.require(type(fence) is m.Fence and type(extra_path) is str and
                  extra_path.startswith('/etc/easypanel/traefik/config/') and
                  extra_path not in (m.GUARD, m.JOURNAL) and
                  extra_path.endswith('.yaml') and '/..' not in extra_path,
                  'release-plan-invalid')
        self._entry(extra_entry)
        m.require(type(wait_seconds) in (int,float) and 0 < wait_seconds <= 120,
                  'release-bound-invalid')
        self.f, self.extra, self.path, self.entry = fence, extra_guardstore, extra_path, extra_entry
        self.complete, self.journal, self.lock = completion_check, journal, lock
        self.read, self.runner, self.clock, self.sleep = timers_read, runner, clock, sleep
        self.wait_seconds, self.used, self.ready, self.value = wait_seconds, False, False, None

    @staticmethod
    def _entry(e):
        m.require(type(e) is m.Entry and type(e.data) is bytes and
                  0 < len(e.data) <= m.LIMIT and type(e.revision) is str and
                  0 < len(e.revision) <= 128 and type(e.uid) is int and e.uid == 0 and
                  type(e.gid) is int and e.gid == 0 and type(e.mode) is int and
                  e.mode == 0o644, 'release-entry-invalid')
        return dict(data_hex=e.data.hex(), revision=e.revision, uid=e.uid, gid=e.gid, mode=e.mode)

    def _held(self, expected):
        m.require(self.lock.held() is expected, 'release-lock-state')

    def _save(self, stage, **progress):
        self._held(True)
        m.require(self.journal.read() == self.value, 'release-journal-drift')
        value = copy.deepcopy(self.value)
        value.update(stage=stage, **progress)
        self.journal.write(copy.deepcopy(self.value), copy.deepcopy(value))
        m.require(self.journal.read() == value, 'release-journal-unconfirmed')
        self.value = value

    def commit(self, proof):
        """Phase one only; caller keeps lock held until this returns."""
        m.require(not self.used, 'manual-reconcile-required')
        self.used = True
        try:
            self._held(True)
            m.require(self.journal.read() is None, 'manual-reconcile-required')
            current = self.f.verify()
            m.require(type(proof) is m.SuccessProof and
                      type(proof.verification) is m.Verification and proof.verification == current and
                      type(proof.completion_id) is str and
                      re.fullmatch('[A-Za-z0-9_-]{1,128}', proof.completion_id), 'success-proof-required')
            auth = self.f.external.authorize_release(proof)
            m.require(type(auth) is m.ReleaseAuthorization and
                      type(auth.proof) is m.SuccessProof and auth.proof == proof,
                      'release-not-authorized')
            m.require(self.complete(proof) is True, 'independent-completion-required')
            m.require(self.f.verify() == current, 'release-proof-stale')
            journal, guard, self.before = self.f._load()
            m.require(journal.revision == current.journal_revision and
                      self.extra.read(self.path) == self.entry, 'release-resource-drift')
            self.expected = tuple(replace(s, active=False, idle=True) for s in self.before)
            plan = dict(schema=1, owner=self.f.owner, pins=asdict(self.f.pins),
                        proof=asdict(proof), original=[asdict(s) for s in self.before],
                        admin=self._entry(guard), evo=self._entry(self.entry), evo_path=self.path,
                        fence_journal=dict(data_hex=journal.data.hex(), revision=journal.revision),
                        deleted=[], started=[], start_intent=None)
            if self.f.preparation is not None:
                from operational_preparation import reference
                plan.update(schema=2, preparation=reference(self.f.preparation))
            # JSON round trip gives the own JSON writer one unambiguous value shape.
            plan = json.loads(m.encode(plan))
            self._held(True)
            self.journal.write(None, dict(plan, stage='guard-delete-intent'))
            self.value = dict(plan, stage='guard-delete-intent')
            m.require(self.journal.read() == self.value, 'release-journal-unconfirmed')
            # Disable the old release path even if only one guard deletion succeeds.
            self.f._journal(journal, 'two-phase-release-intent', self.before, guard)
            for label, store, path, entry in (('evo', self.extra, self.path, self.entry),
                                               ('admin', self.f.store, m.GUARD, guard)):
                self._held(True)
                self.f._gate()
                m.require(store.read(path) == entry, 'release-guard-drift')
                store.delete(path, entry)
                m.require(store.read(path) is None, 'release-delete-unconfirmed')
                self._save('guard-delete-intent', deleted=self.value['deleted'] + [label])
            self._save('maintenance-committed-timer-restore-pending')
            self.committed_proof = proof
            self.ready = True
        except BaseException:
            self.ready = False
            raise m.Rejected('release-interrupted-manual-reconcile') from None

    def _observe(self):
        actual = self.read()
        m.require(type(actual) is m.TimerSnapshot and type(actual.states) is tuple and
                  len(actual.states) == len(m.TIMERS) and actual.whatsapp_timer_off is True and
                  actual.worker_off is True, 'release-snapshot-invalid')
        for s, (name, pin) in zip(actual.states, self.f.pins.timer_sha256):
            m.require(type(s) is m.TimerState and type(s.name) is str and s.name == name and
                      type(s.pin) is str and s.pin == pin and type(s.active) is bool and
                      s.idle is True, 'release-timer-drift')
        m.require(actual.states == self.expected, 'release-timer-drift')

    def _checkpoint(self, stage, **progress):
        # Only transient ProductionRead stability errors are pollable. Never retry a start.
        deadline = self.clock() + self.wait_seconds
        while self.clock() < deadline:
            self._held(False)
            m.require(self.clock() < deadline, 'release-idle-timeout')
            try:
                self._observe()
            except m.Rejected as exc:
                if str(exc) not in ('unit-unsafe', 'service-not-idle', 'timer-not-stable'):
                    raise
                self.sleep(min(0.1,max(0,deadline-self.clock())))
                continue
            with self.lock.acquire(timeout=1):
                self._held(True)
                try:
                    self._observe()
                except m.Rejected as exc:
                    if str(exc) not in ('unit-unsafe', 'service-not-idle', 'timer-not-stable'):
                        raise
                else:
                    self._save(stage, **progress)
                    return
            self.sleep(min(0.1,max(0,deadline-self.clock())))
        raise m.Rejected('release-idle-timeout')

    def restore(self):
        """Phase two, same process only. No data/route mutation or old Fence.release."""
        m.require(self.ready, 'manual-reconcile-required')
        self.ready = False
        try:
            self._held(False)
            for i, state in enumerate(self.before):
                if not state.active:
                    continue
                self._checkpoint('timer-start-intent', start_intent=state.name)
                self._held(False)
                if self.value['proof']['completion_id'].startswith('roundtrip-'):
                    m.require(self.complete(self.committed_proof) is True, 'release-return-drift')
                    self._held(False)
                self.runner('start', state.name)
                self.expected = tuple(replace(s, active=True) if n == i else s
                                      for n, s in enumerate(self.expected))
                self._checkpoint('timer-start-confirmed', start_intent=None,
                                 started=self.value['started'] + [state.name])
            self._checkpoint('released')
        except BaseException:
            raise m.Rejected('release-interrupted-manual-reconcile') from None
