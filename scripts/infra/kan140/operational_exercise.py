"""Dependency-only scheduling. The following restrictions apply to the no-cut
scope. QA_ROUNDTRIP_GENERATION_3 separately requires PREP and a bound supervisor.

MAIN must put MERGED189 scripts/infra/kan140 FIRST on sys.path before import;
never load the obsolete private operational_proxy. No CLI, discovery or live I/O.
Only maintenance guards/journals and fixed scheduler stop/start are permitted.
No Core, migration, route, owner, data, QR, worker or service configuration API.

MAIN supplies fresh trusted bounded adapters, not acknowledgement callbacks.
An OUTER process supervisor must bound ALL callbacks/filesystem operations and
the full no-cut exercise (<=1800s). Clock checks cannot interrupt blocked Python calls.
bootstrap_check(scope, operation) independently authenticates approved scope,
real lock ownership, current pins, writer/queue exclusion, parent directories and
human window, WITHOUT calling Exclusion.check or requiring guards already armed.
It must also cover postcommit host/timer restoration outside backup.lock. Base
boundary/source/process checks and phase-specific state allowances are separate:
host-policy must accept exactly reviewed restored/Persistent-job states after
commit, not require hostpaused forever. Neither journal/store gate may call
Exclusion.check (including through _deleted -> release_journal.read). Wire
Bootstrap.host_policy/journal_policy/evo_policy into the private adapters below.
Do not wire Exclusion into those bootstrap gates: that creates a policy cycle.

loaded_guard(scope, entry, deadline) is a fresh read-only loaded-routing check:
prove the EXACT owner-specific deny rules/middleware enabled on BOTH entrypoints,
not just file presence. Only a typed loaded=False observation is pollable; errors
are ambiguous. complete(scope, verification) is read-only: compare independently
captured protected baseline/final state, supply a durable evidence reference.
Independent host/Exclusion/release completion checks must resolve that reference
and approve this exercise scope, NOT pretend owner/routes were migrated.

One run, same process only. Any interruption poisons this object; journals remain
for manual reconciliation. No retry, adoption, rollback or automatic cleanup.
"""
import copy
from dataclasses import asdict, dataclass
import json
import math
import re
import time
from typing import Callable, Protocol

import maintenance_fence as m
import operational_host as h
import operational_exclusion as x
from operational_release import TwoPhaseRelease


@dataclass(frozen=True)
class ExerciseScope:
    owner: str
    pins: m.Pins
    host_pins: h.HostPins
    scope: str = x.EXERCISE_SCOPE
    evo_path: str = h.EVO_GUARD
    host_journal: str = h.HOST_JOURNAL.as_posix()
    release_journal: str = h.RELEASE_JOURNAL.as_posix()


class BootstrapCheck(Protocol):
    def __call__(self, scope: ExerciseScope, operation: str) -> bool: ...


@dataclass(frozen=True)
class LoadedGuard:
    owner: str
    entry: m.Entry
    observed_at: float
    loaded: bool


class LoadedGuardReader(Protocol):
    def __call__(self, scope: ExerciseScope, entry: m.Entry,
                 deadline: float) -> LoadedGuard: ...


@dataclass(frozen=True)
class ExerciseCompletion:
    scope: str
    owner: str
    verification: m.Verification
    completion_id: str
    baseline_sha256: str
    final_sha256: str
    no_data_cut: bool


class CompletionReader(Protocol):
    def __call__(self, scope: ExerciseScope,
                 verification: m.Verification) -> ExerciseCompletion: ...


@dataclass(frozen=True)
class LoadedAbsence:
    owner: str
    path: str
    entry: m.Entry
    proxy_id: str
    observed_at: float
    routers: dict
    middlewares: dict


class LoadedAbsenceReader(Protocol):
    def __call__(self, scope: ExerciseScope, path: str, entry: m.Entry,
                 deadline: float) -> LoadedAbsence: ...


class ConvergentStore:
    """One-shot CAS delete followed ONLY by bounded actual-loaded observations.

    MAIN constructs the admin wrapper BEFORE Fence/Exclusion construction and
    uses it as both fence.store and exclusion.guards. Exclusion.evo remains the
    real EvolutionGuardStore; only TwoPhaseRelease.extra receives an Evo wrapper.
    loaded_absence must authenticate/read the actual pinned running proxy freshly,
    returning raw router/middleware maps (not an absent=True acknowledgement).
    It must NOT call Exclusion.check or guarded journal reads during convergence.
    Missing keys mean absent only after a complete, successful rawdata read.
    The independently approved proxy_id binds that observation to this proxy.
    Outer process supervision remains mandatory for every bounded callback.
    """
    def __init__(self, store, bootstrap, *, path, loaded_absence: LoadedAbsenceReader,
                 proxy_id: str, sleep=time.sleep, wait_seconds=30):
        m.require(type(bootstrap) is Bootstrap and path in (m.GUARD, h.EVO_GUARD)
                  and callable(loaded_absence) and callable(sleep) and m.hex_pin(proxy_id)
                  and type(wait_seconds) in (int, float) and math.isfinite(wait_seconds)
                  and 0 < wait_seconds <= 120, 'convergence-bindings-required')
        self.store, self.bootstrap, self.path = store, bootstrap, path
        self.absence, self.proxy_id, self.sleep = loaded_absence, proxy_id, sleep
        self.wait_seconds, self.used, self.failed, self.entry = wait_seconds, False, False, None
        self.write_used = False

    def _path(self, path, *, delete=False):
        m.require(type(path) is str and (path == self.path or
                  not delete and self.path == m.GUARD and path == m.JOURNAL),
                  'convergence-path-denied')

    def read(self, path):
        self._path(path)
        return self.store.read(path)

    def write(self, path, expected, data):
        self._path(path)
        if path == m.JOURNAL:
            return self.store.write(path, expected, data)
        m.require(not self.failed and not self.write_used and path == m.GUARD
                  and expected is None and data == m.guard_bytes(self.bootstrap.scope.owner),
                  'convergence-write-scope')
        self.write_used = True
        try:
            self.bootstrap.boundary()
            m.require(self.bootstrap.lock.held() is True and self.store.read(path) is None,
                      'convergence-write-precondition')
            self.store.write(path, expected, data)  # Exactly once, even on unknown outcome.
            entry = self.store.read(path)
            self._entry(path, entry)
            clock = self.bootstrap.clock
            deadline = min(self.bootstrap.deadline, clock()+self.wait_seconds)
            while clock() < deadline:
                self.bootstrap.boundary()
                m.require(self.bootstrap.lock.held() is True and self.store.read(path) == entry,
                          'convergence-created-guard-drift')
                started = clock()
                observation = self.absence(self.bootstrap.scope, path, entry, deadline)
                self.bootstrap.boundary()
                m.require(clock() < deadline and self.bootstrap.lock.held() is True,
                          'convergence-write-timeout-or-lock')
                m.require(type(observation) is LoadedAbsence
                          and observation.owner == self.bootstrap.scope.owner
                          and observation.path == path and observation.entry == entry
                          and observation.proxy_id == self.proxy_id
                          and type(observation.observed_at) in (int, float)
                          and started <= observation.observed_at <= clock()
                          and type(observation.routers) is dict and type(observation.middlewares) is dict
                          and len(m.encode([observation.routers, observation.middlewares])) <= x.p.LIMIT,
                          'convergence-fresh-created-proof-required')
                # Validate every present owner rule, including partial reloads.
                self._absent(observation, entry)
                doc = json.loads(entry.data)['http']
                present = (all(name+'@file' in observation.routers for name in doc['routers'])
                           and all(name+'@file' in observation.middlewares for name in doc['middlewares']))
                m.require(self.store.read(path) == entry, 'convergence-created-guard-drift')
                if present:
                    return
                self.sleep(min(0.1, max(0, deadline-clock())))
            raise m.Rejected('convergence-created-loaded-timeout')
        except BaseException:
            self.failed = self.bootstrap.poisoned = True
            raise m.Rejected('convergence-interrupted-manual-reconcile') from None

    def _entry(self, path, entry):
        expected = (m.guard_bytes(self.bootstrap.scope.owner) if path == m.GUARD
                    else h.evo_guard(self.bootstrap.scope.owner))
        m.require(path in (m.GUARD, h.EVO_GUARD) and type(entry) is m.Entry
                  and entry.data == expected and type(entry.revision) is str
                  and 0 < len(entry.revision) <= 128 and type(entry.uid) is int
                  and type(entry.gid) is int and entry.uid == entry.gid == 0
                  and type(entry.mode) is int and entry.mode == 0o644,
                  'convergence-owned-entry-required')

    @staticmethod
    def _absent(observation, entry):
        doc = json.loads(entry.data)['http']
        remaining = False
        for name, expected in doc['routers'].items():
            key = name + '@file'
            if key not in observation.routers:
                continue
            row = observation.routers[key]
            m.require(type(row) is dict and row.get('status') == 'enabled'
                      and x.p.same_guard_router(x.p.ExternalCheck._router_config(None, row), expected),
                      'convergence-foreign-loaded-router')
            remaining = True
        for name, expected in doc['middlewares'].items():
            key = name + '@file'
            if key not in observation.middlewares:
                continue
            row = copy.deepcopy(observation.middlewares[key])
            m.require(type(row) is dict and row.pop('status', None) == 'enabled',
                      'convergence-loaded-middleware-shape')
            row.pop('usedBy', None)
            m.require(x.p.same(row, expected), 'convergence-foreign-loaded-owner')
            remaining = True
        return not remaining

    def wait_absent(self, *, also=()):
        m.require(self.used and not self.failed and self.entry is not None,
                  'convergence-manual-reconcile-required')
        try:
            self._entry(self.path, self.entry)
            m.require(type(also) is tuple and len(also) <= 1, 'convergence-extra-scope')
            for path, entry in also:
                self._entry(path, entry)
                m.require(path != self.path, 'convergence-extra-scope')
            clock = self.bootstrap.clock
            deadline = min(self.bootstrap.deadline, clock() + self.wait_seconds)
            while clock() < deadline:
                self.bootstrap.boundary()
                m.require(self.bootstrap.lock.held() is True, 'convergence-lock-required')
                m.require(self.store.read(self.path) is None, 'convergence-guard-reappeared')
                started = clock()
                observation = self.absence(self.bootstrap.scope, self.path, self.entry, deadline)
                self.bootstrap.boundary()
                m.require(clock() < deadline and self.bootstrap.lock.held() is True,
                          'convergence-timeout-or-lock')
                m.require(type(observation) is LoadedAbsence
                          and observation.owner == self.bootstrap.scope.owner
                          and observation.path == self.path and type(observation.entry) is m.Entry
                          and observation.entry == self.entry and observation.proxy_id == self.proxy_id
                          and type(observation.observed_at) in (int, float)
                          and started <= observation.observed_at <= clock()
                          and type(observation.routers) is dict and type(observation.middlewares) is dict
                          and len(m.encode([observation.routers, observation.middlewares])) <= x.p.LIMIT,
                          'convergence-fresh-loaded-proof-required')
                absent = self._absent(observation, self.entry)
                for _, entry in also:
                    absent = self._absent(observation, entry) and absent
                m.require(self.store.read(self.path) is None, 'convergence-guard-reappeared')
                if absent:
                    return
                self.sleep(min(0.1, max(0, deadline - clock())))
            raise m.Rejected('convergence-loaded-timeout')
        except BaseException:
            self.failed = self.bootstrap.poisoned = True
            raise m.Rejected('convergence-interrupted-manual-reconcile') from None

    def delete(self, path, expected):
        m.require(not self.used and not self.failed, 'convergence-manual-reconcile-required')
        self.used = True
        try:
            self._path(path, delete=True)
            self._entry(path, expected)
            self.bootstrap.boundary()
            m.require(self.bootstrap.lock.held() is True and self.store.read(path) == expected,
                      'convergence-delete-precondition')
            self.entry = expected
            self.store.delete(path, expected)  # Exactly ONCE, including ambiguous failures.
            self.wait_absent()
        except BaseException:
            self.failed = self.bootstrap.poisoned = True
            raise m.Rejected('convergence-interrupted-manual-reconcile') from None


class Bootstrap:
    """Separate trusted authorization, with narrowly named adapter gates."""
    def __init__(self, scope: ExerciseScope, lock: h.SharedLock,
                 bootstrap_check: BootstrapCheck, supervision_check: Callable[[], bool],
                 *, deadline: float, clock=time.monotonic):
        m.require(type(scope) is ExerciseScope and scope.scope in (x.EXERCISE_SCOPE, x.RETURN_SCOPE)
                  and m.hex_pin(scope.owner, 32) and type(scope.pins) is m.Pins
                  and type(scope.host_pins) is h.HostPins
                  and scope.pins.policy_sha256 == scope.host_pins.policy_sha256
                  and scope.evo_path == h.EVO_GUARD
                  and scope.host_journal == h.HOST_JOURNAL.as_posix()
                  and scope.release_journal == h.RELEASE_JOURNAL.as_posix(),
                  'exercise-bootstrap-scope')
        m.require(type(lock) is h.SharedLock and callable(bootstrap_check)
                  and callable(supervision_check) and callable(clock),
                  'exercise-bootstrap-bindings')
        now = clock()
        m.require(type(deadline) in (int, float) and math.isfinite(deadline)
                  and now < deadline <= now + x.REHEARSAL_DEADLINE, 'exercise-deadline')
        self.scope, self.lock, self.check = scope, lock, bootstrap_check
        self.supervised, self.deadline, self.clock = supervision_check, deadline, clock
        self.poisoned = False

    def boundary(self):
        m.require(not self.poisoned and self.clock() < self.deadline
                  and self.supervised() is True and self.clock() < self.deadline,
                  'exercise-deadline-or-supervision')

    def gate(self, operation):
        m.require(operation in ('host-policy', 'host-journal', 'host-pause', 'evo-guard'),
                  'exercise-bootstrap-operation')
        self.boundary()
        m.require(self.check(self.scope, operation) is True,
                  'exercise-bootstrap-required')
        self.boundary()
        return True

    def host_policy(self, pins):
        m.require(type(pins) is h.HostPins and pins == self.scope.host_pins,
                  'exercise-host-pins')
        return self.gate('host-policy')

    def journal_policy(self):
        m.require(self.lock.held() is True, 'exercise-lock-required')
        return self.gate('host-journal')

    def evo_policy(self):
        m.require(self.lock.held() is True, 'exercise-lock-required')
        return self.gate('evo-guard')


@dataclass(frozen=True)
class ReleaseBindings:
    journal: h.JsonJournal
    completion_check: Callable[[m.SuccessProof], bool]
    timers_read: Callable[[], m.TimerSnapshot]
    runner: Callable[[str, str], None]


class MaintenanceExercise:
    PREPARATION_PROTOCOL = 2
    def __init__(self, *, bootstrap: Bootstrap, host: h.HostScheduling,
                 evo_store: h.EvolutionGuardStore, fence: m.Fence,
                 exclusion: x.Exclusion, release: ReleaseBindings,
                 loaded_guard: LoadedGuardReader, complete: CompletionReader,
                 sleep=time.sleep, wait_seconds=30):
        m.require(type(bootstrap) is Bootstrap and type(host) is h.HostScheduling
                  and type(evo_store) is h.EvolutionGuardStore
                  and type(fence) is m.Fence and type(exclusion) is x.Exclusion
                  and type(release) is ReleaseBindings
                  and type(host.journal) is h.JsonJournal
                  and type(release.journal) is h.JsonJournal,
                  'exercise-binding-types')
        scope, lock = bootstrap.scope, bootstrap.lock
        m.require(host.lock is lock and host.journal.lock is lock
                  and release.journal.lock is lock and exclusion.lock is lock
                  and host.journal.path == h.HOST_JOURNAL
                  and release.journal.path == h.RELEASE_JOURNAL
                  and host.check == bootstrap.host_policy
                  and host.journal.check == bootstrap.journal_policy
                  and release.journal.check == bootstrap.journal_policy
                  and evo_store.fence == bootstrap.evo_policy
                  and host.pins == scope.host_pins and fence.pins == scope.pins
                  and fence.owner == scope.owner and fence.external is exclusion
                  and exclusion.owner == scope.owner and exclusion.pins == scope.pins
                  and exclusion.host_pins == scope.host_pins
                  and type(fence.store) is ConvergentStore and fence.store.bootstrap is bootstrap
                  and fence.store.path == m.GUARD and fence.store.wait_seconds == wait_seconds
                  and fence.store.sleep == sleep
                  and exclusion.guards is fence.store and exclusion.evo is evo_store
                  and exclusion.release is release.journal
                  and x.reviewed_scope(exclusion.manifest, scope.scope)
                  and exclusion.end == bootstrap.deadline,
                  'exercise-binding-scope')
        m.require(all(callable(c) for c in (loaded_guard, complete, sleep,
                  release.completion_check, release.timers_read, release.runner))
                  and type(wait_seconds) in (int, float) and math.isfinite(wait_seconds)
                  and 0 < wait_seconds <= 120, 'exercise-adapters-required')
        self.bootstrap, self.scope, self.lock = bootstrap, scope, lock
        self.host, self.evo, self.fence, self.exclusion = host, evo_store, fence, exclusion
        self.release_bindings, self.loaded, self.complete = release, loaded_guard, complete
        self.sleep, self.wait_seconds = sleep, wait_seconds
        self.used, self.failed, self.phase = False, False, 'new'
        self.release, self.proof = None, None
        self.preparation, self.preparation_check = None, None

    def _held(self, state=True):
        self.bootstrap.boundary()
        m.require(self.lock.held() is state, 'exercise-lock-state')

    def _save(self, stage, **evidence):
        self._held()
        self.host.verify_paused()
        self.host._save('paused', exercise=dict(schema=1, scope=self.scope.scope,
            owner=self.scope.owner, stage=stage, **evidence))
        self._held()

    def _wait_loaded(self, entry):
        clock = self.bootstrap.clock
        deadline = min(self.bootstrap.deadline, clock() + self.wait_seconds)
        while clock() < deadline:
            self._held()
            self.bootstrap.evo_policy()
            m.require(self.evo.read(h.EVO_GUARD) == entry, 'exercise-evo-drift')
            started = clock()
            observation = self.loaded(self.scope, entry, deadline)
            self._held()
            m.require(clock() < deadline, 'exercise-loaded-timeout')
            m.require(type(observation) is LoadedGuard
                      and observation.owner == self.scope.owner and observation.entry == entry
                      and type(observation.observed_at) in (int, float)
                      and started <= observation.observed_at <= clock()
                      and type(observation.loaded) is bool, 'exercise-loaded-proof')
            m.require(self.evo.read(h.EVO_GUARD) == entry, 'exercise-evo-drift')
            if observation.loaded:
                return
            self.sleep(min(0.1, max(0, deadline - clock())))
        raise m.Rejected('exercise-loaded-timeout')

    def run(self) -> m.SuccessProof:
        m.require(not self.used and not self.failed, 'exercise-manual-reconcile-required')
        self.used = True
        try:
            returning = self.scope.scope == x.RETURN_SCOPE
            if returning:
                from roundtrip_release import Completion
                m.require(type(self.complete) is Completion and self.preparation is not None
                          and self.complete is self.host.complete is self.exclusion.complete
                          is self.release_bindings.completion_check
                          and self.complete.lock is self.lock and self.complete.scope == self.scope
                          and self.complete.prepared == self.preparation, 'roundtrip-binding')
            self.phase = 'lock'
            self._held(False)
            with self.lock.acquire(timeout=1):
                self._held()
                self.phase = 'host-pause'
                if self.preparation is not None:
                    from operational_preparation import Prepared
                    m.require(type(self.preparation) is Prepared and callable(self.preparation_check)
                              and self.preparation_check(self.preparation) == self.preparation
                              and self.preparation.owner == self.scope.owner
                              and self.preparation.pins == self.scope.pins,
                              'exercise-preparation-unproven')
                self.bootstrap.gate('host-pause')
                self.host.pause()
                self.host.verify_paused()
                self.phase = 'evo-preflight'
                self.bootstrap.evo_policy()
                m.require(self.evo.read(h.EVO_GUARD) is None, 'exercise-existing-evo-guard')
                m.require(self.release_bindings.journal.read() is None,
                          'exercise-existing-release')
                raw = h.evo_guard(self.scope.owner)
                self.phase = 'evo-intent'
                self._save('evo-write-intent', path=h.EVO_GUARD, data_sha256=m.sha(raw))
                self.phase = 'evo-write'
                self.bootstrap.evo_policy()
                self.evo.write(h.EVO_GUARD, None, raw)
                entry = self.evo.read(h.EVO_GUARD)
                m.require(type(entry) is m.Entry and entry.data == raw
                          and type(entry.revision) is str and 0 < len(entry.revision) <= 128
                          and type(entry.uid) is int and type(entry.gid) is int
                          and entry.uid == entry.gid == 0
                          and type(entry.mode) is int and entry.mode == 0o644,
                          'exercise-evo-write-unconfirmed')
                self._save('evo-written', entry=asdict(entry) | {'data': raw.hex()})
                self.phase = 'evo-loaded'
                self._wait_loaded(entry)
                self._save('evo-loaded', revision=entry.revision)
                self.phase = 'fence-arm'
                self._held()
                verification = (self.fence.arm() if self.preparation is None else
                                self.fence.arm_prepared(self.preparation, self.preparation_check))
                self.phase = 'mark-armed'
                self._held()
                self.exclusion.mark_armed(verification)
                self._save('armed', verification=asdict(verification))
                self.phase = 'completion'
                if returning:
                    completion = self.complete.execute(verification, self.exclusion.manifest)
                else:
                    completion = self.complete(self.scope, verification)
                    self._held()
                    m.require(type(completion) is ExerciseCompletion
                          and completion.scope == self.scope.scope
                          and completion.owner == self.scope.owner
                          and type(completion.verification) is m.Verification
                          and completion.verification == verification
                          and completion.no_data_cut is True
                          and m.hex_pin(completion.baseline_sha256)
                          and completion.baseline_sha256 == completion.final_sha256
                          and type(completion.completion_id) is str
                          and re.fullmatch('[A-Za-z0-9_-]{1,128}', completion.completion_id),
                          'exercise-completion-proof')
                self._held()
                m.require(self.fence.verify() == verification, 'exercise-verification-drift')
                self._save('exercise-completed', completion=asdict(completion))
                self.proof = m.SuccessProof(verification, completion.completion_id)
                bindings = self.release_bindings
                evo_release = ConvergentStore(self.evo, self.bootstrap, path=h.EVO_GUARD,
                    loaded_absence=self.fence.store.absence, proxy_id=self.fence.store.proxy_id,
                    sleep=self.sleep, wait_seconds=self.wait_seconds)
                self.release = TwoPhaseRelease(self.fence, evo_release, h.EVO_GUARD, entry,
                    bindings.completion_check, bindings.journal, self.lock,
                    bindings.timers_read, bindings.runner, clock=self.bootstrap.clock,
                    sleep=self.sleep, wait_seconds=self.wait_seconds)
                self.phase = 'host-commit'
                self._held()
                self.host.commit(self.proof)
                self.phase = 'release-commit'
                self._held()
                self.release.commit(self.proof)
                self._held()
                # One fresh actual-loaded frame must prove BOTH guards absent
                # before leaving the lock and allowing any scheduler restoration.
                self.phase = 'release-convergence'
                self.fence.store.wait_absent(also=((h.EVO_GUARD, entry),))
                m.require(self.evo.read(h.EVO_GUARD) is None, 'exercise-evo-reappeared')
                self._held()
            self.phase = 'release-restore'
            self._held(False)
            self.release.restore()
            self.phase = 'host-restore'
            self._held(False)
            self.host.restore()
            self._held(False)
            self.phase = 'completed'
            return self.proof
        except BaseException:
            self.failed = self.bootstrap.poisoned = True
            # Do not perform another write/command after an ambiguous outcome.
            raise m.Rejected('exercise-interrupted-manual-reconcile') from None
