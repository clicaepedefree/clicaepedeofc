"""PRIVATE bounded read-only bootstrap check for the NO_DATA_CUT exercise.

MAIN puts merged189 scripts/infra/kan140 FIRST on sys.path; no loader here.
No CLI, SSH, commands, journal reads, owned-guard requirements or mutation APIs.
Exclusion._sources and (under lock) Exclusion._boundary execute directly. NEVER
call Exclusion.check/_host/_panel_proxy/_deleted or guarded journal/store reads.
Panel/API/proxy authorization remains MAIN's separate binding; this class does
not claim those checks, production completeness or continuous OS exclusion.

All readers below must be trusted, fresh, exhaustive and independently bounded.
MAIN MUST supervise the whole process: deadline checks cannot interrupt blocked
callbacks. original_states is the trusted pre-pause host frame, NOT pin approval.
After binding, HostScheduling owns before/current state; getters must return the
same in-process instances, never reconstructed state. They may initially return
None to close construction order, but never disappear/replace a seen instance.

classify(context, processes, rows, idle) must independently identify Persistent
dispatch using executable/source/cgroup/process/job provenance, NOT just a unit
name. Return PersistentActivities, not True. Every selected service must map to
an originally active timer whose start intent/confirmation exists on THIS host
or TwoPhaseRelease instance. Before commit no running/queued writer is tolerated
under lock. After verified completion and both guard removals, source-attributed
application jobs may be observed during journal checkpoints; OS updaters may not.
The ordinary process_contract still independently checks ALL actors, including
classified work and the approved shutdown listener; no filtering before checks.

The legacy host journal label 'owner-routes-committed' denotes EXERCISE completion
only here. It does NOT assert a route/owner/data cut. No adoption/recovery API;
any rejected observation poisons this checker for manual reconciliation.
"""
import copy
from dataclasses import asdict, dataclass
import math
import os
import threading
import time
from typing import Callable

import maintenance_fence as m
import operational_host as h
import operational_exclusion as x
from operational_exercise import ExerciseScope
from operational_release import TwoPhaseRelease


@dataclass(frozen=True)
class ReadBindings:
    source_reader: Callable
    directory_reader: Callable
    binary_reader: Callable
    independent_flock: Callable
    host_inventory: Callable
    process_contract: Callable
    helper_identity: Callable
    idle_boundary_reader: Callable
    host_instance: Callable
    release_instance: Callable
    classify: Callable
    supervision_check: Callable


class AppJobEntered(m.Rejected):
    """A torn application observation after validating the sampled actors."""

    def __init__(self, reason, *, pending=()):
        super().__init__(reason)
        self.pending = pending


class ReleaseSample:
    """Evidence local to one postcommit gate, including its single fresh read."""
    def __init__(self):
        self.started_us = time.monotonic_ns() // 1000
        self.jobs = {}
        self.roots = {}
        self.verified = {}
        self.live = {}
        self.torn = set()
        self.host_phase = False
        self.exited = set()
        self.seen = {}
        self.post_pids = {}
        self.settle_until = None

    def observe(self, unit, job):
        if job in ('', '0'):
            return
        m.require(type(job) is str and job.isascii() and job.isdigit()
                  and not job.startswith('0') and len(job) <= 10
                  and self.jobs.setdefault(unit, job) == job
                  and len(set(self.jobs.values())) == len(self.jobs), 'bootstrap-replaced-job')


@dataclass(frozen=True)
class RestoreContext:
    proof: m.SuccessProof
    allowed_pairs: tuple  # ((exact service unit, exact originally active timer), ...)


@dataclass(frozen=True)
class PersistentActivities:
    proof: m.SuccessProof
    processes: tuple  # exact current h.Process identities, including start/cgroup
    unit_pairs: tuple  # selected subset of RestoreContext.allowed_pairs


class BootstrapReadCheck:
    PREPARATION_PROTOCOL = 2
    OPERATIONS = ('host-policy', 'host-journal', 'host-pause', 'evo-guard')

    def __init__(self, scope: ExerciseScope, manifest: dict, approved_sha256: str,
                 *, lock: h.SharedLock, bindings: ReadBindings, original_states: tuple,
                 boot_id: str, deadline: float, clock=time.monotonic, read_seconds=5,
                 preparation_check=None, completed_app=None):
        m.require(type(scope) is ExerciseScope and scope.scope in (x.EXERCISE_SCOPE, x.RETURN_SCOPE)
                  and type(manifest) is dict and m.hex_pin(approved_sha256)
                  and m.sha(m.encode(manifest)) == approved_sha256
                  and scope.pins.policy_sha256 == scope.host_pins.policy_sha256 == approved_sha256
                  and x.reviewed_scope(manifest, scope.scope)
                  and manifest.get('owner') == scope.owner and m.hex_pin(scope.owner, 32)
                  and manifest.get('exclusive_window') is True
                  and manifest.get('complete_known_sources') is True
                  and manifest.get('no_signal_human_window') is True
                  and manifest.get('no_shutdown_human_window') is True
                  and manifest.get('lock_id') == scope.pins.lock_id
                  and manifest.get('writer_scope_sha256') == scope.pins.writer_scope_sha256,
                  'bootstrap-approved-exercise-required')
        m.require(x.p.same(manifest.get('host_unit_pins'), scope.host_pins.units)
                  and x.p.same(manifest.get('host_source_pins'), scope.host_pins.sources)
                  and x.p.same(manifest.get('timer_pins'), scope.pins.timer_sha256)
                  and tuple(n for n, _ in scope.host_pins.units) == h.HOST_UNITS + h.HOST_JOBS
                  and tuple(n for n, _ in scope.pins.timer_sha256) == m.TIMERS
                  and all(m.hex_pin(pin) for _, pin in scope.host_pins.units +
                          scope.host_pins.sources + scope.pins.timer_sha256), 'bootstrap-pin-scope')
        for name in ('files', 'directory_entries', 'binaries'):
            rows = manifest.get(name)
            m.require(type(rows) is dict and 0 < len(rows) <= 256
                      and all(x.path_ok(path) for path in rows), 'bootstrap-source-scope')
        m.require(type(bindings) is ReadBindings and all(callable(c) for c in vars(bindings).values())
                  and type(lock) is h.SharedLock and type(boot_id) is str and 0 < len(boot_id) <= 128,
                  'bootstrap-read-bindings')
        m.require(type(original_states) is tuple and len(original_states) == len(h.HOST_UNITS)
                  and tuple(row[0] for row in original_states) == h.HOST_UNITS
                  and all(type(row) is tuple and len(row) == 3 and
                          (row[1], row[2]) in (('inactive', 'dead'),
                          ('active', 'waiting' if row[0].endswith('.timer') else 'running'))
                          for row in original_states), 'bootstrap-original-state')
        idle = manifest.get('idle_boundary')
        m.require(type(idle) is dict and set(idle) == {'apt_lock_paths', 'job_units'}
                  and type(idle['apt_lock_paths']) is list and 0 < len(idle['apt_lock_paths']) <= 16
                  and len(set(idle['apt_lock_paths'])) == len(idle['apt_lock_paths'])
                  and all(x.path_ok(path) for path in idle['apt_lock_paths'])
                  and type(idle['job_units']) is list and 0 < len(idle['job_units']) <= 32
                  and len(set(idle['job_units'])) == len(idle['job_units'])
                  and all(type(u) is str and u.endswith(('.service', '.timer', '.target'))
                          for u in idle['job_units'])
                  and set(h.HOST_UNITS + h.HOST_JOBS) <= set(idle['job_units']),
                  'bootstrap-idle-scope')
        m.require({timer[:-6]+'.service' for timer in m.TIMERS} <= set(idle['job_units']),
                  'bootstrap-application-job-scope')
        now = clock()
        m.require(type(deadline) in (int, float) and math.isfinite(deadline)
                  and now < deadline <= now + x.deadline_limit(manifest) and type(read_seconds) in (int, float)
                  and math.isfinite(read_seconds) and 0 < read_seconds <= 30, 'bootstrap-deadline')
        self.scope, self.manifest, self.sha = scope, copy.deepcopy(manifest), approved_sha256
        self.pins, self.host_pins, self.lock = scope.pins, scope.host_pins, lock
        self.bindings, self.boot_id = bindings, boot_id
        self.clock, self.end, self.read_seconds = clock, deadline, read_seconds
        self.thread = threading.current_thread()
        self.original = {u: (a, s) for u, a, s in original_states}
        self.failed = self.running = False
        self.release_units = ()
        self.sample = None
        self.completed_app = completed_app
        self.initial_jobs = None
        self.host = self.release = None
        self.until = deadline
        m.require(preparation_check is None or callable(preparation_check),
                  'bootstrap-preparation-binding')
        self.preparation_check = preparation_check
        # Only source and boundary methods use these attributes; no Exclusion
        # object or owned-guard callback is constructed or consulted.
        self.source = lambda *a: self._read(bindings.source_reader, *a)
        self.directories = lambda *a: self._read(bindings.directory_reader, *a)
        self.binary = lambda *a: self._read(bindings.binary_reader, *a)
        self.flock = lambda: self._read(bindings.independent_flock)
        self.supervised = lambda: self._read(bindings.supervision_check)

    def _time(self):
        m.require(threading.current_thread() is self.thread and self.clock() < self.until
                  and self.clock() < self.end, 'bootstrap-read-deadline')

    def _read(self, fn, *args):
        self._time()
        result = fn(*args)
        self._time()
        return result

    def _boundary(self, held):
        self._time()
        if held:
            x.Exclusion._boundary(self)
        else:
            m.require(self.supervised() is True, 'bootstrap-supervision-required')
            frame = self.flock()
            m.require(type(frame) is x.FlockIdentity and frame.lock_id == self.pins.lock_id
                      and type(frame.pid) is int and frame.pid == os.getpid()
                      and frame.held is False and self.lock.held() is False,
                      'bootstrap-real-unlocked-boundary')
        self._time()

    def _instances(self):
        host = self._read(self.bindings.host_instance)
        release = self._read(self.bindings.release_instance)
        m.require((host is None and self.host is None) or
                  (type(host) is h.HostScheduling and not host.failed and host.lock is self.lock
                   and host.pins == self.host_pins and (self.host is None or host is self.host)),
                  'bootstrap-host-instance')
        m.require((release is None and self.release is None) or
                  (type(release) is TwoPhaseRelease and release.lock is self.lock
                   and release.f.owner == self.scope.owner and release.f.pins == self.pins
                   and (self.release is None or release is self.release)), 'bootstrap-release-instance')
        self.host, self.release = host, release
        return host, release

    def _context(self, host, release):
        if host is None or release is None or host.value is None or release.value is None:
            return None
        plan = release.value
        if plan.get('stage') not in ('maintenance-committed-timer-restore-pending',
                                    'timer-start-intent', 'timer-start-confirmed', 'released'):
            return None
        proof = getattr(host, 'proof', None)
        row = host.value.get('exercise', {}).get('completion', {})
        if self.scope.scope == x.RETURN_SCOPE:
            from roundtrip_release import valid_record
            complete = valid_record(row, self.scope, plan.get('preparation'))
        else:
            complete = (row.get('no_data_cut') is True and m.hex_pin(row.get('baseline_sha256'))
                        and row.get('baseline_sha256') == row.get('final_sha256'))
        m.require(type(proof) is m.SuccessProof and type(proof.verification) is m.Verification
                  and proof.verification.owner == self.scope.owner
                  and proof.verification.writer_scope_sha256 == self.pins.writer_scope_sha256
                  and row.get('scope') == self.scope.scope and row.get('owner') == self.scope.owner
                  and complete
                  and row.get('completion_id') == host.value.get('completion_id') == proof.completion_id
                  and x.p.same(row.get('verification'), asdict(proof.verification))
                  and plan.get('owner') == self.scope.owner
                  and x.p.same(plan.get('pins'), asdict(self.pins))
                  and x.p.same(plan.get('proof'), asdict(proof))
                  and plan.get('deleted') == ['evo', 'admin'] and release.used is True,
                  'bootstrap-same-exercise-commit-required')
        pairs = []
        for value, original, timers in ((plan, getattr(release, 'before', ()), m.TIMERS),):
            m.require(type(original) is tuple and tuple(s.name for s in original) == timers
                      and all(type(s) is m.TimerState and type(s.active) is bool and s.idle is True
                              and (s.name, s.pin) in self.pins.timer_sha256 for s in original),
                      'bootstrap-release-original')
            started, intent = value.get('started'), value.get('start_intent')
            eligible = tuple(s.name for s in original if s.active)
            m.require(x.p.same(value.get('original'), [asdict(state) for state in original]),
                      'bootstrap-release-original-drift')
            self._progress(value,eligible,'maintenance-committed-timer-restore-pending',
                           'timer-start-intent','timer-start-confirmed','released')
            pairs.extend((u[:-6] + '.service', u) for u in eligible if u in started or u == intent)
        m.require(x.p.same(host.value.get('pins'),asdict(self.host_pins)), 'bootstrap-host-journal-pins')
        host_eligible = tuple(u for u in h.HOST_UNITS if self.original[u][0] == 'active')
        self._progress(host.value,host_eligible,'owner-routes-committed',
                       'start-intent','start-confirmed','restored')
        if host.restoring:
            started, intent = host.value.get('started'), host.value.get('start_intent')
            eligible = tuple(u for u in h.HOST_UNITS if u.endswith('.timer') and self.original[u][0] == 'active')
            m.require(type(started) is list and len(set(started)) == len(started)
                      and all(u in h.HOST_UNITS and self.original[u][0] == 'active' for u in started)
                      and (intent is None or intent in h.HOST_UNITS and self.original[intent][0] == 'active'),
                      'bootstrap-host-start-scope')
            pairs.extend((u[:-6] + '.service', u) for u in eligible if u in started or u == intent)
        return RestoreContext(proof, tuple(pairs))

    @staticmethod
    def _progress(value, eligible, initial, starting, confirmed, final):
        started,intent,stage = value.get('started'),value.get('start_intent'),value.get('stage')
        m.require(type(started) is list and len(started) <= len(eligible)
                  and tuple(started) == eligible[:len(started)], 'bootstrap-restore-progress-order')
        if stage == initial:
            valid = started == [] and intent is None
        elif stage == starting:
            valid = len(started) < len(eligible) and intent == eligible[len(started)]
        elif stage == confirmed:
            valid = len(started) > 0 and intent is None
        elif stage == final:
            valid = tuple(started) == eligible and intent is None
        else:
            valid = False
        m.require(valid, 'bootstrap-restore-progress-stage')

    @staticmethod
    def _process(proc):
        m.require(type(proc) is h.Process and type(proc.pid) is int and proc.pid > 0
                  and type(proc.start) is str and proc.start.isascii() and proc.start.isdigit()
                  and type(proc.argv) is tuple and all(type(a) is str for a in proc.argv)
                  and type(proc.exe) is str and type(proc.cgroup) is str, 'bootstrap-process-shape')

    def _idle(self):
        started = time.time_ns()
        frame = self._read(self.bindings.idle_boundary_reader)
        m.require(type(frame) is x.IdleBoundary and frame.boot_id == self.boot_id
                  and type(frame.observed_at_ns) is int and started <= frame.observed_at_ns <= time.time_ns()
                  and frame.queued_shutdown == () and type(frame.queued_shutdown) is tuple
                  and frame.scheduled_shutdown is None
                  and type(frame.unclassified_updates) is tuple
                  and len(frame.unclassified_updates) <= 8192
                  and len(set(frame.unclassified_updates)) == len(frame.unclassified_updates)
                  and all(type(row) is tuple and len(row) == 2 and type(row[0]) is int
                          and row[0] > 0 and type(row[1]) is str and row[1].isascii()
                          and row[1].isdigit() for row in frame.unclassified_updates),
                  'bootstrap-idle-boundary')
        return frame

    @staticmethod
    def _updates(frame, activities):
        # The reader reports every updater. Only the independently classified
        # same-exercise processes may explain it; never filter unknown actors.
        approved = {(proc.pid, proc.start) for proc in activities}
        m.require(all(row in approved for row in frame.unclassified_updates),
                  'bootstrap-unclassified-update-observation')

    def _activities(self, context, processes, rows, frame, held):
        if context is None:
            return (), ()
        result = self._read(self.bindings.classify, context, processes, copy.deepcopy(rows), frame)
        m.require(type(result) is PersistentActivities and type(result.proof) is m.SuccessProof
                  and result.proof == context.proof and type(result.processes) is tuple
                  and len(result.processes) <= len(processes) and type(result.unit_pairs) is tuple
                  and len(result.unit_pairs) <= len(context.allowed_pairs)
                  and len(set(result.unit_pairs)) == len(result.unit_pairs)
                  and all(pair in context.allowed_pairs for pair in result.unit_pairs)
                  and all(proc in processes for proc in result.processes)
                  and len({proc.pid for proc in result.processes}) == len(result.processes),
                  'bootstrap-persistent-classification')
        for proc in result.processes:
            self._process(proc)
            m.require(any('/' + unit in proc.cgroup.splitlines()[i].split(':')[-1].split('/..')[0]
                          and unit in proc.cgroup.splitlines()[i].split(':')[-1].split('/')
                          for unit, _ in result.unit_pairs for i in range(len(proc.cgroup.splitlines()))),
                      'bootstrap-persistent-cgroup')
        if held:
            # Only postcommit application jobs may be observed while journaling
            # restoration. No data/config cut is still in progress; OS updaters
            # remain excluded under this lock. Precommit has no restore context.
            m.require(all(unit.startswith('kan') for unit,_ in result.unit_pairs),
                      'bootstrap-os-writer-under-lock')
        return result.processes, tuple(u for u, _ in result.unit_pairs)

    def _queues(self, frame, processes, units, *, sample=None):
        scope = self.manifest['idle_boundary']
        pids = {p.pid for p in processes}
        m.require(type(frame.apt_locks) is tuple and len(frame.apt_locks) == len(scope['apt_lock_paths'])
                  and all(type(row) is tuple and len(row) == 2 and row[0] == path
                          and type(row[1]) is tuple and len(row[1]) <= len(pids)
                          and all(type(pid) is int and pid in pids for pid in row[1])
                          for row, path in zip(frame.apt_locks, scope['apt_lock_paths'])),
                  'bootstrap-apt-locks-busy')
        m.require(type(frame.unit_jobs) is tuple and len(frame.unit_jobs) == len(scope['job_units'])
                  and all(type(row) is tuple and len(row) == 2 and row[0] == unit
                          and type(row[1]) is str and (row[1] in ('', '0') or
                          unit in units and row[1].isascii() and row[1].isdigit())
                          for row, unit in zip(frame.unit_jobs, scope['job_units'])), 'bootstrap-queued-job')
        jobs = {unit: job for unit, job in frame.unit_jobs if job not in ('', '0')}
        m.require(type(frame.systemd_jobs) is tuple and len(frame.systemd_jobs) <= len(units)
                  and all(type(row) is tuple and len(row) == 2 and row[1] in units
                          and type(row[0]) is str and row[0].isascii() and row[0].isdigit()
                          and not row[0].startswith('0') for row in frame.systemd_jobs)
                  and len({job for job, _ in frame.systemd_jobs}) == len(frame.systemd_jobs)
                  and len({unit for _, unit in frame.systemd_jobs}) == len(frame.systemd_jobs),
                  'bootstrap-systemd-queue')
        listed = {unit: job for job, unit in frame.systemd_jobs}
        if sample is None:
            m.require(jobs == listed, 'bootstrap-systemd-queue')
            return
        for unit, job in (*jobs.items(), *listed.items()):
            sample.observe(unit, job)
        missing = jobs.keys() ^ listed.keys()
        m.require(len(missing) <= 2, 'bootstrap-systemd-queue')
        sample.torn = missing
        return jobs | listed

    def release_queue_changed(self, frame):
        # Candidate evidence only. No queue entry here grants actor admission.
        self._updates(frame, ())
        jobs = self._queues(frame, (), self.release_units, sample=self.sample)
        if self.initial_jobs is None:
            self.initial_jobs = jobs
        return bool(self.sample.torn) or jobs != self.initial_jobs

    def _helper(self, proc, rows):
        identity = self._read(self.bindings.helper_identity, proc)
        approval = self.manifest.get('shutdown_helper', {})
        mode = approval.get('mode', 'LOADED_IDENTITY')
        common = (identity.pid == proc.pid and identity.start == proc.start and identity.argv == proc.argv
                  and identity.exe == proc.exe and identity.boot_id == self.boot_id
                  and m.hex_pin(identity.exe_fd_sha256)
                  and 'unattended-upgrades.service' in proc.cgroup.split(':')[-1].strip().split('/')
                  and rows['unattended-upgrades.service'].get('MainPID') == str(proc.pid))
        if mode == x.TRUSTED_LISTENER:
            m.require(type(identity) is x.ExistingOSShutdownListener and common
                      and identity.cgroup == proc.cgroup and identity.main_pid == proc.pid
                      and x.p.same(asdict(identity), approval.get('identity'))
                      and approval.get('loaded_script_bytes') == 'UNPROVEN'
                      and approval.get('loaded_script_integrity') == 'UNPROVEN'
                      and approval.get('actor_trust_assumption') == x.ACTOR_ASSUMPTION,
                      'bootstrap-listener-identity')
        else:
            m.require(mode == 'LOADED_IDENTITY' and type(identity) is x.HelperIdentity and common
                      and type(identity.source_identity) is str and identity.source_identity
                      and x.p.same(asdict(identity), {k: v for k, v in approval.items() if k != 'mode'}),
                      'bootstrap-helper-identity')
        return identity

    def _host_frame(self, host, context, held, pending=()):
        if self.sample is not None:
            self.initial_jobs = None
            self.sample.live.clear()
            self.sample.verified.clear()
            self.sample.torn.clear()
        evidence = self._read(self.bindings.host_inventory)
        m.require(type(evidence) is dict and evidence.get('units') == self.host_pins.units
                  and evidence.get('sources') == self.host_pins.sources, 'bootstrap-host-pin-drift')
        rows, processes = evidence['states'], evidence['processes']
        m.require(type(rows) is dict and set(rows) == set(h.HOST_UNITS + h.HOST_JOBS)
                  and type(processes) is tuple and len(processes) <= 8192, 'bootstrap-host-frame')
        expected = self.original if host is None or host.expected is None else host.expected
        m.require(type(expected) is dict and set(expected) == set(h.HOST_UNITS)
                  and all(type(state) is tuple and state in (('inactive', 'dead'), self.original[u])
                          for u, state in expected.items()), 'bootstrap-host-expected')
        if host is not None and host.value is not None:
            m.require(h.HostScheduling._state(host.value['before']) == self.original,
                      'bootstrap-host-original-drift')
        for proc in processes:
            self._process(proc)
        m.require(len({p.pid for p in processes}) == len(processes), 'bootstrap-process-reused')
        frame = self._idle()
        if (self.sample and self.sample.host_phase and not held
                and (frame.unclassified_updates or any(owners for _, owners in frame.apt_locks)
                     or any(unit.startswith('apt-') for _, unit in frame.systemd_jobs))):
            # Keep the strict, independently attributed OS path. Never discard
            # an updater observation as a torn application sample.
            m.require(not pending and not self.sample.jobs, 'bootstrap-update-during-resample')
            self.sample = None
            self.release_units = ()
        if self.release_units:
            self.release_queue_changed(frame)
        job_entered = False
        drift = None
        try:
            activities, busy_units = self._activities(context, processes, rows, frame, held)
        except AppJobEntered as exc:
            # Scheduling checked the actors. No activity is admitted here;
            # finish validating the original host before discarding it.
            activities, busy_units = (), self.release_units
            drift = exc
            job_entered = True
        if self.sample and not job_entered:
            required = dict(pending)
            if self.sample.host_phase:
                for unit in self.sample.jobs:
                    required.setdefault(unit, None)
            for unit, pid in self.sample.seen.items():
                m.require(required.get(unit) in (None, pid), 'bootstrap-root-replaced')
                required[unit] = pid
            pending = required.items()
        for unit, pid in pending:
            post_pid = self.sample.post_pids.get(unit)
            vanished = unit in self.sample.jobs and unit not in self.initial_jobs
            if (self.sample.host_phase or unit in self.sample.seen) and unit in self.sample.jobs:
                vanished = unit not in busy_units
                m.require(unit not in self.sample.exited or vanished, 'bootstrap-root-reappeared')
            if post_pid is not None:
                m.require(vanished and unit not in busy_units
                          and all(proc.pid != post_pid for proc in processes),
                          'bootstrap-post-reappeared')
            if post_pid is None and pid is not None and self.sample.live.get(unit) == pid:
                continue
            if pid is None and not vanished:
                continue
            m.require(vanished and unit not in busy_units and all(proc.pid != pid for proc in processes)
                      and callable(self.completed_app)
                      and self._read(self.completed_app, unit, self.sample.jobs[unit], pid,
                                     self.boot_id, self.sample.started_us,
                                     *((post_pid,) if post_pid is not None else ())) is True,
                      'bootstrap-unverified-new-root')
        self._updates(frame, activities)
        if not (self.sample and self.sample.torn and job_entered):
            self._queues(frame, activities, busy_units)
        helpers = []
        for proc in processes:
            text = (' '.join(proc.argv) + ' ' + proc.exe).lower()
            m.require(not ('prune' in text and any(v in text for v in ('docker', 'containerd'))),
                      'bootstrap-prune-writer')
            if 'unattended-upgrade' in text:
                helpers.append(proc)
            if any(v in text for v in ('/apt-get', '/apt ', '/dpkg', 'apt.systemd.daily')):
                m.require(proc in activities, 'bootstrap-unclassified-updater')
        m.require(len(helpers) <= 1 and (self.manifest.get('shutdown_helper', {}).get('mode') !=
                  x.TRUSTED_LISTENER or len(helpers) == 1), 'bootstrap-helper-count')
        identities = []
        for unit, row in rows.items():
            m.require(type(row) is dict and row.get('NeedDaemonReload') == 'no'
                      and row.get('Job') == dict(frame.unit_jobs)[unit], 'bootstrap-unit-job')
            state = (row.get('ActiveState'), row.get('SubState'))
            if unit in h.HOST_UNITS:
                m.require(state == expected[unit], 'bootstrap-host-state-drift')
            elif unit == 'unattended-upgrades.service' and helpers:
                m.require(state == ('active', 'running'), 'bootstrap-helper-not-running')
            elif unit in busy_units:
                m.require(state in (('inactive', 'dead'), ('active', 'running'),
                          ('activating', 'start'), ('activating','start-pre'), ('activating','start-post'),
                          ('deactivating', 'stop'), ('deactivating','stop-post')), 'bootstrap-persistent-state')
            else:
                m.require(state == ('inactive', 'dead'), 'bootstrap-host-job-active')
            if unit in h.HOST_JOBS and unit not in busy_units:
                m.require(row.get('Result') == 'success' and row.get('ExecMainStatus') == '0',
                          'bootstrap-host-job-failed')
            if state == ('inactive', 'dead') and unit.endswith('.service'):
                m.require(row.get('MainPID') == '0', 'bootstrap-inactive-mainpid')
        for proc in helpers:
            identities.append((proc, self._helper(proc, rows)))
        if not job_entered:
            try:
                m.require(self._read(self.bindings.process_contract, processes, copy.deepcopy(rows), self.host_pins)
                          is True, 'bootstrap-process-contract')
            except AppJobEntered as exc:
                drift = exc
                job_entered = True
        # A new job needs a fresh inventory before checking the next queue.
        # Always recheck the original helper identities, even on resample.
        if not job_entered:
            later = self._idle()
            if self.release_units and self.release_queue_changed(later):
                job_entered = True
            else:
                self._updates(later, activities)
                self._queues(later, activities, busy_units)
        for proc, identity in identities:
            m.require(self._read(self.bindings.helper_identity, proc) == identity,
                      'bootstrap-helper-reused')
        if drift is not None:
            raise drift
        if job_entered:
            raise AppJobEntered('restore-job-observation-drift')
        return evidence

    def __call__(self, scope: ExerciseScope, operation: str, *, inventory=False):
        m.require(not self.failed and not self.running, 'bootstrap-manual-reconcile-required')
        self.running = True
        try:
            self.until = min(self.end, self.clock() + self.read_seconds)
            m.require(type(scope) is ExerciseScope and scope == self.scope and operation in self.OPERATIONS
                      and m.sha(m.encode(self.manifest)) == self.sha, 'bootstrap-scope-drift')
            held = self.lock.held()
            m.require(type(held) is bool and (held or operation == 'host-policy'), 'bootstrap-lock-required')
            self._boundary(held)
            host, release = self._instances()
            context = self._context(host, release)
            m.require(held or context is not None, 'bootstrap-outside-commit-required')
            if self.preparation_check is not None:
                m.require(self._read(self.preparation_check, scope, host, release) is True,
                          'bootstrap-preparation-unproven')
            x.Exclusion._sources(self)
            host_phase = (context is not None and host.restoring
                          and release.value['stage'] == 'released'
                          and operation in ('host-policy', 'host-journal'))
            m.require(not inventory or host_phase and not held, 'bootstrap-inventory-scope')
            if host_phase or (held and operation == 'host-journal' and context is not None
                    and not host.restoring and host.value['stage'] == 'owner-routes-committed'
                    and release.value['stage'] in ('timer-start-intent', 'timer-start-confirmed')):
                self.release_units = tuple(unit for unit, timer in context.allowed_pairs
                                           if timer in m.TIMERS)
                self.sample = ReleaseSample()
                self.sample.host_phase = host_phase
            try:
                evidence = self._host_frame(host, context, held)
            except AppJobEntered as drift:
                # One fresh frame, no effect replay or deadline reset.
                m.require(bool(self.release_units) or (not held and context is not None and host.restoring
                          and release.value['stage'] == 'released'
                          and self.lock.held() is False), 'bootstrap-resample-scope')
                self._boundary(held)
                m.require(self._instances() == (host, release)
                          and self._context(host, release) == context, 'bootstrap-instance-drift')
                if self.preparation_check is not None:
                    m.require(self._read(self.preparation_check, scope, host, release) is True,
                              'bootstrap-preparation-unproven')
                x.Exclusion._sources(self)
                pending = {}
                for unit, pid in drift.pending:
                    m.require(pending.setdefault(unit, pid) == pid, 'bootstrap-root-replaced')
                if self.sample:
                    for unit, pid in self.sample.live.items():
                        m.require(pending.setdefault(unit, pid) == pid, 'bootstrap-root-replaced')
                    # Even a queue-only observation needs positive exit evidence
                    # if the job is absent from the replacement frame.
                    for unit in self.sample.jobs:
                        pending.setdefault(unit, None)
                evidence = self._host_frame(host, context, held, tuple(pending.items()))
            self._boundary(held)
            m.require(self._instances() == (host, release)
                      and self._context(host, release) == context, 'bootstrap-instance-drift')
            self._time()
            return evidence if inventory else True
        except BaseException:
            self.failed = True
            raise m.Rejected('bootstrap-read-rejected-manual-reconcile') from None
        finally:
            self.release_units = ()
            self.sample = None
            self.initial_jobs = None
            self.running = False
