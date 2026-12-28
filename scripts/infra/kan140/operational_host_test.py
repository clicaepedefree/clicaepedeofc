"""Offline contracts only: no host commands, SSH, writes outside this fixture."""
import copy
import io
from contextlib import contextmanager
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
import operational_host as h
import maintenance_fence as m


class Journal:
    def __init__(self, lock):
        self.value,self.history,self.lock = None,[],lock

    def read(self):
        return copy.deepcopy(self.value)

    def write(self, expected, value):
        assert self.lock.held()
        assert expected == self.value
        self.value = copy.deepcopy(value)
        self.history.append(copy.deepcopy(value))


class Lock:
    def __init__(self):
        self.active = True
        self.entries = 0

    def held(self):
        return self.active

    @contextmanager
    def acquire(self, timeout):
        assert timeout == 1 and not self.active
        self.active = True
        self.entries += 1
        try:
            yield
        finally:
            self.active = False


class Fixture:
    def __init__(self, cron=True):
        self.lock = Lock()
        self.journal = Journal(self.lock)
        self.pins = h.HostPins('a'*64, tuple((u,'b'*64) for u in h.HOST_UNITS+h.HOST_JOBS),
                              (('/etc/crontab','c'*64),))
        self.rows = {u: dict(ActiveState='inactive',SubState='dead',Job='',
                            NeedDaemonReload='no',Result='success',ExecMainStatus='0')
                     for u in h.HOST_UNITS+h.HOST_JOBS}
        for unit in h.HOST_UNITS:
            if unit != 'cron.service' or cron:
                self.rows[unit].update(ActiveState='active',
                                      SubState='waiting' if unit.endswith('.timer') else 'running')
        self.processes = ()
        self.calls = []
        self.now = 0
        self.sleeps = []
        self.policy = Mock(return_value=True)
        self.process_check = Mock(return_value=True)
        self.complete = Mock(return_value=True)
        self.proof = m.SuccessProof(m.Verification('1'*32,'2'*64,'revision','3'*64), 'completed')
        self.adapter = self.make()

    def inventory(self):
        return dict(units=self.pins.units, sources=self.pins.sources,
                    states=copy.deepcopy(self.rows), processes=self.processes)

    def run(self, action, unit):
        assert action in ('stop','start') and unit in h.HOST_UNITS
        assert self.lock.held() is (action == 'stop')
        assert self.journal.value[action+'_intent'] == unit
        self.calls.append((action,unit))
        self.rows[unit].update(ActiveState='active' if action == 'start' else 'inactive',
                              SubState=('waiting' if unit.endswith('.timer') else 'running')
                              if action == 'start' else 'dead')

    def sleep(self, duration):
        assert not self.lock.held()
        self.sleeps.append(duration)
        self.now += duration

    def make(self, **kwargs):
        return h.HostScheduling(self.journal,self.policy,approved_pins=self.pins,
                                inventory=self.inventory,runner=self.run,lock=self.lock,
                                process_contract=self.process_check,completion_check=self.complete,
                                clock=lambda:self.now,sleep=self.sleep,**kwargs)

    def commit(self):
        self.adapter.pause()
        self.adapter.commit(self.proof)
        self.lock.active = False


class SchedulingTests(unittest.TestCase):
    def timed_restore(self, cost, end):
        f = Fixture()
        f.adapter = f.make(rehearsal_deadline=end)
        f.commit()

        def charge(seconds):
            f.now += seconds
            return True

        # JsonJournal adds six policy checks per persisted checkpoint.
        write = f.journal.write
        def persist(expected, value):
            charge(6 * cost)
            write(expected, value)
        f.journal.write = persist
        f.policy.side_effect = lambda *_: charge(cost)
        f.complete.side_effect = lambda *_: charge(2)
        return f

    def test_rehearsal_slow_validations_finish_without_replaying_starts(self):
        for seconds in (1.5, 2, 3):
            f = self.timed_restore(seconds, 1780)
            f.adapter.restore()
            self.assertEqual(f.now, 72 * seconds + 20)
            self.assertEqual(f.journal.value['stage'], 'restored')
            self.assertEqual(f.calls[3:], [('start', u) for u in h.HOST_UNITS])

    def test_global_and_local_caps_survive_progress(self):
        for seconds, end, cap in ((2, 120, 120), (5, 1780, 300), (2, None, 120)):
            f = self.timed_restore(seconds, end)
            with self.assertRaises(m.Rejected):
                f.adapter.restore()
            self.assertGreaterEqual(f.now, cap)
            calls = f.calls.copy()
            with self.assertRaises(m.Rejected):
                f.adapter.restore()
            self.assertEqual(f.calls, calls)
            self.assertFalse(f.lock.held())

    def test_rehearsal_busy_polling_still_stops_after_120_seconds(self):
        f = self.timed_restore(0, 1780)
        f.rows['apt-daily.service'].update(ActiveState='active', SubState='running')
        with self.assertRaises(m.Rejected):
            f.adapter.restore()
        self.assertEqual(f.now, 120)
        self.assertFalse(any(a == 'start' for a, _ in f.calls))

    def test_rehearsal_deadline_must_be_finite_and_future(self):
        for end in (True, -1, 0, float('inf'), float('nan')):
            with self.assertRaises(m.Rejected):
                Fixture().make(rehearsal_deadline=end)

    def test_committed_updater_process_finishes_outside_lock(self):
        f = Fixture()
        f.commit()
        f.processes = (h.Process(40,'123',('/usr/bin/apt-get','update'),
                                 '/usr/bin/apt-get','/system.slice/apt-daily.service'),)
        def sleep(duration):
            f.sleep(duration)
            if f.now >= 7:
                f.processes = ()
        f.adapter.sleep = sleep
        f.adapter.restore()
        self.assertGreaterEqual(f.now,7)
        self.assertEqual(f.journal.value['stage'],'restored')
        self.assertTrue(f.process_check.called)

    def test_unclassified_postcommit_updater_is_not_polled_or_adopted(self):
        f = Fixture()
        f.commit()
        f.processes = (h.Process(40,'123',('/usr/bin/apt-get','update'),
                                 '/usr/bin/apt-get','/foreign.slice/unclassified'),)
        f.process_check.return_value = False
        with self.assertRaises(m.Rejected):
            f.adapter.restore()
        self.assertEqual(f.sleeps,[])
        self.assertFalse(any(action=='start' for action,_ in f.calls))

    def test_updater_process_before_commit_still_blocks_pause(self):
        f = Fixture()
        f.processes = (h.Process(40,'123',('/usr/bin/apt-get','update'),
                                 '/usr/bin/apt-get','/system.slice/apt-daily.service'),)
        with self.assertRaises(m.Rejected):
            f.adapter.pause()
        self.assertEqual(f.calls,[])

    def test_pause_commit_restore_preserves_original_and_intents(self):
        f = Fixture()
        original = copy.deepcopy(f.rows)
        f.commit()
        self.assertTrue(all(f.rows[u]['ActiveState'] == 'inactive' for u in h.HOST_UNITS))
        f.adapter.restore()
        self.assertEqual(f.rows,original)
        self.assertEqual(f.journal.value['stage'],'restored')
        self.assertEqual(f.journal.value['before'],original)
        self.assertEqual(f.lock.entries,7)
        self.assertFalse(f.lock.held())
        self.assertEqual(f.calls,[(a,u) for a in ('stop','start') for u in h.HOST_UNITS])
        self.assertTrue(all(call.args == (f.pins,) for call in f.policy.call_args_list))

    def test_cron_already_inactive_never_started_or_enabled(self):
        f = Fixture(cron=False)
        f.commit()
        f.adapter.restore()
        self.assertFalse(any(u == 'cron.service' for _,u in f.calls))
        self.assertEqual(f.rows['cron.service']['ActiveState'],'inactive')

    def test_unknown_stop_and_start_never_retry_even_after_effect(self):
        for action in ('stop','start'):
            with self.subTest(action=action):
                f = Fixture()
                if action == 'start':
                    f.commit()
                def ambiguous(verb,unit):
                    f.run(verb,unit)
                    raise TimeoutError('sensitive')
                f.adapter.runner = ambiguous
                method = f.adapter.pause if action == 'stop' else f.adapter.restore
                with self.assertRaisesRegex(m.Rejected,'^host-interrupted-manual-reconcile$'):
                    method()
                calls = copy.deepcopy(f.calls)
                self.assertEqual(f.journal.value['stage'],action+'-intent')
                with self.assertRaises(m.Rejected):
                    method()
                self.assertEqual(f.calls,calls)
                other = f.make()
                f.lock.active = True
                with self.assertRaises(m.Rejected):
                    other.pause()
                with self.assertRaises(m.Rejected):
                    other.restore()
                self.assertEqual(f.calls,calls)

    def test_busy_jobs_finish_outside_lock_and_full_120_second_deadline(self):
        for finish in (True,False):
            with self.subTest(finish=finish):
                f = Fixture()
                f.commit()
                f.rows['apt-daily.service'].update(ActiveState='active',SubState='running')
                def sleep(duration):
                    f.sleep(duration)
                    if finish and f.now >= 114:
                        f.rows['apt-daily.service'].update(ActiveState='inactive',SubState='dead')
                f.adapter.sleep = sleep
                if finish:
                    f.adapter.restore()
                    self.assertGreaterEqual(f.now,114)
                    self.assertEqual(f.journal.value['stage'],'restored')
                else:
                    with self.assertRaises(m.Rejected):
                        f.adapter.restore()
                    self.assertEqual(f.now,120)
                    self.assertFalse(any(a == 'start' for a,_ in f.calls))
                self.assertTrue(f.sleeps)

    def test_active_unattended_helper_requires_actual_process_contract(self):
        f = Fixture()
        f.rows['unattended-upgrades.service'].update(ActiveState='active',SubState='running')
        p = h.Process(30,'123',('/usr/bin/python3','/usr/share/unattended-upgrades/unattended-upgrade-shutdown'),
                      '/usr/bin/python3','/system.slice/unattended-upgrades.service')
        f.processes = (p,)
        f.process_check.return_value = False
        with self.assertRaises(m.Rejected):
            f.adapter.pause()
        self.assertEqual(f.calls,[])
        self.assertEqual(f.process_check.call_args.args[0],(p,))

    def test_process_contract_can_prove_pinned_shutdown_helper_idle(self):
        f = Fixture()
        f.rows['unattended-upgrades.service'].update(ActiveState='active',SubState='running')
        f.processes = (h.Process(30,'123',('/usr/bin/python3','shutdown-helper'),
                                '/usr/bin/python3','/system.slice/unattended-upgrades.service'),)
        f.process_check.side_effect = lambda ps,states,pins: (ps == f.processes and
                                    states['unattended-upgrades.service']['Result'] == 'success'
                                    and pins == f.pins)
        f.commit()
        f.adapter.restore()
        self.assertEqual(f.journal.value['stage'],'restored')

    def test_no_start_without_room_for_the_command(self):
        f = self.timed_restore(0, 9)
        with self.assertRaises(m.Rejected):
            f.adapter.restore()
        self.assertEqual(f.now, 4)
        self.assertFalse(any(a == 'start' for a, _ in f.calls))

    def test_no_start_after_slow_callback_exhausts_deadline(self):
        f = Fixture()
        f.commit()
        def complete(proof,pins):
            if not f.lock.held():
                f.now = 120
            return True
        f.complete.side_effect = complete
        with self.assertRaises(m.Rejected):
            f.adapter.restore()
        self.assertEqual(f.journal.value['stage'],'start-intent')
        self.assertFalse(any(a == 'start' for a,_ in f.calls))

    def test_pending_persistent_job_after_start_waits_without_lock(self):
        f = Fixture()
        f.commit()
        def run(action,unit):
            f.run(action,unit)
            f.rows['apt-daily.service']['Job'] = '24'
        def sleep(duration):
            f.sleep(duration)
            f.rows['apt-daily.service']['Job'] = ''
        f.adapter.runner,f.adapter.sleep = run,sleep
        f.adapter.restore()
        self.assertEqual(len(f.sleeps),3)

    def test_preexisting_and_later_admitted_sleep_prune_fail_closed(self):
        for later in (False,True):
            f = Fixture()
            if later:
                f.adapter.pause()
            f.processes = (h.Process(42,'123',('/bin/sh','-c','sleep 99; docker system prune -af'),
                                    '/usr/bin/dash','/system.slice/cron.service'),)
            previous = copy.deepcopy(f.calls)
            with self.assertRaises(m.Rejected):
                f.adapter.verify_paused() if later else f.adapter.pause()
            self.assertEqual(f.calls,previous)

    def test_process_inventory_failure_is_not_retried(self):
        f = Fixture()
        f.adapter.inventory = Mock(side_effect=PermissionError('secret'))
        for _ in range(2):
            with self.assertRaises(m.Rejected):
                f.adapter.pause()
        self.assertEqual(f.adapter.inventory.call_count,1)

    def test_missing_completion_lock_release_or_pins_blocks(self):
        for reason in ('completion','lock','pin','policy'):
            f = Fixture()
            f.adapter.pause()
            if reason == 'completion':
                f.complete.return_value = False
                fn = lambda:f.adapter.commit(f.proof)
            else:
                f.adapter.commit(f.proof)
                if reason != 'lock':
                    f.lock.active = False
                if reason == 'pin':
                    f.adapter.inventory = lambda:dict(f.inventory(),sources=(('/etc/crontab','d'*64),))
                if reason == 'policy':
                    f.policy.return_value = False
                fn = f.adapter.restore
            with self.subTest(reason=reason), self.assertRaises(m.Rejected):
                fn()
            self.assertFalse(any(a == 'start' for a,_ in f.calls))

    def test_policy_lost_after_intent_blocks_command(self):
        f = Fixture()
        f.policy.side_effect = lambda pins: f.journal.value is None or f.journal.value['stage'] != 'stop-intent'
        with self.assertRaises(m.Rejected):
            f.adapter.pause()
        self.assertEqual(f.journal.value['stage'],'stop-intent')
        self.assertEqual(f.calls,[])

    def test_journal_drift_is_not_adopted(self):
        f = Fixture()
        f.adapter.pause()
        f.journal.value['stage'] = 'foreign'
        with self.assertRaises(m.Rejected):
            f.adapter.verify_paused()
        self.assertEqual(f.journal.value['stage'],'foreign')

    def test_unknown_inspection_state_is_not_pollable(self):
        for mutation in (dict(Job=None),dict(NeedDaemonReload='yes'),
                         dict(ActiveState='failed',SubState='failed')):
            f = Fixture()
            f.commit()
            f.rows['apt-daily.service'].update(mutation)
            with self.assertRaises(m.Rejected):
                f.adapter.restore()
            self.assertEqual(f.sleeps,[])


class GuardTests(unittest.TestCase):
    def test_exact_get_allowlist_and_no_qr_or_other_write_bypass(self):
        owner = '1'*32
        doc = json.loads(h.evo_guard(owner))['http']
        expected = 'Host(`evolution-staging.clicaepede.com.br`) && !(Method(`GET`) && (' + \
                   ' || '.join('Path(`'+p+'`)' for p in h.READS) + '))'
        for router in doc['routers'].values():
            self.assertEqual(router['rule'],expected)
            self.assertEqual(router['service'],'noop@internal')
            self.assertEqual(router['priority'],m.PRIORITY)
        self.assertEqual(set(h.READS),{'/','/instance/fetchInstances',
                         '/instance/connectionState/clica-store-9-wa-1',
                         '/webhook/find/clica-store-9-wa-1','/settings/find/clica-store-9-wa-1'})
        for method in ('POST','PUT','DELETE','PATCH','HEAD','OPTIONS'):
            for path in h.READS:
                self.assertFalse(method == 'GET' and path in h.READS)
        for path in ('/instance/connect/clica-store-9-wa-1','/instance/create',
                     '/instance/logout/clica-store-9-wa-1','/instance/fetchInstances/','/qrcode'):
            self.assertNotIn(path,h.READS)
        self.assertEqual(doc['middlewares']['kan140-evolution-maintenance-owner']
                         ['headers']['customResponseHeaders'],{m.HEADER:owner})

    def test_only_fixed_guard_path(self):
        obj = object.__new__(h.EvolutionGuardStore)
        self.assertEqual(str(obj._path(h.EVO_GUARD)),h.EVO_GUARD)
        for path in (m.GUARD,m.JOURNAL,'/tmp/guard.yaml'):
            with self.assertRaises(m.Rejected):
                obj._path(path)


class MonitorChildTests(unittest.TestCase):
    status = b'Name:\tdocker\nUid:\t0\t0\t0\t0\n'
    binary = b'synthetic docker executable'

    def capture(self, *, status=status, parent=900, systemd_root=False):
        path = Path('/proc/902')
        group = '0::/system.slice/kan133-monitor.service\n'
        image = io.BytesIO(self.binary)
        image.fileno = Mock(return_value=42)
        info = SimpleNamespace(st_mode=0o100755, st_size=len(self.binary), st_uid=0,
                               st_gid=0, st_dev=1, st_ino=123, st_ctime_ns=456)
        files = {'status': status, 'cmdline': b'docker\0service\0ls\0',
                 'cgroup': group.encode(), 'stat': f'902 (docker) R {parent} 0'.encode()}
        with patch.object(Path, 'open', autospec=True, return_value=image) as opened, \
                patch.object(Path, 'stat', return_value=info), \
                patch.object(h.os, 'fstat', return_value=info):
            before = b'902 (docker) S 1 0' if systemd_root else b'902 (docker) S 900 0'
            result = h._monitor_child(path, files.__getitem__, before,
                                      ('docker', 'service', 'ls'), group, systemd_root=systemd_root)
        opened.assert_called_once_with(path / 'exe', 'rb')
        self.assertTrue(image.closed)
        return result

    def test_captures_second_stat_parent_and_binary_digest(self):
        self.assertEqual(self.capture(), (b'902 (docker) R 900 0', (900, m.sha(self.binary))))

    def test_recovery_requires_systemd_parent_and_root_identity(self):
        self.assertEqual(self.capture(parent=1, systemd_root=True)[1], (1, m.sha(self.binary)))
        with self.assertRaises(m.Rejected):
            self.capture(parent=900, systemd_root=True)
        with self.assertRaises(m.Rejected):
            self.capture(parent=1, systemd_root=True, status=b'Uid: 0 1000 0 0')

    def test_each_uid_must_be_root(self):
        for index in range(4):
            with self.subTest(index=index):
                uids = [b'0'] * 4
                uids[index] = b'1000'
                with self.assertRaisesRegex(m.Rejected, '^monitor-child-uid$'):
                    self.capture(status=b'Uid:\t' + b'\t'.join(uids))

    def test_invalid_status_rejected(self):
        for status in (b'', b'Gid: 0 0 0 0', b'Uid: 0 0 0', b'Uid: 0 0 x 0',
                       b'Uid: 0 0 0 0 0', self.status * 2):
            with self.subTest(status=status), self.assertRaisesRegex(m.Rejected, '^monitor-child-uid$'):
                self.capture(status=status)

    def test_parent_changed_between_stat_reads(self):
        with self.assertRaisesRegex(m.Rejected, '^monitor-child-parent$'):
            self.capture(parent=901)


class BoundaryTests(unittest.TestCase):
    def test_lock_acquisition_epoch_changes_only_after_owned_acquisition(self):
        runtime = SimpleNamespace(_lock_depth=0)
        @contextmanager
        def locked(root):
            runtime._lock_depth = 1
            try:
                yield
            finally:
                runtime._lock_depth = 0
        backup = SimpleNamespace(ROOT=Path('/var/lib/clicaepede/kan133'), locked=locked)
        lock = h.SharedLock(backup, runtime, ownership_check=lambda:runtime._lock_depth == 1)
        self.assertEqual(lock.acquisition_id, 0)
        for epoch in (1, 2):
            with lock.acquire(timeout=1):
                self.assertEqual(lock.acquisition_id, epoch)
                with self.assertRaisesRegex(m.Rejected, 'lock-policy'):
                    with lock.acquire(timeout=1):
                        self.fail('Nested acquisition')
            self.assertEqual(lock.acquisition_id, epoch)
            self.assertFalse(lock.held())

    def test_failed_lock_acquisition_does_not_create_an_epoch(self):
        runtime = SimpleNamespace(_lock_depth=0)
        @contextmanager
        def failed(root):
            raise RuntimeError('fixture lock unavailable before acquisition')
            yield
        backup = SimpleNamespace(ROOT=Path('/var/lib/clicaepede/kan133'), locked=failed)
        lock = h.SharedLock(backup, runtime, ownership_check=lambda:False)
        with self.assertRaises(RuntimeError):
            with lock.acquire(timeout=1):
                self.fail('Unavailable lock')
        self.assertEqual(lock.acquisition_id, 0)

    def test_real_proc_reader_preserves_sleeping_shell_and_rejects_pid_reuse(self):
        def stat(start):
            return b'42 (sh) S ' + b' '.join([b'0']*18+[str(start).encode()])
        for reuse in (False,True):
            stats = iter((stat(100),stat(200 if reuse else 100)))
            def opened(path,*args,**kwargs):
                data = {'cmdline':b'/bin/sh\0-c\0sleep 99; docker system prune -af\0',
                        'cgroup':b'0::/system.slice/cron.service\n'}
                return io.BytesIO(next(stats) if path.name == 'stat' else data[path.name])
            entries = Mock()
            entries.__enter__ = Mock(return_value=iter([SimpleNamespace(name='42')]))
            entries.__exit__ = Mock(return_value=False)
            with patch.object(h.sys,'platform','linux'), \
                    patch.object(h.os,'geteuid',return_value=0,create=True), \
                    patch.object(h.os,'scandir',return_value=entries), \
                    patch.object(Path,'open',opened), \
                    patch.object(h.os,'readlink',return_value='/usr/bin/dash'):
                if reuse:
                    with self.assertRaisesRegex(m.Rejected,'host-process-reused'):
                        h.read_processes()
                else:
                    ps = h.read_processes()
                    self.assertEqual(ps[0].start,'100')
                    self.assertIn('sleep 99; docker system prune -af',ps[0].argv)

    def test_proc_inventory_restarts_only_on_confirmed_exit(self):
        @contextmanager
        def scan(*args):
            yield (SimpleNamespace(name=pid) for pid in next(scans))

        def opened(path, *args):
            if path.parent.name == '42':
                if failure == 'exe' and path.name == 'cmdline':
                    return io.BytesIO(b'/bin/sh\0')
                if path.name == failure:
                    raise error
                if failure == 'second-stat' and path.name == 'stat' and next(stat_reads) == 2:
                    raise FileNotFoundError
            return io.BytesIO(b'42 (sh) S ' + b'0 ' * 19 if path.name == 'stat' else b'')

        for failure, error, absent, second, expected in (
                ('stat', FileNotFoundError, True, ['43'], None),
                ('stat', FileNotFoundError, False, [], FileNotFoundError),
                ('stat', FileNotFoundError, PermissionError, [], PermissionError),
                ('second-stat', FileNotFoundError, True, ['43'], None),
                ('second-stat', FileNotFoundError, False, [], FileNotFoundError),
                ('exe', FileNotFoundError, True, ['43'], None),
                ('exe', FileNotFoundError, False, [], FileNotFoundError),
                ('exe', ProcessLookupError, True, ['43'], None),
                ('exe', ProcessLookupError, False, [], ProcessLookupError),
                ('exe', PermissionError, True, [], PermissionError),
                ('exe', FileNotFoundError, PermissionError, [], PermissionError),
                ('cgroup', ProcessLookupError, True, ['43'], None),
                ('cgroup', ProcessLookupError, False, [], ProcessLookupError),
                ('stat', PermissionError, True, [], PermissionError),
                ('cmdline', FileNotFoundError, True, ['43'], None),
                ('cmdline', FileNotFoundError, False, [], FileNotFoundError)):
            scans = iter((['41', '42'], second))
            stat_reads = iter((1, 2))
            probe_error = FileNotFoundError if absent is True else absent or None
            with self.subTest(failure=failure, error=error, absent=absent), \
                    patch.object(h.os, 'readlink', side_effect=error), \
                    patch.object(h.sys, 'platform', 'linux'), \
                    patch.object(h.os, 'geteuid', return_value=0, create=True), \
                    patch.object(h.os, 'scandir', side_effect=scan) as inventory, \
                    patch.object(Path, 'open', opened), \
                    patch.object(Path, 'lstat', side_effect=probe_error):
                if expected:
                    with self.assertRaises(expected):
                        h.read_processes()
                else:
                    self.assertEqual([p.pid for p in h.read_processes()], [43])
                self.assertEqual(inventory.call_count, 2 if second else 1)

    def test_proc_consecutive_exits_require_a_complete_bounded_scan(self):
        with patch.object(h.sys, 'platform', 'linux'), \
                patch.object(h.os, 'geteuid', return_value=0, create=True), \
                patch.object(h, '_read_process_snapshot', side_effect=[None, None, ('fresh',)]) as scan:
            self.assertEqual(h.read_processes(), ('fresh',))
            self.assertEqual(scan.call_count, 3)
            scan.reset_mock(side_effect=True)
            scan.return_value = None
            with self.assertRaisesRegex(m.Rejected, 'host-process-unstable'):
                h.read_processes()
            self.assertEqual(scan.call_count, 8)

    def test_proc_rescan_shares_original_deadline(self):
        with patch.object(h.sys, 'platform', 'linux'), \
                patch.object(h.os, 'geteuid', return_value=0, create=True), \
                patch.object(h.time, 'monotonic', side_effect=[10, 14, 15]), \
                patch.object(h, '_read_process_snapshot', side_effect=[None, ()]) as scan:
            with self.assertRaisesRegex(m.Rejected, 'host-process-timeout'):
                h.read_processes()
            self.assertEqual([c.args for c in scan.call_args_list], [(15,), (15,)])

    def test_shared_lock_depth_is_not_ownership(self):
        runtime = SimpleNamespace(_lock_depth=1)
        lock = h.SharedLock(SimpleNamespace(ROOT=Path('/var/lib/clicaepede/kan133')),
                            runtime,ownership_check=lambda:False)
        with self.assertRaises(m.Rejected):
            lock.held()
        runtime._lock_depth = 0
        self.assertFalse(lock.held())

    def test_transport_rejects_arbitrary_effects_before_spawn(self):
        with patch.object(h.sys,'platform','linux'), patch.object(h.os,'geteuid',return_value=0,create=True), \
                patch.object(h.subprocess,'Popen') as spawn:
            for action,unit in (('enable','cron.service'),('disable','cron.service'),
                                ('stop','unattended-upgrades.service'),('restart','cron.service'),
                                ('start','foreign.timer')):
                with self.assertRaises(m.Rejected):
                    h.FixedHostRunner()(action,unit)
            spawn.assert_not_called()

    def test_journal_revision_cas_and_unknown_write_poison(self):
        obj = object.__new__(h.JsonJournal)
        entry = m.Entry(b'{"stage":"planned"}','one',0,0,0o600)
        obj.entry,obj.observed,obj.failed = entry,True,False
        obj.path = h.HOST_JOURNAL
        obj.runtime = SimpleNamespace(json_object=json.loads)
        obj.lock = SimpleNamespace(held=lambda:True)
        obj.check = lambda:True
        obj.backup = SimpleNamespace(atomic_json=Mock())
        obj.files = SimpleNamespace(read=Mock(return_value=m.Entry(entry.data,'two',0,0,0o600)))
        with self.assertRaises(m.Rejected):
            obj.write({'stage':'planned'},{'stage':'next'})
        obj.backup.atomic_json.assert_not_called()
        self.assertTrue(obj.failed)
        with self.assertRaises(m.Rejected):
            obj.write({'stage':'planned'},{'stage':'next'})

    def test_ambiguous_journal_publication_is_never_retried(self):
        obj = object.__new__(h.JsonJournal)
        obj.entry,obj.observed,obj.failed = None,True,False
        obj.path = h.HOST_JOURNAL
        obj.lock = SimpleNamespace(held=lambda:True)
        obj.check = lambda:True
        @contextmanager
        def parent(path):
            yield 42
        obj.files = SimpleNamespace(read=lambda path:None,_parent=parent)
        obj.backup = SimpleNamespace(atomic_json=Mock(side_effect=OSError('fsync ambiguous')))
        with self.assertRaises(OSError):
            obj.write(None,{'stage':'stop-intent'})
        with self.assertRaises(m.Rejected):
            obj.write(None,{'stage':'stop-intent'})
        self.assertEqual(obj.backup.atomic_json.call_count,1)
        self.assertTrue(obj.failed)

    def test_inventory_observes_pins_but_does_not_approve_them(self):
        rows = {u:dict(Id=u,Names=u,LoadState='loaded',NeedDaemonReload='no',
                       UnitFileState='enabled',FragmentPath='/usr/lib/systemd/system/'+u,
                       DropInPaths='') for u in h.HOST_UNITS+h.HOST_JOBS}
        files = lambda path,limit:h.timers.TrustedFile(b'source',mode=0o644)
        reader = h.HostInventory(lambda action,u:rows[u],files,('/etc/crontab',),processes=lambda:())
        first = reader()
        self.assertNotIn('approved',first)
        self.assertEqual(first['sources'],(('/etc/crontab',m.sha(b'source')),))
        rows['cron.service']['UnitFileState'] = 'disabled'
        self.assertNotEqual(first['units'],reader()['units'])

    def test_journal_and_source_metadata_fail_closed(self):
        journal = object.__new__(h._JournalFiles)
        info = SimpleNamespace(st_mode=0o100600,st_uid=0,st_gid=0,st_nlink=1,st_size=32)
        journal._metadata(info,h.HOST_JOURNAL)
        for field,value in (('st_mode',0o100644),('st_mode',0o120600),('st_uid',1),
                            ('st_nlink',2),('st_size',m.LIMIT+1)):
            with self.subTest(field=field,value=value), self.assertRaises(m.Rejected):
                journal._metadata(SimpleNamespace(**(vars(info)|{field:value})),h.HOST_JOURNAL)

    def test_approved_pins_must_be_explicit_and_well_formed(self):
        f = Fixture()
        for pins in (None,h.HostPins('a'*64,((),),f.pins.sources),
                     h.HostPins('a'*64,f.pins.units,(('/etc/../crontab','b'*64),))):
            with self.assertRaises(m.Rejected):
                h.HostScheduling(f.journal,f.policy,approved_pins=pins,inventory=f.inventory,
                                 runner=f.run,lock=f.lock,process_contract=f.process_check,
                                 completion_check=f.complete)


if __name__ == '__main__':
    unittest.main()
