"""EXPLICIT OFFLINE SYNTHETIC integration, not Linux/production safety proof.

No SSH, live services, kernel locks, root
files are accessed. Real Scheduling/BootstrapReadCheck,
Classifier, MaintenanceExercise, HostScheduling, Exclusion and TwoPhaseRelease
share the existing SyntheticFixture's in-memory transports and persistence.
Run: python -B -m unittest operational_schedule_test
"""
import copy
from contextlib import ExitStack
from dataclasses import asdict, replace
import os
from pathlib import Path
from types import SimpleNamespace
import time
import unittest
from unittest.mock import Mock, patch

from operational_exercise_test import SyntheticFixture
import maintenance_fence as m
from maintenance_timers import TrustedFile
import operational_exercise as e
import operational_host as h
import operational_exclusion as x
import operational_restore as r
from operational_schedule import Environment, Scheduling
import operational_schedule as schedule


class GuardManifestTests(unittest.TestCase):
    def test_exact_guard_pin_required(self):
        key = '/etc/easypanel/traefik/config/custom.yaml'
        pin = m.sha(b'approved')
        for files in (None, {}, {key: {}}, {key: {'sha256': m.sha(b'previous')}}):
            with self.assertRaisesRegex(m.Rejected, 'environment-access-guard-pin'):
                schedule.reviewed_guard_pin({'files': files}, pin)
        self.assertEqual(schedule.reviewed_guard_pin({'files': {key: {'sha256': pin}}}, pin), pin)


class SyntheticWorld:
    """Mutable observations, never an unconditional authorization gate."""

    def __init__(self, *, deadline=999):
        self.boot = 'explicit-synthetic-boot'
        self.apps = tuple(u[:-6] + '.service' for u in m.TIMERS)
        self.disabled = ('kan135-billing.service', 'kan135-billing.timer',
                         'kan135-whatsapp.service', 'kan135-whatsapp.timer')
        self.images, self.work, self.actor_reads = {}, {}, []
        self.source_reads, self.busy_reads, self.ticks = [], [], []
        self.launch, self.checkpoint_race, self.injected = None, False, False
        self.f = f = SyntheticFixture(manifest_setup=self.manifest_setup, deadline=deadline)
        self.states = {u: dict(Id=u, LoadState='loaded', FragmentPath=self.fragment(u),
            DropInPaths='', NeedDaemonReload='no', ActiveState='inactive', SubState='dead',
            MainPID='0', ControlPID='0', Job='0', Result='success', ExecMainStatus='0')
            for u in self.apps + self.disabled}
        for u in h.HOST_JOBS:
            f.rows[u].update(Id=u, LoadState='loaded', FragmentPath=self.fragment(u),
                             DropInPaths='', ControlPID='0')
        f.rows['cron.service']['MainPID'] = '42'
        self.cron_pids = [42]
        f.original_rows = copy.deepcopy(f.rows)
        scheduling = self.scheduling = Scheduling(f.scope, f.fx.manifest,
            f.scope.pins.policy_sha256, f.lock, self, self.inventory,
            supervision_check=f.supervision_check, clock=f.clock, deadline=deadline)
        f.bootstrap = scheduling.bootstrap
        f.host.check = f.bootstrap.host_policy
        f.hj.check = f.rj.check = f.bootstrap.journal_policy
        f.evo.fence = f.bootstrap.evo_policy
        f.admin_store.bootstrap = f.bootstrap
        f.host.inventory = f.exclusion.inventory = self.inventory
        f.host.process_contract = f.exclusion.process_contract = scheduling.actor_contract
        f.exclusion.source = self.source
        f.exclusion.directories = self.directory
        f.exclusion.binary = self.binary
        f.exclusion.idle_boundary = self.idle
        f.exclusion.flock = self.flock
        original_runner, original_timer = f.host.runner, f.timer_runner
        original_sleep, original_hit = f.sleep, f.hit

        def host_runner(verb, unit):
            if unit == 'cron.service':
                f.rows[unit]['MainPID'] = '0' if verb == 'stop' else '43'
                self.cron_pids.append(int(f.rows[unit]['MainPID']))
            original_runner(verb, unit)

        def timer_runner(verb, unit):
            original_timer(verb, unit)
            if unit == m.TIMERS[0] and self.launch:
                assert not f.lock.held()
                if not self.checkpoint_race:
                    self.dispatch(self.launch)

        def hit(phase):
            original_hit(phase)
            if (phase == 'lock' and self.checkpoint_race and not self.injected
                    and ('start', m.TIMERS[0]) in f.commands):
                self.dispatch(self.launch)

        def sleep(seconds):
            original_sleep(seconds)
            if self.work:
                assert not f.lock.held(), 'jobs must drain outside backup.lock'
                self.ticks.append((f.now, f.lock.held()))
                for unit in tuple(self.work):
                    self.work[unit] -= 1
                    if self.work[unit] == 0:
                        self.state(unit).update(ActiveState='inactive', SubState='dead',
                                                MainPID='0', Job='0')
                        del self.work[unit]
                        self.images.pop(900, None)

        f.host.runner, f.timer_runner, f.hit, f.sleep = host_runner, timer_runner, hit, sleep
        f.host.sleep = f.admin_store.sleep = sleep
        scheduling.bind_host(f.host)
        f.exercise = f.make()
        scheduling.bind_exercise(f.exercise)

    @staticmethod
    def fragment(unit):
        return ('/etc/systemd/system/' if unit.startswith('kan')
                else '/usr/lib/systemd/system/') + unit

    def manifest_setup(self, fx):
        fx.manifest.update(no_signal_human_window=True, no_shutdown_human_window=True,
            shutdown_helper=dict(mode='LOADED_IDENTITY', identity=dict(boot_id=self.boot)),
            idle_boundary=dict(apt_lock_paths=['/var/lib/dpkg/lock'],
                job_units=list(h.HOST_UNITS + h.HOST_JOBS + self.apps + self.disabled)))
        self.binaries = {'/usr/bin/python3': fx.binary,
            '/usr/bin/dash': x.BinaryIdentity('/usr/bin/dash', '8'*64, 0, 0, 0o755),
            r.APT_HELPER: x.BinaryIdentity(r.APT_HELPER, '9'*64, 0, 0, 0o755)}
        fx.files[r.APP+'restore-recover.py'] = TrustedFile(b'synthetic recovery post', 0, 0, 0o600)
        for unit, profiles in r.PROFILES.items():
            paths = [self.fragment(unit)] + [script for _, _, script in profiles if script]
            for path in paths:
                fx.files[path] = TrustedFile(('EXPLICIT synthetic source: '+path).encode(), 0, 0, 0o644)
        fx.manifest['files'] = {p: dict(sha256=m.sha(v.data), modes=[v.mode])
                                for p, v in fx.files.items()}
        fx.manifest['binaries'] = {p: asdict(v) for p, v in self.binaries.items()}

    def source(self, path, limit):
        assert limit == 65536
        self.source_reads.append(path)
        return self.f.fx.files[path]

    def directory(self, path):
        assert path in self.f.fx.manifest['directory_entries']
        return tuple(self.f.fx.manifest['directory_entries'][path])

    def binary(self, path):
        return self.binaries[path]

    def flock(self):
        return x.FlockIdentity(self.f.scope.pins.lock_id, os.getpid(), self.f.lock.held())

    def helper(self, proc):
        raise AssertionError('no shutdown listener in this explicit synthetic world')

    def state(self, unit):
        return self.states[unit] if unit in self.states else self.f.rows[unit]

    def image(self, proc):
        value = self.images[proc.pid]
        assert (value.start, value.argv, value.exe, value.cgroup) == (
            proc.start, proc.argv, proc.exe, proc.cgroup)
        return value

    def processes(self):
        result = []
        pid = int(self.f.rows['cron.service']['MainPID'])
        if pid:
            result.append(h.Process(pid, str(1000+pid), ('/usr/sbin/cron', '-f'),
                                    '/usr/sbin/cron', '0::/system.slice/cron.service'))
        result.extend(h.Process(v.pid, v.start, v.argv, v.exe, v.cgroup)
                      for v in self.images.values())
        return tuple(result)

    def inventory(self):
        self.snapshot = self.processes()
        return dict(units=self.f.scope.host_pins.units, sources=self.f.scope.host_pins.sources,
                    states=copy.deepcopy(self.f.rows), processes=self.snapshot)

    def actors(self, processes, rows, pins, *, admitted):
        assert pins == self.f.scope.host_pins
        assert processes == self.snapshot
        assert rows == self.f.rows
        cron = tuple(p for p in processes if p.cgroup == '0::/system.slice/cron.service')
        valid_cron = all(p.pid == int(rows['cron.service']['MainPID'])
            and p.start == str(1000+p.pid) and p.argv == ('/usr/sbin/cron', '-f')
            and p.exe == '/usr/sbin/cron' for p in cron)
        self.actor_reads.append((self.f.lock.held(), processes, admitted))
        # App root trust comes ONLY from the real Classifier's admitted set.
        return valid_cron and set(processes) == set(cron + admitted)

    def idle(self):
        scope = self.f.fx.manifest['idle_boundary']
        jobs = tuple((u, self.state(u)['Job']) for u in scope['job_units'])
        updates = tuple((p.pid, p.start) for p in self.processes()
                        if '/apt-get' in p.exe)
        return x.IdleBoundary(self.boot, time.time_ns(),
            tuple((p, ()) for p in scope['apt_lock_paths']), jobs,
            tuple((job, u) for u, job in jobs if job not in ('', '0')),
            (), None, updates)

    def dispatch(self, mode):
        assert not self.injected
        self.injected = True
        unit = self.apps[0]
        self.work[unit] = 2
        if mode == 'queued':
            self.state(unit)['Job'] = '23'
            self.scheduling.bootstrap.host_policy(self.f.scope.host_pins)
            return
        argv, binary, _ = r.PROFILES[unit][0]
        pin = self.binaries[binary]
        exe, sha = pin.target, pin.sha256
        if mode == 'foreign':
            sha = '0'*64
        elif mode == 'updater':
            argv, exe = ('/usr/bin/apt-get', 'upgrade'), '/usr/bin/apt-get'
        elif mode == 'prune':
            argv, exe = ('/usr/bin/docker', 'system', 'prune'), '/usr/bin/docker'
        self.images[900] = r.ProcessImage(900, '1900', 1, argv, exe, sha, 0,
                                         '0::/system.slice/'+unit)
        self.state(unit).update(ActiveState='active', SubState='running', MainPID='900')
        self.scheduling.bootstrap.host_policy(self.f.scope.host_pins)

    def release_read(self):
        if self.work:
            self.busy_reads.append(self.f.lock.held())
            raise m.Rejected('service-not-idle')
        return self.f.harness.timers.snapshot()

    def run(self):
        self.f.exercise.release_bindings = replace(self.f.exercise.release_bindings,
                                                  timers_read=self.release_read)
        return self.f.exercise.run()


class CronOverlap(SyntheticWorld):
    """#204: both oneshots span cron start; stat disappears during classification."""
    monitors = {900: ('kan133-monitor.service', '41'), 901: ('kan135-monitor.service', '42')}

    def manifest_setup(self, fx):
        super().manifest_setup(fx)
        path = '/usr/bin/docker'
        self.binaries[path] = x.BinaryIdentity(path, 'd'*64, 0, 0, 0o755)
        fx.manifest['binaries'][path] = asdict(self.binaries[path])

    def __init__(self, operation, *, both=False, fault=None, release=False):
        self.operation, self.fault = operation, fault
        self.exits = (901, 900) if both else (901,)
        if fault == 'child':
            self.exits = (902,)
        self.missing, self.proofs, self.frames = [], [], []
        self.waits = []
        self.target = False
        super().__init__()
        f = self.f
        f.original_timers = tuple(replace(s, active=True) for s in f.original_timers)
        f.harness.timers.states = f.original_timers
        run, check = f.host.runner, f.bootstrap.check

        trigger = ('start', 'kan135-monitor.timer' if release else 'cron.service')

        def policy(scope, name):
            self.target = (name == operation and f.lock.held() == (name == 'host-journal')
                           and trigger in f.commands and not self.missing)
            if self.target and release:
                inject()
            try:
                return check(scope, name)
            finally:
                self.target = False

        def start(verb, unit):
            if (verb, unit) == trigger:
                inject()
            run(verb, unit)

        def inject():
            if not self.missing:
                for pid, (service, job) in self.monitors.items():
                    if release and pid not in self.exits:
                        continue
                    argv, binary, _ = r.PROFILES[service][0]
                    pin = self.binaries[binary]
                    self.images[pid] = r.ProcessImage(pid, str(1000+pid), 1, argv,
                        pin.target, pin.sha256, 0, '0::/system.slice/'+service)
                    self.state(service).update(ActiveState='activating', SubState='start',
                                               MainPID=str(pid), Job=job)
                if fault in ('child', 'settle'):
                    self.images[902] = r.ProcessImage(902, '1902', 900,
                        ('docker', 'service', 'ls', '--format', '{{json .}}'),
                        '/usr/bin/docker', 'd'*64, 0, self.images[900].cgroup)

        f.host.runner, f.bootstrap.check = start, policy
        sleep = f.host.sleep

        def settle(seconds):
            sleep(seconds)
            if self.target:
                self.waits.append((seconds, f.lock.held()))
                if fault == 'settle':
                    # #204 relative to cron: kan135 ended ~490ms later, kan133 ~2504ms.
                    elapsed = sum(duration for duration, _ in self.waits)
                    for pid, delay in ((902, 0.2), (901, 0.49), (900, 2.504)):
                        if elapsed >= delay and pid in self.images:
                            self.finish(pid)

        f.host.sleep = settle

    def finish(self, pid):
        del self.images[pid]
        if pid in self.monitors:
            unit, _ = self.monitors[pid]
            self.states[unit] = dict(self.states[unit], ActiveState='inactive', SubState='dead',
                                     MainPID='0', Job='0')

    def inventory(self):
        if self.target and self.fault == 'argv':
            image = self.images[901]
            self.images[901] = replace(image, argv=(*image.argv, '--foreign'))
        evidence = super().inventory()
        if self.target:
            self.frames.append((tuple(self.images), self.f.lock.held(), self.scheduling.check.until,
                                tuple(self.f.commands), self.f.host_journal.value['start_intent']))
        return evidence

    def image(self, proc):
        if not self.target or proc.pid not in self.exits:
            return super().image(proc)
        self.missing.append(proc.pid)
        self.finish(proc.pid)
        path = Path('/proc') / str(proc.pid) / 'stat'
        error = PermissionError if self.fault == 'permission' else FileNotFoundError
        reader = object.__new__(schedule.Readers)
        reader.boundary = Mock(return_value=True)
        with patch('builtins.open', side_effect=error(13 if error is PermissionError else 2,
                                                     'synthetic', '/other' if self.fault == 'path' else str(path))) as opened:
            try:
                return reader.image(proc)
            finally:
                opened.assert_called_once_with(path, 'rb', buffering=0)

    def completed_app(self, unit, job, pid, boot, started_us):
        self.proofs.append((unit, job, pid, boot))
        return (self.monitors.get(pid) == (unit, job) and boot == self.boot
                and pid not in self.images and pid != self.fault)


class SchedulingIntegrationTests(unittest.TestCase):
    def setUp(self):
        guards = ExitStack()
        self.addCleanup(guards.close)
        for target in ('builtins.open', 'os.open', 'subprocess.Popen', 'socket.socket'):
            guards.enter_context(patch(target, side_effect=AssertionError('offline only: '+target)))

    def assert_rejection_reason(self, error, reason):
        reasons = []
        while error is not None:
            if isinstance(error, m.Rejected):
                reasons.append(str(error))
            error = error.__context__
        self.assertIn(reason, reasons)

    def completed(self, world):
        f = world.f
        self.assertIs(type(world.run()), m.SuccessProof)
        self.assertEqual(f.exercise.phase, 'completed')
        self.assertIs(world.scheduling.host, f.host)
        self.assertIs(world.scheduling.release(), f.exercise.release)
        self.assertFalse(world.scheduling.check.failed)
        self.assertEqual(world.cron_pids, [42, 0, 43])
        self.assertEqual(f.rows['cron.service']['MainPID'], '43')
        self.assertEqual(f.harness.timers.states, f.original_timers)
        self.assertEqual(f.host_journal.value['stage'], 'restored')
        self.assertEqual(f.release_journal.value['stage'], 'released')
        self.assertIsNone(f.evo_state.entry)
        self.assertNotIn(m.GUARD, f.harness.store.files)
        self.assertFalse(f.lock.held())
        self.assertEqual(len(f.commands), len(set(f.commands)))
        self.assertEqual(len(world.idle().unit_jobs), 16)

    def test_concrete_environment_build_preserves_reader_object_and_callable_contracts(self):
        # Real build and constructors; only host I/O, persistence setup and
        # approval callbacks are synthetic. This does not authorize live gates.
        world = SyntheticWorld()
        f = world.f
        world.scheduling.host = world.scheduling.exercise = None
        world.workers = Mock(return_value=())
        env = object.__new__(Environment)
        env.backup = Mock()
        env.runtime = SimpleNamespace(ROOT=Path('/etc/clicaepede/kan140'))
        env.api, env.proxy = f.fx.api, f.fx.proxy
        env.proxy.loaded_config = schedule.proxy.DockerLoadedConfig(None)
        env.manifest, env.scope, env.lock = f.fx.manifest, f.scope, f.lock
        env.scheduling, env.readers = world.scheduling, world
        env.clock, env.end = f.clock, 999
        env.exercise = env.exclusion = None
        env.maintenance_attempted = False
        env.complete = Mock()
        env.boundary = Mock(return_value=True)
        env.static_panel = Mock(return_value=True)
        env._journal_directory = Mock()
        env.full_gate = Mock(return_value=True)
        env.evidence_bytes = Mock(side_effect=AssertionError('No real filesystem reads'))
        snapshot = f.harness.timers.snapshot()
        production_read = SimpleNamespace(read=Mock(return_value=snapshot))
        with patch.object(schedule.timers, 'ProductionRead', return_value=production_read), \
                patch.object(schedule.maintenance_store.Files, '__init__',
                             lambda store, check: setattr(store, 'fence', check)):
            exercise = env.build()
        self.assertIs(type(exercise), e.MaintenanceExercise)
        self.assertIsInstance(exercise.host.runner, schedule.FirstStop)
        self.assertEqual(exercise.host.rehearsal_deadline, env.end)
        self.assertIs(type(exercise.fence.timers), schedule.timers.SystemdTimers)
        self.assertIs(exercise.fence.timers.reader, production_read)
        self.assertIs(env.exclusion.timers, production_read.read)
        self.assertIs(exercise.release_bindings.timers_read, production_read.read)
        self.assertEqual(exercise.fence.timers.snapshot(), snapshot)
        production_read.read.assert_called_once_with()
        self.assertIs(world.scheduling.exercise, exercise)
        self.assertFalse(f.lock.held())

    def test_combined_real_binding_completes_and_cannot_replay(self):
        world = SyntheticWorld()
        self.completed(world)
        self.assertTrue(world.actor_reads)
        before = copy.deepcopy((world.f.commands, world.f.events))
        with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
            world.f.exercise.run()
        self.assertEqual(before, (world.f.commands, world.f.events))

    def test_recovery_post_requires_exact_control_pid_after_sixth_start(self):
        unit = 'kan133-recover.service'
        for fault in ('late', 'visible', 'main', 'foreign', 'replaced', 'unproven', 'wrong-unit',
                      'uid', 'sha', 'parent', 'pinned', 'pin-drift', 'transition', 'new-job'):
            with self.subTest(fault=fault):
                world = SyntheticWorld()
                f, check = world.f, world.scheduling.check
                f.original_timers = tuple(replace(s, active=True) for s in f.original_timers)
                f.harness.timers.states = f.original_timers
                target = 'kan135-retry.service' if fault == 'wrong-unit' else unit
                state = world.state(target)
                original = check.bindings.host_inventory
                proof = check.completed_app = Mock(return_value=fault != 'unproven')
                frames = []

                def inventory():
                    if f.lock.held() and ('start', 'kan135-retry.timer') in f.commands:
                        frames.append(tuple(f.commands))
                        if len(frames) == 1:
                            state.update(ActiveState='activating', SubState='start-post',
                                         MainPID='0', ControlPID='903', Job='57')
                            if fault in ('main', 'transition', 'new-job'):
                                argv, binary, _ = r.PROFILES[unit][0]
                                pin = world.binaries[binary]
                                world.images[902] = r.ProcessImage(902, '1902', 1, argv, pin.target,
                                    pin.sha256, 0, '0::/system.slice/'+unit)
                                if fault != 'main':
                                    state.update(SubState='start', MainPID='902', ControlPID='0')
                                    def transition(proc):
                                        state.update(SubState='start-post', MainPID='0', ControlPID='903',
                                                     Job='58' if fault == 'new-job' else '57')
                                        return world.image(proc)
                                    world.scheduling.classifier.image = transition
                            if fault in ('visible', 'foreign', 'uid', 'sha', 'parent', 'pinned', 'pin-drift'):
                                pin = world.binaries['/usr/bin/python3']
                                script = 'other.py' if fault == 'foreign' else 'restore-recover.py'
                                world.images[903] = r.ProcessImage(903, '1903', 2 if fault == 'parent' else 1,
                                    ('/usr/bin/python3', r.APP+script), pin.target,
                                    'f'*64 if fault == 'sha' else pin.sha256,
                                    1 if fault == 'uid' else 0, '0::/system.slice/'+unit)
                                if fault in ('pinned', 'pin-drift'):
                                    frame = original()
                                    digest = pin.sha256 if fault == 'pinned' else 'f'*64
                                    frame['processes'] = tuple(replace(p, recovery_sha256=digest)
                                        if p.pid == 903 else p for p in frame['processes'])
                                    world.snapshot = frame['processes']
                                    return frame
                        elif len(frames) == 2:
                            world.images.pop(902, None)
                            world.images.pop(903, None)
                            if fault == 'replaced':
                                state['ControlPID'] = '904'
                            else:
                                state.update(ActiveState='inactive', SubState='dead', ControlPID='0', Job='0')
                    return original()

                check.bindings = replace(check.bindings, host_inventory=inventory)
                if fault in ('late', 'visible', 'main', 'pinned', 'transition'):
                    self.completed(world)
                    self.assertEqual(frames[0], frames[1])
                    main = 902 if fault in ('main', 'transition') else None
                    self.assertEqual(proof.call_args.args[:4], (unit, '57', main, world.boot))
                    self.assertEqual(proof.call_args.args[5], 903)
                    proof.assert_called_once()
                else:
                    with self.assertRaises(m.Rejected):
                        world.run()
                    self.assertEqual(f.release_journal.value['start_intent'], 'kan135-retry.timer')
                self.assertEqual(f.commands.count(('start', 'kan135-retry.timer')), 1)

    def test_release_checkpoint_requires_proven_monitor_exit_before_confirmation(self):
        for fault in (None, 901, 'permission', 'argv', 'path', 'both'):
            with self.subTest(fault=fault):
                world = CronOverlap('host-journal', release=True, fault=fault, both=fault == 'both')
                if fault in (None, 'both'):
                    self.completed(world)
                    self.assertCountEqual(world.proofs, [
                        (*world.monitors[pid], pid, world.boot) for pid in world.exits])
                    self.assertEqual(len(world.frames), 2)
                    self.assertEqual(world.frames[0][1:], world.frames[1][1:])
                else:
                    with self.assertRaises(m.Rejected):
                        world.run()
                    self.assertEqual(world.f.release_journal.value['start_intent'], 'kan135-monitor.timer')
                self.assertEqual(world.f.commands.count(('start', 'kan135-monitor.timer')), 1)
                self.assertFalse(world.waits)

    def test_cron_checkpoint_overlapping_monitor_exits(self):
        for operation in ('host-policy', 'host-journal'):
            for both in (False, True):
                with self.subTest(operation=operation, both=both):
                    world = CronOverlap(operation, both=both)
                    self.completed(world)
                    self.assertCountEqual(world.missing, world.exits)
                    self.assertCountEqual(world.proofs, [
                        (*world.monitors[pid], pid, world.boot) for pid in world.exits])
                    first, fresh = world.frames
                    self.assertEqual(first[0], (900, 901))
                    self.assertEqual(first[1], operation == 'host-journal')
                    self.assertEqual(first[-1], 'cron.service')
                    self.assertEqual(fresh[0], () if both else (900,))
                    self.assertEqual(fresh[1:], first[1:])
                    self.assertFalse(any(held for _, held in world.waits))

    def test_cron_checkpoint_short_docker_child_settles_outside_lock(self):
        world = CronOverlap('host-policy', fault='settle')
        self.completed(world)
        self.assertFalse(world.missing)
        self.assertFalse(any(held for _, held in world.waits))
        self.assertLessEqual(sum(duration for duration, _ in world.waits), 4.01)
        self.assertCountEqual(world.proofs, [
            (*pair, pid, world.boot) for pid, pair in world.monitors.items()])

    def test_cron_docker_child_captured_before_exit(self):
        for fault in (None, 'binary', 'parent', 'command'):
            with self.subTest(fault=fault):
                world = CronOverlap('host-journal', fault='child')
                capture = world.processes

                def processes():
                    rows = capture()
                    if not world.target or 902 not in world.images:
                        return rows
                    child = next(p for p in rows if p.pid == 902)
                    parent = 901 if fault == 'parent' else 900
                    digest = ('e' if fault == 'binary' else 'd') * 64
                    argv = ('docker', 'stop', 'foreign') if fault == 'command' else child.argv
                    proof = replace(child, monitor_child=(parent, digest), argv=argv)
                    world.finish(902)
                    return tuple(proof if p.pid == 902 else p for p in rows)

                world.processes = processes
                if fault is None:
                    self.completed(world)
                    self.assertTrue(any(held and any(p.pid == 902 for p in admitted)
                                        for held, _, admitted in world.actor_reads))
                else:
                    with self.assertRaises(m.Rejected):
                        world.run()
                self.assertEqual(world.f.commands.count(('start', 'cron.service')), 1)

    def test_cron_checkpoint_requires_each_exit_proof_and_real_enoent(self):
        for operation in ('host-policy', 'host-journal'):
            for fault in (900, 901, 'permission', 'child', 'argv'):
                with self.subTest(operation=operation, fault=fault):
                    world = CronOverlap(operation, both=isinstance(fault, int), fault=fault)
                    with self.assertRaises(m.Rejected) as rejected:
                        world.run()
                    if fault == 'argv':
                        self.assert_rejection_reason(rejected.exception, 'restore-root-command')
                    self.assertTrue(world.missing)
                    if isinstance(fault, str):
                        self.assertEqual(world.missing, [902 if fault == 'child' else 901])
                        self.assertFalse(world.proofs)
                    else:
                        self.assertIn((*world.monitors[fault], fault, world.boot), world.proofs)
                    self.assertTrue(world.scheduling.check.failed)
                    self.assertEqual(world.f.release_journal.value['stage'], 'released')
                    self.assertEqual(world.f.host_journal.value['start_intent'], 'cron.service')
                    self.assertEqual(world.f.commands, list(world.frames[0][3]))
                    self.assertEqual(world.f.commands.count(('start', 'cron.service')), 1)
                    self.assertFalse(world.f.lock.held())

    def monitor_checkpoint(self, *, overlap=False, fault=None):
        world = SyntheticWorld()
        f, check = world.f, world.scheduling.check
        f.original_timers = tuple(replace(s, active=True) for s in f.original_timers)
        f.harness.timers.states = f.original_timers
        samples = []
        read = check.bindings.idle_boundary_reader
        read_inventory = check.bindings.host_inventory
        unit = 'kan135-retry.service' if fault == 'future' else 'kan133-monitor.service'

        def refresh():
            if len(samples) == 2:
                if fault == 'replacement':
                    world.state(unit)['Job'] = '43'
                elif fault in ('vanished-root', 'vanished-job'):
                    world.state(unit).update(ActiveState='inactive', SubState='dead',
                                             MainPID='0', Job='0')
                    world.work.pop(unit)
                elif fault == 'running':
                    argv, binary, _ = r.PROFILES[unit][0]
                    pin = world.binaries[binary]
                    world.images[900] = r.ProcessImage(
                        900, '1900', 1, argv, pin.target, pin.sha256, 0, '0::/system.slice/' + unit)
            return read_inventory()

        inventory = Mock(side_effect=refresh)

        def idle():
            if not f.lock.held() or ('start', 'kan135-monitor.timer') not in f.commands:
                return read()
            if not samples and overlap:
                world.state('kan135-monitor.service')['Job'] = '41'
                world.work['kan135-monitor.service'] = 1
            if not samples and fault in ('changed', 'running'):
                world.state(unit)['Job'] = '42'
                world.work[unit] = 1
            # The previously confirmed timer dispatches between bootstrap reads.
            if len(samples) == 1:
                world.state(unit)['Job'] = '43' if fault == 'changed' else '42'
                world.work[unit] = 1
                if fault == 'vanished-root':
                    world.state(unit).update(ActiveState='active', SubState='running', MainPID='900')
                if fault == 'two-torn':
                    world.state('kan135-monitor.service')['Job'] = '41'
                    world.work['kan135-monitor.service'] = 1
            if len(samples) == 3 and fault == 'repeat':
                world.state('kan135-monitor.service')['Job'] = '44'
            frame = read()
            journal = f.release_journal.value
            samples.append((tuple(journal['started']), journal['start_intent'],
                            inventory.call_count, check.until))
            if len(samples) == 2 and fault == 'running':
                # Queue still shows 42, but the unit read now reports a new root.
                world.state(unit).update(ActiveState='active', SubState='running',
                                         MainPID='900', Job='0')
            if len(samples) == 2 and fault == 'two-torn':
                # Confirmed monitor is show-only; the intent monitor is list-only.
                return replace(frame, systemd_jobs=(('41', 'kan135-monitor.service'),),
                               unit_jobs=tuple((name, '0' if name == 'kan135-monitor.service' else job)
                                               for name, job in frame.unit_jobs))
            if len(samples) == 2 and fault == 'mismatch':
                return replace(frame, systemd_jobs=(('43', unit),))
            if (len(samples) == 2 and fault == 'show-only'
                    or len(samples) in (2, 3) and fault == 'still-torn'):
                return replace(frame, systemd_jobs=())
            if len(samples) == 2 and fault == 'list-only':
                return replace(frame, unit_jobs=tuple(
                    (name, '0' if name == unit else job) for name, job in frame.unit_jobs))
            return frame

        check.bindings = replace(check.bindings, idle_boundary_reader=idle, host_inventory=inventory)
        return world, samples

    def assert_fresh_monitor_read(self, samples):
        self.assertGreaterEqual(len(samples), 3)
        self.assertEqual(samples[1][:2], (m.TIMERS[:4], 'kan135-monitor.timer'))
        self.assertEqual(samples[2][:2], samples[1][:2])
        self.assertGreater(samples[2][2], samples[1][2])
        self.assertEqual(samples[2][3], samples[1][3])

    def test_confirmed_monitor_enters_during_fifth_start_checkpoint(self):
        for overlap in (False, True):
            with self.subTest(overlap=overlap):
                world, samples = self.monitor_checkpoint(overlap=overlap)
                self.completed(world)
                self.assert_fresh_monitor_read(samples)
                self.assertTrue(world.ticks)

    def test_one_sided_monitor_job_requires_fresh_inventory_before_confirmation(self):
        for fault in ('show-only', 'list-only', 'two-torn'):
            with self.subTest(fault=fault):
                world, samples = self.monitor_checkpoint(fault=fault)
                self.completed(world)
                self.assert_fresh_monitor_read(samples)

    def test_queued_monitor_running_by_unit_read_requires_fresh_root_attribution(self):
        world, samples = self.monitor_checkpoint(fault='running')
        check = world.scheduling.check
        check.completed_app = Mock(return_value=False)
        self.completed(world)
        self.assert_fresh_monitor_read(samples)
        check.completed_app.assert_not_called()
        self.assertTrue(any(held and proc.pid == 900 and proc.start == '1900'
                            for held, _, admitted in world.actor_reads for proc in admitted))

    def test_vanished_monitor_job_requires_completion_without_observed_pid(self):
        self.assert_monitor_completion('vanished-job', None)

    def test_vanished_monitor_root_requires_exact_completion_evidence(self):
        self.assert_monitor_completion('vanished-root', 900)

    def assert_monitor_completion(self, fault, pid):
        for verified in (True, False):
            with self.subTest(verified=verified):
                world, samples = self.monitor_checkpoint(fault=fault)
                check = world.scheduling.check
                check.completed_app = Mock(return_value=verified)
                with patch.object(schedule.b, 'time', wraps=time) as clock:
                    clock.monotonic_ns.return_value = 874000123456
                    if verified:
                        self.completed(world)
                    else:
                        with self.assertRaises(m.Rejected):
                            world.run()
                        self.assertTrue(check.failed)
                        journal = world.f.release_journal.value
                        self.assertEqual(journal['started'], list(m.TIMERS[:4]))
                        self.assertEqual(journal['start_intent'], 'kan135-monitor.timer')
                self.assert_fresh_monitor_read(samples)
                check.completed_app.assert_called_once_with(
                    'kan133-monitor.service', '42', pid, world.boot, 874000123)

    def test_late_monitor_queue_requires_authority_and_matching_job(self):
        for fault in ('future', 'mismatch', 'repeat', 'changed', 'replacement',
                      'vanished-root', 'vanished-job', 'still-torn'):
            with self.subTest(fault=fault):
                world, samples = self.monitor_checkpoint(fault=fault)
                with self.assertRaises(m.Rejected):
                    world.run()
                if fault in ('replacement', 'vanished-root', 'vanished-job', 'still-torn'):
                    self.assert_fresh_monitor_read(samples)
                    self.assertEqual(samples[-1][2], samples[2][2])
                else:
                    self.assertEqual(len(samples), 4 if fault == 'repeat' else 2)
                self.assertTrue(world.scheduling.check.failed)
                self.assertEqual(world.f.release_journal.value['started'], list(m.TIMERS[:4]))
                self.assertEqual(world.f.release_journal.value['start_intent'], 'kan135-monitor.timer')
                self.assertEqual(world.f.commands.count(('start', 'kan135-monitor.timer')), 1)

    def inject_job(self, world, *, repeat=False, foreign=False, first=False, overrides=None,
                   unit=None):
        scheduling = world.scheduling
        classifier = scheduling.classifier
        contract = classifier.classify if first else classifier.process_contract
        hits = []
        if foreign:
            from dataclasses import replace
            idle = scheduling.check._idle
            samples = []

            def foreign_idle():
                frame = idle()
                if world.f.host.restoring and scheduling.check.running and not world.f.lock.held():
                    samples.append(frame)
                    if len(samples) == 2:
                        return replace(frame, systemd_jobs=(('42','foreign.service'),))
                return frame
            scheduling.check._idle = foreign_idle

        def race(*args, **kwargs):
            if (world.f.host.restoring and scheduling.check.running and not world.f.lock.held()
                    and (repeat or not hits)):
                hits.append(scheduling.check.until)
                state = world.states[unit or world.apps[0]]
                original = state.copy()
                state.update(Job='23', **(overrides or {}))
                try:
                    return contract(*args, **kwargs)
                finally:
                    state.update(original)
            return contract(*args, **kwargs)
        if first:
            classifier.classify = race
        else:
            classifier.process_contract = race
        return hits

    def test_job_entry_rechecks_without_command_replay(self):
        from dataclasses import replace
        for first in (True, False):
            world = SyntheticWorld()
            hits = self.inject_job(world, first=first)
            check = world.scheduling.check
            reads = []
            idle = check._idle

            def observe(read, name):
                if hits and not reads:
                    reads.append(name)
                return read()

            check.bindings = replace(check.bindings, host_inventory=lambda: observe(world.inventory, 'inventory'))
            check._idle = lambda: observe(idle, 'idle')
            self.completed(world)
            self.assertEqual(len(hits), 1)
            self.assertEqual(reads, ['inventory'])

    def test_host_monitor_queue_disappears_only_with_completion(self):
        unit = 'kan135-monitor.service'
        for first in (True, False):
            for verified in (True, False):
                with self.subTest(first=first, verified=verified):
                    world = SyntheticWorld()
                    hits = self.inject_job(world, first=first, unit=unit)
                    check = world.scheduling.check
                    check.completed_app = Mock(return_value=verified)
                    with patch.object(schedule.b, 'time', wraps=time) as clock:
                        clock.monotonic_ns.return_value = 874000123456
                        if verified:
                            self.completed(world)
                        else:
                            with self.assertRaises(m.Rejected):
                                world.run()
                            self.assertTrue(check.failed)
                            self.assertEqual(world.cron_pids, [42, 0])
                    self.assertEqual(len(hits), 1)
                    check.completed_app.assert_called_once_with(
                        unit, '23', None, world.boot, 874000123)

    def test_job_with_failed_state_or_unseen_pid_cannot_resample(self):
        for first in (True, False):
            for overrides in (dict(MainPID='41'), dict(ControlPID='41'), dict(ActiveState='failed')):
                with self.subTest(first=first, overrides=overrides):
                    world = SyntheticWorld()
                    hits = self.inject_job(world, first=first, overrides=overrides)
                    with self.assertRaises(m.Rejected):
                        world.run()
                    self.assertEqual(len(hits), 1)
                    self.assertEqual(world.cron_pids, [42, 0])

    def test_first_read_job_cannot_hide_transient_host_failure(self):
        from dataclasses import replace
        for drift in (dict(Result='failed'), dict(MainPID='41'), dict(ActiveState='failed')):
            world = SyntheticWorld()
            hits = self.inject_job(world, first=True)
            check = world.scheduling.check

            def inventory():
                sample = world.inventory()
                if world.f.host.restoring and not world.f.lock.held() and not hits:
                    sample['states']['apt-daily.service'].update(drift)
                return sample

            check.bindings = replace(check.bindings, host_inventory=inventory)
            # Actor attribution does not validate systemd result fields.
            world.actors = Mock(return_value=True)
            with self.subTest(drift=drift):
                with self.assertRaises(m.Rejected):
                    world.run()
                self.assertTrue(check.failed)
                self.assertEqual(len(hits), 1)
                self.assertEqual(world.cron_pids, [42, 0])

    def test_unstable_or_foreign_queue_fails_before_host_start(self):
        for foreign in (False, True):
            with self.subTest(foreign=foreign):
                world = SyntheticWorld()
                hits = self.inject_job(world, repeat=True, foreign=foreign)
                with self.assertRaises(m.Rejected) as rejected:
                    world.run()
                if foreign:
                    self.assert_rejection_reason(rejected.exception, 'bootstrap-systemd-queue')
                self.assertEqual(len(hits), 1 if foreign else 2)
                self.assertEqual(len(set(hits)), 1)
                self.assertTrue(world.scheduling.check.failed)
                self.assertEqual(world.cron_pids, [42, 0])

    def test_pinned_application_root_drains_outside_lock(self):
        world = SyntheticWorld()
        world.launch = 'app'
        self.completed(world)
        self.assertEqual(world.busy_reads, [False, False])
        self.assertEqual(len(world.ticks), 2)
        self.assertTrue(any(admitted for _, _, admitted in world.actor_reads))
        script = r.PROFILES[world.apps[0]][0][2]
        self.assertIn(script, world.source_reads)
        self.assertIn(world.fragment(world.apps[0]), world.source_reads)

    def test_legitimate_queued_application_is_attributed_and_drained(self):
        world = SyntheticWorld()
        world.launch = 'queued'
        self.completed(world)
        self.assertEqual(world.busy_reads, [False, False])
        self.assertEqual(len(world.ticks), 2)
        self.assertFalse(any(admitted for _, _, admitted in world.actor_reads))
        self.assertIn(world.fragment(world.apps[0]), world.source_reads)

    def test_postcommit_checkpoint_race_waits_after_releasing_lock(self):
        world = SyntheticWorld()
        world.launch, world.checkpoint_race = 'app', True
        self.completed(world)
        self.assertTrue(world.injected)
        self.assertEqual(world.busy_reads, [True, False])
        self.assertTrue(any(held and admitted for held, _, admitted in world.actor_reads))
        self.assertTrue(all(not held for _, held in world.ticks))

    def test_foreign_image_updater_and_prune_poison_without_effect_replay(self):
        for mode in ('foreign', 'updater', 'prune'):
            with self.subTest(mode=mode):
                world = SyntheticWorld()
                world.launch = mode
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    world.run()
                f = world.f
                self.assertTrue(world.injected)
                self.assertTrue(f.exercise.failed and f.bootstrap.poisoned)
                self.assertFalse(f.lock.held())
                self.assertNotIn(('start', 'cron.service'), f.commands)
                self.assertEqual(f.commands.count(('start', m.TIMERS[0])), 1)
                before = copy.deepcopy((f.commands, f.events, f.delete_attempts))
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertEqual(before, (f.commands, f.events, f.delete_attempts))


if __name__ == '__main__':
    unittest.main()
