"""Offline adapter tests; subprocess observations below are explicit doubles."""
import json
from dataclasses import replace
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import maintenance_fence as m
import operational_readers as r


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.manifest = dict(worker_units=['kan135-whatsapp.service', 'kan135-billing.service'],
                             idle_boundary=dict(job_units=['apt-daily.service']))
        self.reader = r.Readers(self.manifest, deadline=200, clock=lambda: 100)

    def test_kernel_locks_include_waiters(self):
        rows = r.lock_rows(b'21: FLOCK ADVISORY WRITE 42 08:01:1088876 0 EOF\n'
                           b'21: -> FLOCK ADVISORY WRITE 43 08:01:1088876 0 EOF\n')
        self.assertEqual([row['blocked'] for row in rows], [False, True])
        self.assertEqual(rows[0]['identity'], '8:1:1088876')
        self.assertEqual(rows[1]['pid'], 43)

    def test_only_a_finished_isolated_collection_can_trigger_one_full_resample(self):
        idle = r.x.IdleBoundary('boot', 1, (('/lock',()),), (('apt.service',''),), (), (), None, ())
        job = (('42','sysstat-collect.service'),)
        first = replace(idle, systemd_jobs=job)
        with patch.object(self.reader, '_idle_frame', return_value=first):
            self.assertIs(self.reader.idle(), first)
        self.reader.manifest.update(exercise_scope=r.x.EXERCISE_SCOPE, panel_source_kind='fixture',
                                    exclusive_window=True)
        with patch.object(self.reader, '_collection_finished') as proof, patch.object(self.reader, '_collection_job'):
            for unsafe in (replace(first, queued_shutdown=(1,)), replace(first, scheduled_shutdown='yes'),
                           replace(first, unclassified_updates=(1,)), replace(first, apt_locks=(('/lock',(1,)),)),
                           replace(first, unit_jobs=(('apt.service','1'),)),
                           replace(first, systemd_jobs=job+(('43','foreign.service'),))):
                with patch.object(self.reader, '_idle_frame', return_value=unsafe):
                    self.assertIs(self.reader.idle(), unsafe)
            proof.assert_not_called()
            with patch.object(self.reader, '_idle_frame', side_effect=[first,idle]):
                self.assertIs(self.reader.idle(), idle)
            proof.assert_called_once()
            for bad in (first, replace(idle, boot_id='other'), replace(idle, scheduled_shutdown='yes'),
                        replace(idle, systemd_jobs=(('44','foreign.service'),))):
                with patch.object(self.reader, '_idle_frame', side_effect=[first,bad]), self.assertRaises(m.Rejected):
                    self.reader.idle()

    def test_app_queue_accepts_only_start_jobs_with_canonical_ids(self):
        for unit in r.APP_UNITS:
            for state in ('waiting', 'running'):
                row = f'42 {unit} start {state}\n'.encode('ascii')
                self.assertEqual(self.reader._queue(row), (('42', unit),))
            for invalid in (b'stop running', b'restart waiting', b'start done'):
                with self.assertRaises(m.Rejected):
                    self.reader._queue(row.replace(b'start running', invalid))
            for invalid in (b'0', b'042'):
                with self.assertRaises(m.Rejected):
                    self.reader._queue(row.replace(b'42 ', invalid + b' '))

    def test_collection_queue_only_accepts_running_start_and_keeps_other_entries(self):
        raw = b'42 sysstat-collect.service start running\n'
        self.assertEqual(self.reader._queue(raw + b'43 foreign.service stop waiting\n'),
                         (('42','sysstat-collect.service'),('43','foreign.service')))
        for bad in (raw.replace(b'42', b'0'), raw.replace(b'start',b'stop'),
                    raw.replace(b'running',b'waiting'), raw + b'broken'):
            with self.assertRaises(m.Rejected):
                self.reader._queue(bad)

    def test_app_oneshot_completion_requires_matching_execution_and_timer(self):
        unit, timer = 'kan135-monitor.service', 'kan135-monitor.timer'
        boot, invocation = '12345678-1234-1234-1234-123456789abc', 'b'*32
        row = dict(Id=unit, Type='oneshot', LoadState='loaded', ActiveState='inactive',
                   SubState='dead', Result='success', MainPID='0', ControlPID='0', ExecMainPID='900',
                   Job='', ExecMainStatus='0', DropInPaths='', NeedDaemonReload='no', TriggeredBy=timer,
                   FragmentPath='/etc/systemd/system/'+unit, InvocationID=invocation,
                   ExecMainStartTimestampMonotonic='1000000', ExecMainExitTimestampMonotonic='1238713')
        # The journal received START 1439 us after ExecMainStart on the QA host.
        start = dict(JOB_ID='42', INVOCATION_ID=invocation, _BOOT_ID=boot.replace('-', ''),
                     __MONOTONIC_TIMESTAMP='1001439', __REALTIME_TIMESTAMP='3001439',
                     MESSAGE_ID='7d4958e842da4a758f6c1cdc7b36dcc5')
        done = dict(start, __MONOTONIC_TIMESTAMP='1242247', JOB_RESULT='done',
                    MESSAGE_ID='39f53479d3a045ac8e11786248231fbf')
        trigger = dict(unit=timer, activates=unit, last=3000000)

        def prove(state=row, end=done, source=trigger, second=row, sampled=1100000, pid=900):
            responses = [(json.dumps(start)+'\n'+json.dumps(end)).encode(), json.dumps([source]).encode()]
            with patch.object(self.reader, 'boundary'), patch.object(self.reader, '_show', side_effect=[state, second]), \
                    patch.object(r.subprocess, 'check_output', side_effect=responses), \
                    patch.object(r.time, 'monotonic_ns', return_value=1500000000):
                return self.reader.completed_app(unit, '42', pid, boot, sampled)

        self.assertIs(prove(), True)
        self.assertIs(prove(pid=None), True)
        for invalid in ('0', '1', '', '09', '-1'):
            bad = dict(row, ExecMainPID=invalid)
            with self.subTest(invalid=invalid), self.assertRaises(m.Rejected):
                prove(state=bad, second=bad, pid=None)
        with self.assertRaises(m.Rejected):
            prove(pid=None, end=dict(done, JOB_RESULT='canceled'))
        for bad in (dict(state=dict(row, ExecMainPID='901')), dict(state=dict(row, Result='failed')),
                    dict(end=dict(done, JOB_ID='43')), dict(end=dict(done, INVOCATION_ID='a'*32)),
                    dict(end=dict(done, _BOOT_ID='d'*32)), dict(end=dict(done, JOB_RESULT='failed')),
                    dict(source=dict(trigger, last=1)), dict(second=dict(row, Job='43')),
                    dict(sampled=1300000)):
            with self.subTest(case=bad), self.assertRaises(m.Rejected):
                prove(**bad)

    def prove_recover(self, *, pid=900, post_pid=901, sampled=1250000, state=None,
                      start=None, done=None, second=None):
        unit, timer = 'kan133-recover.service', 'kan133-recover.timer'
        boot, invocation = '12345678-1234-1234-1234-123456789abc', 'b'*32
        row = dict(Id=unit, Type='oneshot', LoadState='loaded', ActiveState='inactive',
                   SubState='dead', Result='success', MainPID='0', ControlPID='0', ExecMainPID='900',
                   Job='', ExecMainStatus='0', DropInPaths='', NeedDaemonReload='no', TriggeredBy=timer,
                   FragmentPath='/etc/systemd/system/'+unit, InvocationID=invocation,
                   ExecMainStartTimestampMonotonic='1000000', ExecMainExitTimestampMonotonic='1200000')
        properties = r.APP_COMPLETION_PROPERTIES
        if post_pid is not None:
            properties += ',ExecStartPost,InactiveEnterTimestampMonotonic'
            row.update(ExecStartPost=self.recover_post, InactiveEnterTimestampMonotonic='1300000')
        row.update(state or {})
        begin = dict(JOB_ID='42', INVOCATION_ID=invocation, _BOOT_ID=boot.replace('-', ''),
                     __MONOTONIC_TIMESTAMP='1001439', __REALTIME_TIMESTAMP='3001439',
                     MESSAGE_ID='7d4958e842da4a758f6c1cdc7b36dcc5')
        end = dict(begin, __MONOTONIC_TIMESTAMP='1400000', JOB_RESULT='done',
                   MESSAGE_ID='39f53479d3a045ac8e11786248231fbf')
        begin.update(start or {})
        end.update(done or {})

        def show(values):
            return '\n'.join(k+'='+v for k, v in values.items()).encode()

        responses = [show(row), (json.dumps(begin)+'\n'+json.dumps(end)).encode(),
                     json.dumps([dict(unit=timer, activates=unit, last=3000000)]).encode(),
                     show({**row, **(second or {})})]
        with patch.object(self.reader, 'boundary'), patch.object(r.time, 'monotonic_ns', return_value=1500000000), \
                patch.object(r.subprocess, 'check_output', side_effect=responses) as read:
            result = self.reader.completed_app(unit, '42', pid, boot, sampled, post_pid=post_pid)
        first, journal, timers, last = read.call_args_list
        self.assertEqual(first.args[0][4:], ['show', unit, '--property='+properties, '--all'])
        self.assertEqual(last, first)
        self.assertIn('UNIT='+unit, journal.args[0])
        self.assertEqual(timers.args[0][4:], ['list-timers', '--output=json', timer])
        return result

    recover_post = ('{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 /opt/clicaepede/kan133/restore-recover.py ; '
                    'ignore_errors=no ; start_time=[Wed 2026-05-20 12:00:00 -03] ; '
                    'stop_time=[Wed 2026-05-20 12:00:00 -03] ; pid=901 ; code=exited ; status=0 }')

    def test_recover_post_extends_completion_only_with_observed_post_pid(self):
        for pid in (900, None):
            self.assertIs(self.prove_recover(pid=pid), True)
        self.assertIs(self.prove_recover(sampled=1300000), True)
        self.assertIs(self.prove_recover(post_pid=None, sampled=1200000), True)
        with self.assertRaisesRegex(m.Rejected, 'app-completion-window'):
            self.prove_recover(post_pid=None)

    def test_recover_post_scope_rejects_before_spawn(self):
        boot = '12345678-1234-1234-1234-123456789abc'
        with patch.object(self.reader, 'boundary'), patch.object(r.subprocess, 'check_output') as read:
            for unit, pid in [('kan135-monitor.service', 901)] + [
                    ('kan133-recover.service', value) for value in (True, -1, 0, 1, '901', 4194305)]:
                with self.subTest(unit=unit, pid=pid), self.assertRaisesRegex(m.Rejected, 'app-completion-scope'):
                    self.reader.completed_app(unit, '42', 900, boot, 1250000, post_pid=pid)
            read.assert_not_called()

    def test_recover_post_requires_distinct_matching_pid_and_exact_successful_command(self):
        with self.assertRaisesRegex(m.Rejected, 'app-completion-state'):
            self.prove_recover(pid=902)
        with self.assertRaisesRegex(m.Rejected, 'app-completion-post'):
            self.prove_recover(post_pid=902)
        with self.assertRaisesRegex(m.Rejected, 'app-completion-post'):
            self.prove_recover(pid=None, state=dict(ExecMainPID='901'))
        for old, new in [('pid=901', 'pid=0901'), ('status=0', 'status=1'), ('code=exited', 'code=killed'),
                         ('ignore_errors=no', 'ignore_errors=yes'), ('restore-recover.py', 'backup.py'),
                         ('restore-recover.py', 'restore-recover.py --extra'), ('path=/usr', 'path=/tmp'),
                         ('start_time=[Wed', 'start_time=[Bad'), ('stop_time=[Wed', 'stop_time=[Bad'),
                         ('12:00:00', '24:00:00'), ('-03', 'UTC')]:
            with self.subTest(new=new), self.assertRaisesRegex(m.Rejected, 'app-completion-post'):
                self.prove_recover(state=dict(ExecStartPost=self.recover_post.replace(old, new)))

    def test_recover_post_binds_window_and_invocation_to_journal(self):
        for stamp in ('', '0', '01300000', '1199999', '1200000', '1400000', '1400001', '1500001'):
            with self.subTest(stamp=stamp), self.assertRaises(m.Rejected):
                self.prove_recover(state=dict(InactiveEnterTimestampMonotonic=stamp))
        for changes in (dict(sampled=1300001), dict(state=dict(ExecMainStatus='1')),
                        dict(state=dict(InvocationID='0'*32)), dict(state=dict(InvocationID='a'*32)),
                        dict(start=dict(__MONOTONIC_TIMESTAMP='1200001')),
                        dict(done=dict(__MONOTONIC_TIMESTAMP='1500001')),
                        dict(done=dict(INVOCATION_ID='a'*32)), dict(done=dict(JOB_RESULT='failed'))):
            with self.subTest(changes=changes), self.assertRaises(m.Rejected):
                self.prove_recover(**changes)

    def test_recover_post_second_show_must_match(self):
        for change in (dict(ExecStartPost=self.recover_post.replace('pid=901', 'pid=902')),
                       dict(InactiveEnterTimestampMonotonic='1300001'), dict(InvocationID='a'*32)):
            with self.subTest(change=change), self.assertRaisesRegex(m.Rejected, 'app-completion-drift'):
                self.prove_recover(second=change)

    def test_recover_source_requires_pinned_hash_even_for_stable_reads(self):
        path = '/opt/clicaepede/kan133/restore-recover.py'
        data = b'# fixture\n'
        self.reader.manifest['files'] = {path: dict(sha256=m.sha(data), modes=[0o644])}
        with patch.object(self.reader, 'boundary'), patch.object(r.unit_files, '_observe') as observe:
            observe.return_value = (data, 0, 0, 0o644)
            self.assertEqual(self.reader.source(path, 4096).data, data)
            observe.return_value = (data+b'# changed\n', 0, 0, 0o644)
            with self.assertRaisesRegex(m.Rejected, 'reader-source-drift'):
                self.reader.source(path, 4096)

    def test_collection_binds_same_job_invocation_boot_and_timer(self):
        start = dict(JOB_ID='42', INVOCATION_ID='a'*32, _BOOT_ID='b'*32,
                     MESSAGE_ID='7d4958e842da4a758f6c1cdc7b36dcc5',
                     __MONOTONIC_TIMESTAMP='80', __REALTIME_TIMESTAMP='2000000')
        done = dict(start, JOB_RESULT='done', MESSAGE_ID='39f53479d3a045ac8e11786248231fbf',
                    __MONOTONIC_TIMESTAMP='95')
        with patch.object(self.reader,'boundary'), patch.object(r.subprocess,'check_output') as read:
            def check(row, last=1900000):
                timer = dict(unit='sysstat-collect.timer', activates='sysstat-collect.service', last=last)
                read.side_effect = [(json.dumps(start)+'\n'+json.dumps(row)).encode(), json.dumps([timer]).encode()]
                self.reader._collection_job('42','b'*32,90)
            check(done)
            for field, value in [('JOB_ID','43'), ('INVOCATION_ID','c'*32), ('_BOOT_ID','d'*32),
                                 ('JOB_RESULT','failed'), ('__MONOTONIC_TIMESTAMP','85')]:
                with self.assertRaises(m.Rejected):
                    check(dict(done, **{field:value}))
            with self.assertRaises(m.Rejected):
                check(done, last=1)

    def test_collection_requires_recent_success_and_exact_unit(self):
        row = dict(Id='sysstat-collect.service', Type='oneshot', LoadState='loaded',
            ActiveState='inactive', SubState='dead', Result='success', Job='',
            MainPID='0', ControlPID='0', ExecMainStatus='0', DropInPaths='',
            NeedDaemonReload='no', TriggeredBy='sysstat-collect.timer',
            FragmentPath='/usr/lib/systemd/system/sysstat-collect.service', ExecMainExitTimestampMonotonic='90')
        with patch.object(self.reader,'boundary'), patch.object(r.time,'monotonic_ns',return_value=100000), \
                patch.object(r.subprocess,'check_output') as read:
            def encode(values):
                return '\n'.join(k+'='+v for k,v in values.items()).encode()
            read.return_value = encode(row)
            self.reader._collection_finished(80)
            for edit in (dict(Job='12'),dict(MainPID='1'),dict(Result='failed'),dict(DropInPaths='custom'),
                         dict(ExecMainExitTimestampMonotonic='79'),dict(ExecMainExitTimestampMonotonic='101')):
                read.return_value = encode(dict(row, **edit))
                with self.assertRaises(m.Rejected):
                    self.reader._collection_finished(80)

    def test_calendar_uses_absolute_microseconds_and_requires_complete_inventory(self):
        cutoff = (100 + r.x.REHEARSAL_SECONDS) * 1_000_000
        rows = [dict(unit=name+'.timer', activates=name+'.service', next=cutoff+1)
                for name in ('motd-news','fwupd-refresh','sysstat-summary','logrotate')]
        with patch.object(self.reader, 'boundary'), patch.object(r.time, 'time_ns', return_value=100_000_000_000), \
                patch.object(r.subprocess, 'check_output') as read:
            read.return_value = json.dumps(rows).encode()
            self.assertTrue(self.reader.check_calendar())
            self.assertIn('list-timers', read.call_args.args[0])
            for sample in (rows[:-1], rows[1:]+rows[1:2], [dict(rows[0], next=True)]+rows[1:],
                           [dict(rows[0], next=cutoff)]+rows[1:]):
                read.return_value = json.dumps(sample).encode()
                with self.assertRaises(m.Rejected):
                    self.reader.check_calendar()

    def test_empty_locks_is_not_parse_failure(self):
        self.assertEqual(r.lock_rows(b''), ())

    def test_ofd_unknown_pid_retained(self):
        row, = r.lock_rows(b'1: OFDLCK ADVISORY WRITE -1 00:ff:7 0 10\n')
        self.assertEqual(row['pid'], -1)

    def test_malformed_locks_reject(self):
        for value in (b'bad', b'1: FLOCK ADVISORY WRITE nope 08:01:7 0 EOF',
                      b'1: -> -> FLOCK ADVISORY WRITE 1 08:01:7 0 EOF'):
            with self.subTest(value=value), self.assertRaises((m.Rejected, ValueError)):
                r.lock_rows(value)

    def test_lock_output_bounded(self):
        with self.assertRaisesRegex(m.Rejected, 'locks-size'):
            r.lock_rows(b'x'*(2*1024*1024+1))

    def test_proc_reads_cannot_expand_without_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'fixture'
            path.write_bytes(b'12345')
            self.assertEqual(r.read_bounded(path, 5), b'12345')
            with self.assertRaisesRegex(m.Rejected, 'size-limit'):
                r.read_bounded(path, 4)

    def test_deadline_rejected_at_construction(self):
        with self.assertRaisesRegex(m.Rejected, 'readers-scope'):
            r.Readers({}, deadline=100, clock=lambda: 100)

    def test_long_deadline_requires_exclusive_no_cut_fixture(self):
        scope = dict(exercise_scope=r.x.EXERCISE_SCOPE, panel_source_kind='fixture',
                     exclusive_window=True)
        reader = r.Readers(scope, deadline=1880, clock=lambda: 100)
        self.assertEqual(reader.end, 1880)
        for change in (dict(exercise_scope='cutover'), dict(panel_source_kind='production'),
                       dict(exclusive_window=False), dict(exclusive_window=1)):
            with self.assertRaisesRegex(m.Rejected, 'readers-scope'):
                r.Readers({**scope, **change}, deadline=1001, clock=lambda: 100)
        with self.assertRaisesRegex(m.Rejected, 'readers-scope'):
            r.Readers(scope, deadline=1881, clock=lambda: 100)
        with patch.object(self.reader, 'boundary'), self.assertRaisesRegex(m.Rejected, 'supervisor-duration'):
            self.reader.supervisor(1800)

    def test_worker_unit_scope_fixed(self):
        with patch.object(self.reader, 'boundary', return_value=True):
            with self.assertRaisesRegex(m.Rejected, 'worker-scope'):
                self.reader.workers(('foreign.service',))

    def test_worker_returns_observed_rows_without_granting_authority(self):
        props = b'ActiveState=active\nSubState=running\nMainPID=17\nJob=23\nResult=success\nExecMainStatus=0\nNeedDaemonReload=no\n'
        with patch.object(self.reader, 'boundary', return_value=True), patch.object(
                r.subprocess, 'check_output', return_value=props) as command:
            rows = self.reader.workers(tuple(self.manifest['worker_units']))
            self.assertEqual(rows['kan135-whatsapp.service']['MainPID'], '17')
            self.assertEqual(rows['kan135-whatsapp.service']['Job'], '23')
            self.assertEqual(command.call_count, 2)
            for call in command.call_args_list:
                self.assertEqual(call.kwargs['timeout'], 5)
                self.assertEqual(call.args[0][4], 'show')

    def test_show_duplicate_and_incomplete_reject(self):
        for raw in (b'Job=\nJob=\n', b'', b'Foreign=x\n'):
            with patch.object(r.subprocess, 'check_output', return_value=raw):
                with self.assertRaises(m.Rejected):
                    self.reader._show('apt-daily.service', 'Job')

    def test_unit_jobs_one_fresh_query_per_frame(self):
        units = ['apt-daily.service', 'cron.service']
        self.reader.manifest['idle_boundary']['job_units'] = units
        with patch.object(r.subprocess, 'check_output', side_effect=[
                b'Id=apt-daily.service\nJob=\n\nId=cron.service\nJob=123\n',
                b'Id=apt-daily.service\nJob=0\n\nId=cron.service\nJob=\n']) as command:
            self.assertEqual(self.reader._unit_jobs(), ((units[0], ''), (units[1], '123')))
            self.assertEqual(self.reader._unit_jobs(), ((units[0], '0'), (units[1], '')))
            self.assertEqual(command.call_count, 2)
            self.assertEqual(command.call_args.args[0][4:], ['show', *units, '--property=Id,Job'])
            self.assertEqual(command.call_args.kwargs['timeout'], 5)

    def test_unit_jobs_rejects_incomplete_foreign_or_ambiguous_results(self):
        first = b'Id=apt-daily.service\nJob=\n'
        second = b'Id=cron.service\nJob=123\n'
        self.reader.manifest['idle_boundary']['job_units'] = ['apt-daily.service', 'cron.service']
        for raw in (first, second+b'\n'+first, first+b'\n'+first, first+b'\nId=other.service\nJob=',
                    first+b'\nId=cron.service\nJob=x', first+b'\n'+second+b'Job=1\n', b'x'*65537):
            with patch.object(r.subprocess, 'check_output', return_value=raw), self.assertRaises(m.Rejected):
                self.reader._unit_jobs()

    def test_unit_jobs_rejects_option_patterns_and_duplicates_before_spawn(self):
        for units in ([], ['--help.service'], ['*.timer'], ['cron.service']*2):
            self.reader.manifest['idle_boundary']['job_units'] = units
            with patch.object(r.subprocess, 'check_output') as command, self.assertRaises(m.Rejected):
                self.reader._unit_jobs()
            command.assert_not_called()

    def test_manifest_is_copied(self):
        self.manifest['worker_units'].append('foreign.service')
        self.assertNotIn('foreign.service', self.reader.manifest['worker_units'])

    def actor_fixture(self):
        self.reader.manifest.update(host_unit_pins=[['unit', 'a'*64]],
            host_source_pins=[['/source', 'b'*64]], shutdown_helper=dict(identity=dict(pid=716)))
        pins = r.h.HostPins('c'*64, (('unit', 'a'*64),), (('/source', 'b'*64),))
        rows = {name: dict(MainPID='42' if name == 'cron.service' else '0')
                for name in r.h.HOST_UNITS+r.h.HOST_JOBS}
        helper = r.h.Process(716, '100', ('/usr/bin/python3', 'unattended-upgrade-shutdown'),
                             '/usr/bin/python3.12 (deleted)', '/system.slice/unattended-upgrades.service')
        return pins, rows, helper

    def test_quiet_cron_listener_observation(self):
        pins, rows, helper = self.actor_fixture()
        cron = r.h.Process(42, '200', ('/usr/sbin/cron',), '/usr/sbin/cron', '/system.slice/cron.service')
        with patch.object(self.reader, 'boundary', return_value=True), patch.object(self.reader, 'helper'):
            self.assertTrue(self.reader.quiet_processes((helper, cron), rows, pins))

    def test_queued_prune_rejects_even_inside_sleep_shell(self):
        pins, rows, helper = self.actor_fixture()
        shell = r.h.Process(43, '200', ('/bin/sh', '-c', 'sleep 90; /usr/bin/docker image prune'),
                             '/bin/sh', '/system.slice/cron.service')
        with patch.object(self.reader, 'boundary', return_value=True), patch.object(self.reader, 'helper'):
            with self.assertRaisesRegex(m.Rejected, 'queued-prune'):
                self.reader.quiet_processes((helper, shell), rows, pins)

    def test_foreign_docker_client_rejects(self):
        pins, rows, helper = self.actor_fixture()
        client = r.h.Process(987654, '100', ('/usr/bin/docker', 'ps'), '/usr/bin/docker', '/user.slice')
        raw = b'987654 (docker) ' + (' '.join(['S', '1']+['0']*17+['100'])).encode()
        with patch.object(self.reader, 'boundary', return_value=True), patch.object(self.reader, 'helper'), patch.object(r, 'read_bounded', return_value=raw):
            with self.assertRaisesRegex(m.Rejected, 'foreign-client'):
                self.reader.quiet_processes((helper, client), rows, pins)

    def test_unclassified_application_command_outside_service_cgroup_rejects(self):
        pins, rows, helper = self.actor_fixture()
        for script in ('/opt/clicaepede/kan133/backup.py', '/opt/clicaepede/kan133/monitor.py',
                       '/opt/clicaepede/kan133/retention.py', '/opt/clicaepede/kan135/scheduler.py'):
            writer = r.h.Process(90, '200', ('/usr/bin/python3', script, 'backup'),
                                 '/usr/bin/python3', '/system.slice/foreign.service')
            with self.subTest(script=script), patch.object(self.reader, 'boundary', return_value=True), \
                    patch.object(self.reader, 'helper'):
                with self.assertRaisesRegex(m.Rejected, 'unclassified-application-writer'):
                    self.reader.actors((helper, writer), rows, pins)

    def test_external_restore_recover_rejects(self):
        pins, rows, helper = self.actor_fixture()
        writer = r.h.Process(90, '200', ('/usr/bin/python3', '/opt/clicaepede/kan133/restore-recover.py'),
                             '/usr/bin/python3', '/system.slice/foreign.service')
        with patch.object(self.reader, 'boundary'), patch.object(self.reader, 'helper'):
            for script in (writer.argv[1], './restore-recover.py', 'restore-recover.py'):
                proc = replace(writer, argv=(writer.argv[0], script))
                with self.assertRaisesRegex(m.Rejected, 'unclassified-application-writer'):
                    self.reader.actors((helper, proc), rows, pins)

    def test_shell_with_unclassified_application_command_also_rejects(self):
        pins, rows, helper = self.actor_fixture()
        writer = r.h.Process(90, '200', ('/bin/sh', '-c',
            'sleep 30; python3 /opt/clicaepede/kan133/backup.py backup'),
            '/bin/sh', '/system.slice/foreign.service')
        with patch.object(self.reader, 'boundary', return_value=True), patch.object(self.reader, 'helper'):
            with self.assertRaisesRegex(m.Rejected, 'unclassified-application-writer'):
                self.reader.actors((helper, writer), rows, pins)

    def test_freshly_classified_application_command_is_not_blocked_by_actor_filter(self):
        pins, rows, helper = self.actor_fixture()
        writer = r.h.Process(90, '200', ('/usr/bin/python3', '/opt/clicaepede/kan133/backup.py', 'backup'),
                             '/usr/bin/python3', '/system.slice/kan133-backup.service')
        with patch.object(self.reader, 'boundary', return_value=True), patch.object(self.reader, 'helper'):
            self.assertTrue(self.reader.actors((helper, writer), rows, pins, admitted=(writer,)))

    def test_admitted_cron_child_rejects(self):
        pins, rows, helper = self.actor_fixture()
        child = r.h.Process(43, '200', ('/usr/bin/sleep', '20'), '/usr/bin/sleep', '/system.slice/cron.service')
        with patch.object(self.reader, 'boundary', return_value=True), patch.object(self.reader, 'helper'):
            with self.assertRaisesRegex(m.Rejected, 'admitted-cron-job'):
                self.reader.quiet_processes((helper, child), rows, pins)

    @unittest.skipUnless(os.name == 'nt', 'Windows rejection contract')
    def test_windows_cannot_claim_linux_boundary(self):
        with self.assertRaisesRegex(m.Rejected, 'reader-boundary'):
            self.reader.boundary()


if __name__ == '__main__':
    unittest.main()
