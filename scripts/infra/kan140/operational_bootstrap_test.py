"""EXPLICIT SYNTHETIC fixtures: no SSH, commands, journals or live readers.

Run python -B this file from the repository library.
Imports put merged189 FIRST, then the private directory. These tests establish
neither production binding, restore-classifier completeness nor readiness.
"""
import copy
from contextlib import ExitStack
from dataclasses import asdict, replace
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parent
PRIVATE = Path(__file__).resolve().parent
sys.path[:0] = [str(SOURCE), str(PRIVATE)]

import maintenance_fence as m
from maintenance_timers import TrustedFile
import operational_bootstrap as b
import operational_host as h
import operational_exclusion as x
from operational_exercise import ExerciseScope
from operational_release import TwoPhaseRelease


class Fixture:
    """Trusted observations are in-memory doubles, not OS evidence."""

    def __init__(self):
        self.now, self.held = 100.0, True
        self.host = self.release = None
        self.boot = 'synthetic-boot'
        self.owner = 'a' * 32
        self.files = {'/etc/clicaepede/kan135/config.json': TrustedFile(
            b'{"billing_enabled":false,"whatsapp_enabled":false}', 0, 0, 0o600)}
        self.binary = x.BinaryIdentity('/usr/bin/python3.12', 'e' * 64, 0, 0, 0o755)
        self.rows = {u: dict(ActiveState='inactive', SubState='dead', MainPID='0',
                            Job='0', Result='success', ExecMainStatus='0', NeedDaemonReload='no')
                     for u in h.HOST_UNITS + h.HOST_JOBS}
        for u in h.HOST_UNITS:
            self.rows[u].update(ActiveState='active',
                                SubState='waiting' if u.endswith('.timer') else 'running')
        self.original_rows = copy.deepcopy(self.rows)
        self.original = tuple((u, self.rows[u]['ActiveState'], self.rows[u]['SubState'])
                              for u in h.HOST_UNITS)
        self.processes = ()
        self.extra_jobs = {}
        self.manifest = dict(owner=self.owner, exercise_scope=x.EXERCISE_SCOPE,
            panel_source_kind='fixture', exclusive_window=True, complete_known_sources=True,
            no_signal_human_window=True, no_shutdown_human_window=True,
            lock_id='synthetic-device-inode', writer_scope_sha256='b' * 64,
            files={p: dict(sha256=m.sha(f.data), modes=[f.mode]) for p, f in self.files.items()},
            directory_entries={'/etc/cron.d': ['synthetic']},
            binaries={'/usr/bin/python3': asdict(self.binary)},
            timer_pins=[[u, 'c' * 64] for u in m.TIMERS],
            host_unit_pins=[[u, 'd' * 64] for u in h.HOST_UNITS + h.HOST_JOBS],
            host_source_pins=[['/etc/crontab', 'f' * 64]],
            idle_boundary=dict(apt_lock_paths=['/var/lib/dpkg/lock'],
                               job_units=list(h.HOST_UNITS + h.HOST_JOBS)
                               +[timer[:-6]+'.service' for timer in m.TIMERS]))
        self.lock = object.__new__(h.SharedLock)
        self.lock.held = lambda: self.held
        self.flock = lambda: x.FlockIdentity(self.manifest['lock_id'], os.getpid(), self.held)
        self.idle_edit = lambda frame: frame
        self.contract = Mock(return_value=True)
        self.classifier = Mock(side_effect=lambda ctx, *_: b.PersistentActivities(ctx.proof, (), ()))
        self.helper = Mock(side_effect=AssertionError('unexpected helper read'))
        self.bindings = b.ReadBindings(
            source_reader=lambda p, limit: self.files[p],
            directory_reader=lambda p: ('synthetic',), binary_reader=lambda p: self.binary,
            independent_flock=lambda: self.flock(),
            host_inventory=lambda: dict(units=self.hp.units, sources=self.hp.sources,
                                       states=copy.deepcopy(self.rows), processes=self.processes),
            process_contract=self.contract, helper_identity=self.helper,
            idle_boundary_reader=self.idle, host_instance=lambda: self.host,
            release_instance=lambda: self.release, classify=self.classifier,
            supervision_check=lambda: True)

    def build(self, **kw):
        sha = m.sha(m.encode(self.manifest))
        self.pins = m.Pins(self.manifest['lock_id'], sha, 'b' * 64,
                           tuple(map(tuple, self.manifest['timer_pins'])))
        self.hp = h.HostPins(sha, tuple(map(tuple, self.manifest['host_unit_pins'])),
                            tuple(map(tuple, self.manifest['host_source_pins'])))
        self.scope = ExerciseScope(self.owner, self.pins, self.hp)
        args = dict(lock=self.lock, bindings=self.bindings, original_states=self.original,
                    boot_id=self.boot, deadline=200, clock=lambda: self.now)
        args.update(kw)
        self.check = b.BootstrapReadCheck(self.scope, self.manifest, sha, **args)
        return self.check

    def idle(self):
        scope = self.manifest['idle_boundary']
        return self.idle_edit(x.IdleBoundary(self.boot, b.time.time_ns(),
            tuple((p, ()) for p in scope['apt_lock_paths']),
            tuple((u, self.rows[u]['Job'] if u in self.rows else self.extra_jobs.get(u,'0'))
                  for u in scope['job_units']), (), (), None, ()))

    def commit(self):
        # Exact in-process types, with synthetic state only; no constructors
        # capable of creating journals, running commands or acquiring OS locks.
        self.host = object.__new__(h.HostScheduling)
        self.host.failed, self.host.lock, self.host.pins = False, self.lock, self.hp
        self.host.expected = {u: (a, s) for u, a, s in self.original}
        self.host.restoring = True
        proof = m.SuccessProof(m.Verification(self.owner, '1' * 64, 'synthetic-r1', 'b' * 64),
                               'synthetic-completion')
        self.host.proof = proof
        completion = dict(scope=x.EXERCISE_SCOPE, owner=self.owner, no_data_cut=True,
            baseline_sha256='2' * 64, final_sha256='2' * 64,
            completion_id=proof.completion_id, verification=asdict(proof.verification))
        self.host.value = dict(before=copy.deepcopy(self.original_rows),
            completion_id=proof.completion_id, exercise=dict(completion=completion),
            started=[], start_intent=None,stage='owner-routes-committed',pins=asdict(self.hp))
        self.release = object.__new__(TwoPhaseRelease)
        self.release.lock = self.lock
        self.release.f = type('SyntheticFence', (), dict(owner=self.owner, pins=self.pins))()
        self.release.used = True
        self.release.before = tuple(m.TimerState(u, pin, True, True)
                                    for u, pin in self.pins.timer_sha256)
        self.release.value = dict(stage='maintenance-committed-timer-restore-pending',
            owner=self.owner, pins=asdict(self.pins), proof=asdict(proof),
            deleted=['evo', 'admin'], started=[], start_intent=None,
            original=[asdict(state) for state in self.release.before])
        return proof

    def updater(self):
        unit = 'apt-daily.service'
        timer = 'apt-daily.timer'
        self.host.value['start_intent'] = timer
        self.host.value['started'] = ['cron.service']
        self.host.value['stage'] = 'start-intent'
        proc = h.Process(900, '123', ('/usr/bin/apt-get', 'upgrade'), '/usr/bin/apt-get',
                         '0::/system.slice/' + unit)
        self.processes = (proc,)
        self.rows[unit].update(ActiveState='active', SubState='running', MainPID='900', Job='23')
        self.idle_edit = lambda f: replace(f, apt_locks=((f.apt_locks[0][0], (900,)),),
                                           systemd_jobs=(('23', unit),))
        self.classifier.side_effect = lambda ctx, *_: b.PersistentActivities(
            ctx.proof, (proc,), ((unit, timer),))
        return proc

    def run(self, operation='host-policy'):
        return self.check(self.scope, operation)


class BootstrapReadTests(unittest.TestCase):
    def setUp(self):
        self.guards = ExitStack()
        self.addCleanup(self.guards.close)
        # Imports are complete. No test may perform filesystem/network/process
        # I/O; genuine kernel flock observation is represented, not exercised.
        for target in ('builtins.open', 'os.open', 'subprocess.Popen', 'socket.socket',
                       'operational_host.JsonJournal.read', 'operational_host.JsonJournal.write',
                       'operational_exclusion.Exclusion.check',
                       'operational_exclusion.Exclusion._host',
                       'operational_exclusion.Exclusion._panel_proxy',
                       'operational_exclusion.Exclusion._deleted'):
            self.guards.enter_context(patch(target, side_effect=AssertionError('forbidden: ' + target)))
        self.guards.enter_context(patch.object(b.time, 'time_ns', return_value=123456789))
        self.f = Fixture()
        self.f.build()

    def rejected(self, f=None):
        f = f or self.f
        with self.assertRaisesRegex(m.Rejected, '^bootstrap-read-rejected-manual-reconcile$'):
            f.run()
        self.assertTrue(f.check.failed)
        self.assertFalse(f.check.running)
        with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
            f.run()

    def test_constructor_contracts(self):
        for edit in (lambda f: f.manifest.update(panel_source_kind='live'),
                     lambda f: f.manifest.update(no_shutdown_human_window=False),
                     lambda f: f.manifest.update(files={}),
                     lambda f: f.manifest['idle_boundary'].update(job_units=[])):
            with self.subTest(edit=edit):
                f = Fixture()
                edit(f)
                with self.assertRaises(m.Rejected):
                    f.build()
        for kwargs in (dict(lock=object()), dict(bindings=replace(self.f.bindings, classify=None)),
                       dict(original_states=()), dict(boot_id='')):
            with self.subTest(kwargs=kwargs), self.assertRaises(m.Rejected):
                self.f.build(**kwargs)

        self.f.build(deadline=1880)
        for kwargs in (dict(deadline=100), dict(deadline=1881), dict(deadline=float('nan')),
                       dict(deadline=True), dict(read_seconds=0), dict(read_seconds=31),
                       dict(read_seconds=float('inf'))):
            with self.subTest(kwargs=kwargs), self.assertRaises(m.Rejected):
                self.f.build(**kwargs)

    def test_locked_operations_sources_and_forbidden_journal_paths(self):
        for op in b.BootstrapReadCheck.OPERATIONS:
            self.assertTrue(self.f.run(op))
        self.f.classifier.assert_not_called()
        self.assertEqual(self.f.contract.call_count, 4)
        self.f.files[next(iter(self.f.files))] = TrustedFile(b'changed', 0, 0, 0o600)
        self.rejected()

    def test_independent_flock_observation_not_boolean_or_foreign(self):
        for held in (True, False):
            for kind in ('boolean', 'pid', 'lock', 'held'):
                with self.subTest(held=held, kind=kind):
                    f = Fixture()
                    f.build()
                    if not held:
                        f.commit()
                    f.held = held
                    good = x.FlockIdentity(f.pins.lock_id, os.getpid(), held)
                    bad = {'boolean': True, 'pid': replace(good, pid=good.pid + 1),
                           'lock': replace(good, lock_id='foreign'), 'held': replace(good, held=not held)}[kind]
                    f.flock = lambda: bad
                    self.rejected(f)

    def test_callback_deadline_and_global_deadline_poison(self):
        def slow(path, limit):
            self.f.now += 5
            return self.f.files[path]
        self.f.build(bindings=replace(self.f.bindings, source_reader=slow))
        self.rejected()
        f = Fixture()
        f.build()
        f.now = 200
        self.rejected(f)

    def test_host_owned_phase_and_original_state(self):
        self.f.commit()
        self.f.host.expected['cron.service'] = ('inactive', 'dead')
        self.f.rows['cron.service'].update(ActiveState='inactive', SubState='dead')
        self.assertTrue(self.f.run())
        self.f.host.value['before']['cron.service']['ActiveState'] = 'inactive'
        self.rejected()

    def test_instance_disappearance_replacement_and_foreign_release(self):
        for which in ('host', 'release'):
            for change in ('gone', 'replacement', 'foreign'):
                with self.subTest(which=which, change=change):
                    f = Fixture()
                    f.build()
                    f.commit()
                    self.assertTrue(f.run())
                    instance = getattr(f, which)
                    if change == 'gone':
                        setattr(f, which, None)
                    elif change == 'replacement':
                        setattr(f, which, copy.copy(instance))
                    elif which == 'host':
                        instance.pins = replace(f.hp, policy_sha256='0' * 64)
                    else:
                        instance.f.owner = '0' * 32
                    self.rejected(f)

    def test_restore_context_tracks_both_owners_intent_and_confirmation(self):
        proof = self.f.commit()
        self.f.held = False
        self.assertTrue(self.f.run())
        self.assertEqual(self.f.classifier.call_args.args[0], b.RestoreContext(proof, ()))
        self.f.host.value['start_intent'] = 'apt-daily.timer'
        self.f.host.value['started'] = ['cron.service']
        self.f.host.value['stage'] = 'start-intent'
        self.f.release.value['started'] = [m.TIMERS[0]]
        self.f.release.value['stage'] = 'timer-start-confirmed'
        self.assertTrue(self.f.run())
        ctx = self.f.classifier.call_args.args[0]
        self.assertIn(('apt-daily.service', 'apt-daily.timer'), ctx.allowed_pairs)
        self.assertIn((m.TIMERS[0][:-6] + '.service', m.TIMERS[0]), ctx.allowed_pairs)
        self.f.release.before = tuple(replace(s, active=False) for s in self.f.release.before)
        self.rejected()

    def test_authorized_queued_application_job_is_observed_not_filtered(self):
        proof = self.f.commit()
        self.f.held = False
        timer = m.TIMERS[0]
        unit = timer[:-6]+'.service'
        self.f.release.value.update(stage='timer-start-intent',start_intent=timer)
        self.f.extra_jobs[unit] = '23'
        proc = h.Process(910,'124',('/usr/bin/python3','/opt/clicaepede/kan133/backup.py','backup'),
                         '/usr/bin/python3.12','0::/system.slice/'+unit)
        self.f.processes = (proc,)
        self.f.classifier.side_effect = lambda ctx,*_: b.PersistentActivities(proof,(proc,),((unit,timer),))
        self.f.idle_edit = lambda frame: replace(frame,systemd_jobs=(('23',unit),))
        self.assertTrue(self.f.run())

    def test_impossible_restore_progress_rejects(self):
        for kind in ('release-order','release-final','release-original','host-order'):
            with self.subTest(kind=kind):
                f = Fixture();f.build();f.commit();f.held=False
                if kind == 'release-order':
                    f.release.value.update(stage='timer-start-confirmed',started=[m.TIMERS[1]])
                elif kind == 'release-final':
                    f.release.value.update(stage='released',start_intent=m.TIMERS[0])
                elif kind == 'release-original':
                    f.release.value['original'][0]['active'] = False
                else:
                    f.host.value.update(stage='start-intent',start_intent='apt-daily.timer')
                self.rejected(f)

    def test_unlocked_commit_and_scope_authorization(self):
        for change in ('absent', 'stage', 'proof', 'deleted', 'used', 'operation'):
            with self.subTest(change=change):
                f = Fixture()
                f.build()
                f.held = False
                if change != 'absent':
                    f.commit()
                    if change == 'stage':
                        f.release.value['stage'] = 'guard-delete-intent'
                    elif change == 'proof':
                        f.release.value['proof']['verification']['owner'] = '0' * 32
                    elif change == 'deleted':
                        f.release.value['deleted'] = ['evo']
                    elif change == 'used':
                        f.release.used = False
                if change == 'operation':
                    with self.assertRaises(m.Rejected):
                        f.run('host-journal')
                else:
                    self.rejected(f)

    def test_persistent_activity_keeps_all_actors_in_process_contract(self):
        self.f.commit()
        self.f.held = False
        proc = self.f.updater()
        self.assertTrue(self.f.run())
        self.assertEqual(self.f.contract.call_args.args[0], (proc,))
        self.f.contract.return_value = False
        self.rejected()

    def test_persistent_classification_rejects_foreign_results(self):
        for kind in ('boolean', 'proof', 'pair', 'process', 'cgroup'):
            with self.subTest(kind=kind):
                f = Fixture()
                f.build()
                proof = f.commit()
                f.held = False
                proc = f.updater()
                pair = ('apt-daily.service', 'apt-daily.timer')
                if kind == 'cgroup':
                    proc = replace(proc, cgroup='0::/foreign.service')
                    f.processes = (proc,)
                result = b.PersistentActivities(proof, (proc,), (pair,))
                result = {'boolean': True,
                    'proof': replace(result, proof=replace(proof, completion_id='foreign')),
                    'pair': replace(result, unit_pairs=(('foreign.service', pair[1]),)),
                    'process': replace(result, processes=(replace(proc, start='999'),)),
                    'cgroup': result}[kind]
                f.classifier.side_effect = None
                f.classifier.return_value = result
                self.rejected(f)

    def test_under_lock_never_admits_os_writer_or_foreign_queue(self):
        for kind in ('writer', 'queue', 'apt-lock'):
            with self.subTest(kind=kind):
                f = Fixture()
                f.build()
                f.commit()
                if kind == 'writer':
                    f.processes = (h.Process(900, '123', ('/usr/bin/apt-get',), '/usr/bin/apt-get', ''),)
                elif kind == 'queue':
                    f.rows['apt-daily.service']['Job'] = '23'
                else:
                    f.idle_edit = lambda frame: replace(frame, apt_locks=((frame.apt_locks[0][0], (900,)),))
                self.rejected(f)
                f.classifier.assert_called_once()

    def test_trusted_listener_integrity_assumption_and_identity_reread(self):
        proc = h.Process(901, '124', ('unattended-upgrade-shutdown',), '/usr/bin/python3',
                         '0::/system.slice/unattended-upgrades.service')
        identity = x.ExistingOSShutdownListener(self.f.boot, proc.pid, proc.start, proc.argv,
            proc.exe, 'e' * 64, proc.cgroup, proc.pid)
        self.f.manifest['shutdown_helper'] = dict(mode=x.TRUSTED_LISTENER,
            identity=asdict(identity), loaded_script_bytes='UNPROVEN',
            loaded_script_integrity='UNPROVEN', actor_trust_assumption=x.ACTOR_ASSUMPTION)
        self.f.processes = (proc,)
        self.f.rows['unattended-upgrades.service'].update(
            ActiveState='active', SubState='running', MainPID=str(proc.pid))
        self.f.helper.side_effect = None
        self.f.helper.return_value = identity
        self.f.build()
        self.assertTrue(self.f.run())
        self.assertEqual(self.f.helper.call_count, 2)
        self.assertEqual(self.f.contract.call_args.args[0], (proc,))
        self.f.manifest['shutdown_helper']['loaded_script_integrity'] = 'PROVEN'
        self.f.build()
        self.rejected()
        self.f.manifest['shutdown_helper']['loaded_script_integrity'] = 'UNPROVEN'
        self.f.build()
        self.f.helper.side_effect = [identity, replace(identity, start='125')]
        self.rejected()

    def test_idle_freshness_shutdown_and_second_boundary(self):
        for values in (dict(boot_id='foreign'), dict(observed_at_ns=0),
                       dict(queued_shutdown=('queued',)), dict(scheduled_shutdown='scheduled'),
                       dict(unclassified_updates=('unknown',)), dict(systemd_jobs=(('23', 'foreign.service'),))):
            with self.subTest(values=values):
                f = Fixture()
                f.build()
                f.idle_edit = lambda frame: replace(frame, **values)
                self.rejected(f)
        calls = []
        def edit(frame):
            calls.append(frame)
            return frame if len(calls) == 1 else replace(frame, scheduled_shutdown='new')
        self.f.idle_edit = edit
        self.rejected()
        self.assertEqual(len(calls), 2)

    def test_recursive_read_is_rejected_and_poisoned(self):
        self.f.build(bindings=replace(self.f.bindings, source_reader=lambda *_: self.f.run()))
        self.rejected()

    def test_regression_authorized_raw_apt_observation_reaches_classifier(self):
        """Raw observations are explained only by exact journal-authorized work."""
        self.f.commit()
        self.f.held = False
        proc = self.f.updater()
        base_edit = self.f.idle_edit
        self.f.idle_edit = lambda frame: replace(base_edit(frame),
                                                unclassified_updates=((proc.pid, proc.start),))
        result = self.f.run()
        self.assertTrue(result)
        self.f.classifier.assert_called_once()

    def test_unexplained_raw_update_still_rejects_after_classification(self):
        self.f.commit()
        self.f.held = False
        self.f.updater()
        base_edit = self.f.idle_edit
        self.f.idle_edit = lambda frame: replace(base_edit(frame),
                                                unclassified_updates=((999999, '100'),))
        self.rejected()
        self.f.classifier.assert_called_once()


if __name__ == '__main__':
    unittest.main(verbosity=2)
