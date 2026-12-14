"""EXPLICIT OFFLINE SYNTHETIC fixtures, not production attestation.

Run python -B this file. No SSH, services, journals, locks or live readers.
Imports use the current repository library.
"""
from contextlib import ExitStack
from dataclasses import asdict, replace
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parent
sys.path[:0] = [str(SOURCE), str(Path(__file__).resolve().parent)]

import maintenance_fence as m
from maintenance_timers import TrustedFile
import operational_bootstrap as b
import operational_host as h
import operational_exclusion as x
import operational_restore as r


APP = '/opt/clicaepede/kan133/'
SCHEDULER = '/opt/clicaepede/kan135/scheduler.py'
APT = '/usr/lib/apt/apt.systemd.daily'
HELPER = '/usr/lib/apt/apt-helper'
PROFILES = (
    ('kan133-backup.service', ('/usr/bin/python3', APP+'backup.py', 'backup')),
    ('kan133-recover.service', ('/usr/bin/python3', APP+'backup.py', 'recover')),
    ('kan133-monitor.service', ('/usr/bin/python3', APP+'monitor.py')),
    ('kan133-retention.service', ('/usr/bin/python3', APP+'retention.py', '--apply')),
    ('kan135-monitor.service', ('/usr/bin/python3', '-B', SCHEDULER, 'monitor')),
    ('kan135-retry.service', ('/usr/bin/python3', '-B', SCHEDULER, 'retry')),
    ('apt-daily.service', ('/bin/sh', APT, 'update')),
    ('apt-daily-upgrade.service', ('/bin/sh', APT, 'install')),
)


class Fixture:
    """Every observation and actor decision is explicit in-memory test data."""

    def __init__(self, unit='kan133-backup.service', argv=None):
        self.unit = unit
        self.pair = (unit, unit.removesuffix('.service')+'.timer')
        self.owner, self.writer = 'a'*32, 'b'*64
        self.proof = m.SuccessProof(
            m.Verification(self.owner, 'c'*64, 'synthetic-read', self.writer),
            'synthetic-completion')
        self.context = b.RestoreContext(self.proof, (self.pair,))
        paths = {APP+'backup.py', APP+'monitor.py', APP+'retention.py', SCHEDULER, APT}
        paths.update(self.fragment(u) for u, _ in PROFILES)
        self.files = {p: TrustedFile(('synthetic source '+p).encode(), 0, 0, 0o644)
                      for p in paths}
        self.binaries = {
            '/usr/bin/python3': x.BinaryIdentity('/usr/bin/python3.12', 'd'*64, 0, 0, 0o755),
            '/usr/bin/dash': x.BinaryIdentity('/usr/bin/dash', 'e'*64, 0, 0, 0o755),
            HELPER: x.BinaryIdentity(HELPER, 'f'*64, 0, 0, 0o755),
        }
        self.manifest = dict(owner=self.owner, writer_scope_sha256=self.writer,
            apt_sandbox_uid=42,
            files={p: dict(sha256=m.sha(f.data), modes=[f.mode]) for p, f in self.files.items()},
            binaries={p: asdict(v) for p, v in self.binaries.items()},
            idle_boundary=dict(job_units=[u for u, _ in PROFILES]))
        self.states = {u: dict(Id=u, LoadState='loaded', FragmentPath=self.fragment(u),
            DropInPaths='', NeedDaemonReload='no', ActiveState='inactive', SubState='dead',
            MainPID='0', ControlPID='0', Job='0') for u, _ in PROFILES}
        argv = argv or dict(PROFILES)[unit]
        binary = self.binaries['/usr/bin/dash' if argv[0] == '/bin/sh' else argv[0]]
        root = h.Process(900, 'synthetic-start-900', argv, binary.target,
                         '0::/system.slice/'+unit)
        self.processes = (root,)
        self.images = {root.pid: r.ProcessImage(root.pid, root.start, 1, root.argv,
            root.exe, binary.sha256, 0, root.cgroup)}
        self.states[unit].update(ActiveState='active', SubState='running', MainPID='900')
        self.rows = self.states
        self.pins = h.HostPins('1'*64, (), ())
        self.source_calls, self.actor_calls = [], []
        self.expected_processes, self.expected_admitted = self.processes, self.processes
        self.actor_result, self.boundary_ok = True, True
        self.build()

    @staticmethod
    def fragment(unit):
        return ('/etc/systemd/system/' if unit.startswith('kan')
                else '/usr/lib/systemd/system/')+unit

    def source(self, path, limit):
        assert limit == 65536, 'source read must be bounded to 64 KiB'
        self.source_calls.append(path)
        return self.files[path]

    def actors(self, processes, rows, pins, *, admitted):
        assert processes is self.expected_processes, 'must inspect ALL original actors'
        assert rows is self.rows and pins is self.pins
        assert admitted == self.expected_admitted, 'explicit admitted identities required'
        self.actor_calls.append((processes, admitted))
        return self.actor_result

    def build(self):
        self.classifier = r.Classifier(self.manifest, source_reader=self.source,
            state_reader=lambda u: dict(self.states[u]), image_reader=lambda p: self.images[p.pid],
            actor_contract=self.actors, boundary=lambda: self.boundary_ok)

    def frame(self):
        jobs = tuple((u, s['Job']) for u, s in self.states.items())
        queue = tuple((job, u) for u, job in jobs if job not in ('', '0'))
        return x.IdleBoundary('synthetic-boot', 123456789, (), jobs, queue, (), None, ())

    def classify(self, **kwargs):
        args = dict(context=self.context, processes=self.processes, rows=self.rows, frame=self.frame())
        args.update(kwargs)
        return self.classifier.classify(**args)

    def child(self, pid=901, ppid=900, argv=('/usr/bin/worker', 'synthetic')):
        proc = h.Process(pid, 'synthetic-start-'+str(pid), argv, argv[0],
                         '0::/system.slice/'+self.unit)
        self.images[pid] = r.ProcessImage(pid, proc.start, ppid, argv, proc.exe,
                                          '2'*64, 0, proc.cgroup)
        self.processes += (proc,)
        self.expected_processes = self.expected_admitted = self.processes
        return proc


class RestoreClassifierTests(unittest.TestCase):
    def setUp(self):
        guards = ExitStack()
        self.addCleanup(guards.close)
        for target in ('builtins.open', 'os.open', 'subprocess.Popen', 'socket.socket'):
            guards.enter_context(patch(target, side_effect=AssertionError('offline only: '+target)))
        self.f = Fixture()

    def rejected(self, fixture=None, **kwargs):
        with self.assertRaises(m.Rejected):
            (fixture or self.f).classify(**kwargs)

    def test_all_eight_fixed_root_profiles(self):
        for unit, argv in PROFILES:
            with self.subTest(unit=unit):
                f = Fixture(unit, argv)
                result = f.classify()
                self.assertIs(type(result), b.PersistentActivities)
                self.assertIs(result.proof, f.proof)
                self.assertEqual(result.processes, f.processes)
                self.assertEqual(result.unit_pairs, (f.pair,))
                self.assertIn(f.fragment(unit), f.source_calls)

    def test_application_descendants_and_all_actor_callback(self):
        f = self.f
        f.child()
        f.child(902, 901)
        other = h.Process(950, 'unrelated-start', ('/usr/bin/listener',),
                          '/usr/bin/listener', '0::/system.slice/listener.service')
        admitted = f.processes
        f.processes += (other,)
        f.expected_processes, f.expected_admitted = f.processes, admitted
        self.assertTrue(f.classifier.process_contract(f.processes, f.rows, f.pins,
            context=f.context, held=False, frame=f.frame()))
        self.assertEqual(f.actor_calls, [(f.processes, admitted)])

    def test_apt_exec_start_pre_control_pid(self):
        for unit in ('apt-daily.service', 'apt-daily-upgrade.service'):
            with self.subTest(unit=unit):
                f = Fixture(unit, (HELPER, 'wait-online'))
                f.states[unit].update(ActiveState='activating', SubState='start-pre',
                                      MainPID='0', ControlPID='900')
                self.assertEqual(f.classify().processes, f.processes)

    def test_apt_sandbox_child_uid_42_is_admitted(self):
        for unit in ('apt-daily.service', 'apt-daily-upgrade.service'):
            with self.subTest(unit=unit):
                f = Fixture(unit)
                child = f.child(argv=('/usr/lib/apt/methods/http',))
                f.images[child.pid] = replace(f.images[child.pid], uid=42)
                result = f.classify()
                self.assertEqual(result.processes, f.processes)
                self.assertEqual(result.unit_pairs, (f.pair,))
                self.assertTrue(f.classifier.process_contract(f.processes, f.rows, f.pins,
                    context=f.context, held=False, frame=f.frame()))
                self.assertEqual(f.actor_calls, [(f.processes, f.processes)])

    def test_apt_child_foreign_uid_is_rejected(self):
        for unit in ('apt-daily.service', 'apt-daily-upgrade.service'):
            for uid in (43, 1000, -1, True):
                with self.subTest(unit=unit, uid=uid):
                    f = Fixture(unit)
                    child = f.child(argv=('/usr/lib/apt/methods/http',))
                    f.images[child.pid] = replace(f.images[child.pid], uid=uid)
                    self.rejected(f)

    def test_application_child_cannot_use_apt_sandbox_uid(self):
        for unit, argv in PROFILES[:6]:
            with self.subTest(unit=unit):
                f = Fixture(unit, argv)
                child = f.child()
                f.images[child.pid] = replace(f.images[child.pid], uid=42)
                self.rejected(f)

    def test_root_cannot_use_apt_sandbox_uid(self):
        cases = PROFILES + (
            ('apt-daily.service', (HELPER, 'wait-online')),
            ('apt-daily-upgrade.service', (HELPER, 'wait-online')),
        )
        for unit, argv in cases:
            with self.subTest(unit=unit, argv=argv):
                f = Fixture(unit, argv)
                f.images[900] = replace(f.images[900], uid=42)
                if argv[0] == HELPER:
                    f.states[unit].update(ActiveState='activating', SubState='start-pre',
                                         MainPID='0', ControlPID='900')
                with self.assertRaisesRegex(m.Rejected, '^restore-root-uid$'):
                    f.classify()

    def test_queued_job_without_pid_requires_pinned_unit_and_queue_evidence(self):
        f = self.f
        f.processes = ()
        f.states[f.unit].update(ActiveState='inactive', SubState='dead', MainPID='0', Job='23')
        result = f.classify()
        self.assertEqual(result.processes, ())
        self.assertEqual(result.unit_pairs, (f.pair,))
        self.assertIn(f.fragment(f.unit), f.source_calls)
        for queue in ((), (('24', f.unit),), (('23', 'foreign.service'),)):
            with self.subTest(queue=queue):
                self.rejected(frame=replace(f.frame(), systemd_jobs=queue))
        f.files[f.fragment(f.unit)] = TrustedFile(b'foreign unit', 0, 0, 0o644)
        self.rejected()

    def test_unit_job_observation_must_match_state(self):
        self.rejected(frame=replace(self.f.frame(), unit_jobs=()))

    def test_idle_pinned_unit_admits_nothing(self):
        f = self.f
        f.processes = ()
        f.states[f.unit].update(ActiveState='inactive', SubState='dead', MainPID='0')
        self.assertEqual(f.classify(), b.PersistentActivities(f.proof, (), ()))

    def test_foreign_source_hash_mode_owner_or_boolean_is_rejected(self):
        path = APP+'backup.py'
        original = self.f.files[path]
        for value in (True, replace(original, data=b'foreign'), replace(original, mode=0o666),
                      replace(original, uid=1000), replace(original, gid=1000)):
            with self.subTest(value=value):
                self.f.files[path] = value
                self.rejected()

    def test_wrong_root_hash_uid_exe_and_argv_are_rejected(self):
        original = self.f.images[900]
        for change in (dict(sha256='3'*64), dict(uid=1000), dict(exe='/tmp/python'),
                       dict(argv=original.argv+('--foreign',))):
            with self.subTest(change=change):
                self.f.images[900] = replace(original, **change)
                self.rejected()
        self.f.images[900] = replace(original, argv=('/usr/bin/python3', APP+'backup.py', 'foreign'))
        self.f.processes = (replace(self.f.processes[0], argv=self.f.images[900].argv),)
        self.rejected()

    def test_unknown_control_pid_profile_is_rejected(self):
        f = self.f
        f.child(argv=('/usr/bin/unknown-prestart',))
        f.states[f.unit]['ControlPID'] = '901'
        self.rejected()

    def test_foreign_pid_cgroup_and_reused_start_are_rejected(self):
        original = self.f.images[900]
        for change in (dict(pid=999), dict(start='reused-start'),
                       dict(cgroup='0::/system.slice/foreign.service')):
            with self.subTest(change=change):
                self.f.images[900] = replace(original, **change)
                self.rejected()
        self.f.images[900] = original
        self.f.processes = (replace(self.f.processes[0], cgroup='0::/system.slice/foreign.service'),)
        self.rejected()

    def test_descendants_require_complete_noncyclic_root_ancestry(self):
        for ppid in (1, 999, 901):
            with self.subTest(ppid=ppid):
                f = Fixture()
                f.child(ppid=ppid)
                self.rejected(f)

    def test_prune_is_never_authorized_even_as_descendant(self):
        for argv in (('/usr/bin/docker', 'system', 'prune'),
                     ('/usr/bin/containerd', 'prune')):
            with self.subTest(argv=argv):
                f = Fixture()
                f.child(argv=argv)
                self.rejected(f)

    def test_unauthorized_pair_wrong_proof_and_missing_job_scope(self):
        f = self.f
        for context in (None, replace(f.context, allowed_pairs=((f.unit, 'foreign.timer'),)),
                        replace(f.context, allowed_pairs=f.context.allowed_pairs*2),
                        replace(f.context, proof=replace(f.proof, verification=replace(
                            f.proof.verification, owner='9'*32))),
                        replace(f.context, proof=replace(f.proof, verification=replace(
                            f.proof.verification, writer_scope_sha256='9'*64)))):
            with self.subTest(context=context):
                self.rejected(context=context)
        f.manifest['idle_boundary']['job_units'] = []
        f.build()
        self.rejected()

    def test_unit_provenance_and_boundary_are_required(self):
        for field, value in (('Id', 'foreign.service'), ('LoadState', 'not-found'),
                             ('FragmentPath', '/tmp/foreign.service'),
                             ('DropInPaths', '/etc/systemd/system/override.conf'),
                             ('NeedDaemonReload', 'yes')):
            with self.subTest(field=field):
                f = Fixture()
                f.states[f.unit][field] = value
                self.rejected(f)
        self.f.boundary_ok = False
        self.rejected()

    def test_process_contract_requires_committed_context_to_classify(self):
        f = self.f
        f.expected_admitted = ()
        with patch.object(f.classifier, 'classify', side_effect=AssertionError('no classification')):
            for context, held in ((None, True), (None, False)):
                self.assertTrue(f.classifier.process_contract(f.processes, f.rows, f.pins,
                    context=context, held=held))
        self.assertEqual(len(f.actor_calls), 2)
        f.expected_admitted = f.processes
        self.assertTrue(f.classifier.process_contract(f.processes,f.rows,f.pins,
            context=f.context,held=True,frame=f.frame()))
        f.actor_result = False
        f.expected_admitted = ()
        with self.assertRaises(m.Rejected):
            f.classifier.process_contract(f.processes, f.rows, f.pins)
        with self.assertRaises(m.Rejected):
            f.classifier.process_contract(f.processes, f.rows, f.pins,
                                          context=f.context, held=False)

    def test_os_job_never_admitted_under_checkpoint_lock(self):
        f = Fixture('apt-daily.service')
        with self.assertRaisesRegex(m.Rejected,'os-writer-under-lock'):
            f.classifier.process_contract(f.processes,f.rows,f.pins,
                context=f.context,held=True,frame=f.frame())


class PreparationClassifierTests(unittest.TestCase):
    def setUp(self):
        guards = ExitStack()
        self.addCleanup(guards.close)
        for target in ('builtins.open', 'os.open', 'subprocess.Popen', 'socket.socket'):
            guards.enter_context(patch(target, side_effect=AssertionError('offline only: '+target)))
        self.f = Fixture()

    def classify(self, fixture=None, **kwargs):
        f = fixture or self.f
        args = dict(original_timer_names=(f.pair[1],), processes=f.processes,
                    rows=f.rows, frame=f.frame())
        args.update(kwargs)
        return f.classifier.classify_preparation(**args)

    def contract(self, fixture=None, **kwargs):
        f = fixture or self.f
        args = dict(processes=f.processes, rows=f.rows, host_pins=f.pins,
                    allowed_timer_names=(f.pair[1],), frame=f.frame())
        args.update(kwargs)
        return f.classifier.process_contract_preparation(**args)

    def rejected(self, fixture=None, **kwargs):
        with self.assertRaises(m.Rejected):
            self.classify(fixture, **kwargs)

    def test_six_app_roots_without_any_commit_context_or_proof(self):
        for unit, argv in PROFILES[:6]:
            with self.subTest(unit=unit):
                f = Fixture(unit, argv)
                del f.proof, f.context
                with patch.object(m, 'SuccessProof', side_effect=AssertionError('no fake proof')), \
                     patch.object(b, 'RestoreContext', side_effect=AssertionError('no fake context')):
                    result = self.contract(f)
                self.assertIs(type(result), r.DrainActivities)
                self.assertFalse(hasattr(result, 'proof'))
                self.assertEqual(result, r.DrainActivities(f.processes, (f.pair,)))
                self.assertEqual(f.actor_calls, [(f.processes, f.processes)])
                self.assertIn(f.fragment(unit), f.source_calls)
                self.assertIn(SCHEDULER if unit.startswith('kan135') else argv[1], f.source_calls)

    def test_fresh_fork_after_first_capture_and_complete_drain(self):
        f = self.f
        self.assertEqual(self.contract().processes, f.processes)
        f.child()
        f.child(902, 901)
        self.assertEqual(self.contract().processes, f.processes)
        f.processes = f.expected_processes = f.expected_admitted = ()
        f.states[f.unit].update(ActiveState='inactive', SubState='dead', MainPID='0')
        self.assertEqual(self.contract(), r.DrainActivities((), ()))
        self.assertEqual(len(f.actor_calls), 3)

    def test_queued_before_timer_stop_without_pid_is_attributed_from_whole_frame(self):
        f = self.f
        f.processes = f.expected_processes = f.expected_admitted = ()
        f.states[f.unit].update(ActiveState='inactive', SubState='dead', MainPID='0', Job='23')
        self.assertEqual(self.contract(), r.DrainActivities((), (f.pair,)))
        self.assertIn(f.fragment(f.unit), f.source_calls)
        for queue in ((), (('24', f.unit),), (('23', 'foreign.service'),),
                      (('23', f.unit), ('23', f.unit))):
            with self.subTest(queue=queue):
                self.rejected(frame=replace(f.frame(), systemd_jobs=queue))
        self.rejected(frame=replace(f.frame(), unit_jobs=()))
        self.rejected(frame=replace(f.frame(), unit_jobs=f.frame().unit_jobs*2))
        f.files[f.fragment(f.unit)] = TrustedFile(b'foreign unit', 0, 0, 0o644)
        self.rejected()

    def test_queue_can_start_into_verified_root_and_children(self):
        f = self.f
        f.states[f.unit]['Job'] = '23'
        f.child()
        self.assertEqual(self.contract(), r.DrainActivities(f.processes, (f.pair,)))
        f.states[f.unit]['Job'] = '0'
        self.assertEqual(self.contract().processes, f.processes)

    def test_original_timer_names_are_exact_unique_app_tuple(self):
        for names in (None, [], [self.f.pair[1]], (True,), (self.f.pair[1],)*2,
                      ('foreign.timer',), ('apt-daily.timer',), ('kan133-unknown.timer',)):
            with self.subTest(names=names):
                self.rejected(original_timer_names=names)
        self.assertEqual(self.classify(original_timer_names=()), r.DrainActivities((), ()))
        self.assertEqual(self.classify(original_timer_names=m.TIMERS).unit_pairs, (self.f.pair,))

    def test_unselected_foreign_and_os_work_is_not_admitted_and_all_actors_are_checked(self):
        f = self.f
        foreign = h.Process(950, 'foreign-start', ('/usr/bin/docker', 'run', 'foreign'),
                            '/usr/bin/docker', '0::/system.slice/foreign.service')
        apt = h.Process(951, 'apt-start', ('/bin/sh', APT, 'update'),
                        '/usr/bin/dash', '0::/system.slice/apt-daily.service')
        admitted = f.processes
        f.processes += (foreign, apt)
        f.expected_processes, f.expected_admitted = f.processes, admitted
        f.states['apt-daily.service'].update(MainPID='951', ActiveState='active', SubState='running')
        f.actor_result = False
        with self.assertRaisesRegex(m.Rejected, '^restore-actor-contract$'):
            self.contract()
        self.assertEqual(f.actor_calls, [(f.processes, admitted)])
        self.assertEqual(self.classify().processes, admitted)
        self.assertEqual(self.classify(original_timer_names=()).processes, ())

    def test_unselected_queued_jobs_are_not_authorized_main_must_validate_global_frame(self):
        f = self.f
        f.states['apt-daily.service']['Job'] = '24'
        frame = replace(f.frame(), systemd_jobs=f.frame().systemd_jobs+(('25', 'foreign.service'),))
        self.assertEqual(self.classify(frame=frame).unit_pairs, (f.pair,))
        self.assertEqual(self.classify(original_timer_names=(), frame=frame).unit_pairs, ())

    def test_main_positional_api_checks_every_actor_even_without_eligible_timers(self):
        f = self.f
        helper = h.Process(950, 'helper-start', ('/usr/bin/python3', '/opt/source-helper.py'),
                           '/usr/bin/python3.12', '0::/system.slice/unattended-upgrades.service')
        foreign = h.Process(951, 'foreign-start', ('/usr/bin/docker', 'run', 'foreign'),
                            '/usr/bin/docker', '0::/system.slice/foreign.service')
        f.processes += (helper, foreign)
        f.expected_processes, f.expected_admitted = f.processes, ()
        result = f.classifier.process_contract_preparation(f.processes, f.rows, f.pins, (), f.frame())
        self.assertEqual(result, r.DrainActivities((), ()))
        self.assertEqual(f.actor_calls, [(f.processes, ())])
        f.actor_result = False
        with self.assertRaisesRegex(m.Rejected, '^restore-actor-contract$'):
            f.classifier.process_contract_preparation(f.processes, f.rows, f.pins, (), f.frame())
        self.assertEqual(f.actor_calls, [(f.processes, ()), (f.processes, ())])

    def test_unknown_argv_never_authorized_by_fixed_name_and_cgroup(self):
        f = self.f
        argv = ('/usr/bin/python3', APP+'backup.py', 'unknown')
        f.processes = (replace(f.processes[0], argv=argv),)
        f.images[900] = replace(f.images[900], argv=argv)
        self.rejected()

    def test_root_and_child_image_integrity_pid_reuse_uid_and_cgroup(self):
        for child in (False, True):
            for change in (dict(pid=999), dict(start='reused-start'), dict(uid=1000),
                           dict(cgroup='0::/system.slice/foreign.service'),
                           dict(argv=('/tmp/foreign',)), dict(exe='/tmp/foreign')):
                with self.subTest(child=child, change=change):
                    f = Fixture()
                    pid = f.child().pid if child else 900
                    f.images[pid] = replace(f.images[pid], **change)
                    self.rejected(f)
        f = self.f
        f.images[900] = replace(f.images[900], sha256='3'*64)
        self.rejected()

    def test_nonroot_app_children_and_broken_ancestry_are_rejected(self):
        for unit, argv in PROFILES[:6]:
            for change in (dict(uid=42), dict(uid=True), dict(ppid=1), dict(ppid=999),
                           dict(ppid=901), dict(sha256='not-a-hash')):
                with self.subTest(unit=unit, change=change):
                    f = Fixture(unit, argv)
                    child = f.child()
                    f.images[child.pid] = replace(f.images[child.pid], **change)
                    self.rejected(f)

    def test_prune_and_os_writers_never_authorized_even_as_app_children(self):
        for argv in (('/usr/bin/docker', 'system', 'prune'), ('/usr/bin/containerd', 'prune'),
                     ('/usr/bin/apt-get', 'update'), ('/usr/bin/apt', 'update'),
                     ('/usr/bin/dpkg', '--configure', '-a'), ('/bin/sh', APT, 'update'),
                     (HELPER, 'wait-online'), ('/usr/bin/unattended-upgrade',)):
            with self.subTest(argv=argv):
                f = Fixture()
                f.child(argv=argv)
                self.rejected(f)

    def test_sources_and_service_provenance_cannot_be_relaxed(self):
        for path in (APP+'backup.py', self.f.fragment(self.f.unit)):
            for change in (dict(data=b'foreign'), dict(uid=1000), dict(gid=1000), dict(mode=0o666)):
                with self.subTest(path=path, change=change):
                    f = Fixture()
                    f.files[path] = replace(f.files[path], **change)
                    self.rejected(f)
        for field, value in (('Id', 'foreign.service'), ('LoadState', 'not-found'),
                             ('FragmentPath', '/tmp/foreign.service'), ('DropInPaths', 'override'),
                             ('NeedDaemonReload', 'yes'), ('MainPID', '999'), ('ControlPID', '999')):
            with self.subTest(field=field):
                f = Fixture()
                f.states[f.unit][field] = value
                self.rejected(f)

    def test_root_binary_manifest_and_observation_scope_still_required(self):
        for change in (dict(target='/tmp/python'), dict(sha256='3'*64),
                       dict(uid=1000), dict(gid=1000), dict(mode=0o666)):
            with self.subTest(change=change):
                f = Fixture()
                f.manifest['binaries']['/usr/bin/python3'].update(change)
                f.build()
                self.rejected(f)
        self.f.manifest['idle_boundary']['job_units'] = []
        self.f.build()
        self.rejected()

    def test_observations_and_boundary_must_remain_fresh(self):
        f = self.f
        initial = dict(f.states[f.unit])
        with patch.object(f.classifier, 'state', side_effect=(initial, dict(initial, MainPID='901'))):
            self.rejected()
        with patch.object(f.classifier, 'boundary', side_effect=(True, False)):
            self.rejected()
        f.boundary_ok = False
        self.rejected()

    def test_actor_contract_runs_each_time_and_requires_literal_true(self):
        f = self.f
        self.contract()
        self.contract()
        self.assertEqual(len(f.actor_calls), 2)
        for result in (False, None, 1):
            f.actor_result = result
            with self.assertRaisesRegex(m.Rejected, '^restore-actor-contract$'):
                self.contract()
        f.images[900] = replace(f.images[900], start='reused')
        calls = len(f.actor_calls)
        with self.assertRaises(m.Rejected):
            self.contract()
        self.assertEqual(len(f.actor_calls), calls)

    def test_no_readers_or_actors_called_by_constructor(self):
        fail = lambda *args, **kwargs: self.fail('constructor performed observation')
        r.Classifier(self.f.manifest, source_reader=fail, state_reader=fail,
                     image_reader=fail, actor_contract=fail, boundary=fail)


if __name__ == '__main__':
    unittest.main()
