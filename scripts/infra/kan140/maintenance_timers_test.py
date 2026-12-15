"""Mock-only adapter tests: never execute systemctl or inspect host units/files."""

from dataclasses import replace
import subprocess
import types
import unittest
from unittest.mock import MagicMock, patch

import maintenance_timers as m


class Host:
    def __init__(self):
        self.rows = {}
        self.files = {}
        self.commands = []
        self.inspections = []
        self.file_reads = []
        self.exclusion = True
        self.gates = 0
        self.command_effect = None
        for unit in m.UNITS:
            timer = unit.endswith('.timer')
            active = timer and unit != m.WHATSAPP
            path = '/etc/systemd/system/' + unit
            self.rows[unit] = dict(
                Id=unit, Names=unit, LoadState='loaded',
                ActiveState='active' if active else 'inactive',
                SubState='waiting' if active else 'dead',
                UnitFileState='enabled' if active else 'disabled',
                FragmentPath=path, DropInPaths='',
                Triggers=unit[:-6] + '.service' if timer else '', Job='0',
                NeedDaemonReload='no', Result='success', ExecMainStatus='0')
            self.files[path] = m.TrustedFile(('[Unit]\nDescription=' + unit).encode())
        self.files[m.CONFIGS[0]] = m.TrustedFile(b'{"telegram": "private"}', mode=0o600)
        self.files[m.CONFIGS[1]] = m.TrustedFile(b'{"whatsapp_enabled": false}', mode=0o600)
        self.reader = m.ProductionRead(self.show, self.file)
        # Fixture simulates an independently approved inventory, not adapter TOFU.
        self.approved = tuple((s.name, s.pin) for s in self.reader.read().states)
        self.inspections.clear()
        self.file_reads.clear()
        self.adapter = m.SystemdTimers(self.reader, self.command, self.approved, self.gate)

    def gate(self):
        self.gates += 1
        return self.exclusion

    def file(self, path, limit):
        self.file_reads.append((path, limit))
        return self.files[path]

    def show(self, action, unit):
        assert action == 'show'
        self.inspections.append(unit)
        return ''.join(k + '=' + v + '\n' for k, v in self.rows[unit].items()).encode()

    def command(self, action, unit):
        self.commands.append((action, unit))
        if self.command_effect:
            return self.command_effect(action, unit)
        self.set_active(unit, action == 'start')

    def set_active(self, unit, active):
        self.rows[unit]['ActiveState'] = 'active' if active else 'inactive'
        self.rows[unit]['SubState'] = 'waiting' if active else 'dead'


class TimerTests(unittest.TestCase):
    def test_all_six_quiesce_verify_and_resume_only_originally_active(self):
        h = Host()
        h.set_active(m.ALLOWED_TIMERS[1], False)
        original = h.adapter.snapshot()
        self.assertEqual(tuple(s.name for s in original.states), m.ALLOWED_TIMERS)
        for state in original.states:
            h.adapter.quiesce(state)
        stopped = tuple(replace(s, active=False) for s in original.states)
        self.assertEqual(h.adapter.verify(stopped).states, stopped)
        for old, state in zip(original.states, stopped):
            if old.active:
                h.adapter.resume(state)
        self.assertEqual(h.adapter.verify(original.states), original)
        active = [s.name for s in original.states if s.active]
        self.assertEqual(h.commands, [('stop', n) for n in active] +
                         [('start', n) for n in active])
        self.assertTrue(all(n not in (m.WHATSAPP, m.PAIRS[-1][1])
                            for _, n in h.commands))
        self.assertGreater(h.gates, len(h.commands) * 2)

    def test_disabled_active_allowed_timer_remains_disabled(self):
        h = Host()
        h.rows[m.ALLOWED_TIMERS[0]]['UnitFileState'] = 'disabled'
        approved = tuple((s.name, s.pin) for s in h.reader.read().states)
        a = m.SystemdTimers(h.reader, h.command, approved, h.gate)
        original = a.snapshot().states[0]
        a.quiesce(original)
        a.resume(replace(original, active=False))
        self.assertEqual(h.rows[original.name]['UnitFileState'], 'disabled')
        self.assertEqual(h.commands, [('stop', original.name), ('start', original.name)])

    def test_rejects_bad_external_gate_without_any_inspection_or_mutation(self):
        for value in (False, None, 1, 'true'):
            with self.subTest(value=value):
                h = Host()
                h.exclusion = value
                with self.assertRaises(m.Rejected):
                    h.adapter.snapshot()
                self.assertEqual(h.inspections, [])
                self.assertEqual(h.commands, [])

    def test_gate_must_be_fresh_immediately_before_mutation(self):
        h = Host()
        state = h.adapter.snapshot().states[0]
        checks = iter((True, True, False))
        h.adapter.exclusive = lambda: next(checks)
        with self.assertRaises(m.Rejected):
            h.adapter.quiesce(state)
        self.assertEqual(h.commands, [])

    def test_preexisting_busy_failed_or_queued_work_never_drained(self):
        changes = (
            ('ActiveState', 'activating'), ('ActiveState', 'active'),
            ('ActiveState', 'failed'), ('SubState', 'auto-restart'),
            ('Job', '73 kan133-backup.service start'), ('Result', 'exit-code'),
            ('ExecMainStatus', '1'), ('NeedDaemonReload', 'yes'))
        for key, value in changes:
            with self.subTest(key=key, value=value):
                h = Host()
                h.rows[m.PAIRS[0][1]][key] = value
                with self.assertRaises(m.Rejected):
                    h.adapter.snapshot()
                self.assertEqual(h.commands, [])

    def test_every_service_including_retention_and_whatsapp_is_checked(self):
        for _, service in m.PAIRS:
            with self.subTest(service=service):
                h = Host()
                h.rows[service]['Job'] = '9'
                with self.assertRaises(m.Rejected):
                    h.adapter.snapshot()
                self.assertEqual(h.commands, [])

    def test_static_and_unit_drift_refuse_before_command(self):
        mutations = [
            lambda h: h.rows[m.ALLOWED_TIMERS[0]].update(UnitFileState='disabled'),
            lambda h: h.rows[m.PAIRS[0][1]].update(UnitFileState='enabled'),
            lambda h: h.rows[m.ALLOWED_TIMERS[1]].update(Job='42'),
            lambda h: h.rows[m.ALLOWED_TIMERS[1]].update(Triggers='unapproved.service'),
            lambda h: h.files.update({m.CONFIGS[0]: m.TrustedFile(b'{"changed":1}', mode=0o600)}),
            lambda h: h.files.update({m.CONFIGS[1]: m.TrustedFile(
                b'{"whatsapp_enabled":false,"changed":1}', mode=0o600)}),
        ]
        for unit in m.UNITS:
            path = '/etc/systemd/system/' + unit
            mutations.append(lambda h, p=path: h.files.update({p: m.TrustedFile(b'changed')}))
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                h = Host()
                state = h.adapter.snapshot().states[0]
                mutate(h)
                with self.assertRaises(m.Rejected):
                    h.adapter.quiesce(state)
                self.assertEqual(h.commands, [])

    def test_dropin_is_pinned_and_drift_blocks(self):
        h = Host()
        service = m.PAIRS[0][1]
        path = '/etc/systemd/system/' + service + '.d/override.conf'
        h.rows[service]['DropInPaths'] = path
        h.files[path] = m.TrustedFile(b'[Service]\nNice=10')
        approved = tuple((s.name, s.pin) for s in h.reader.read().states)
        a = m.SystemdTimers(h.reader, h.command, approved, h.gate)
        state = a.snapshot().states[0]
        h.files[path] = m.TrustedFile(b'[Service]\nNice=11')
        with self.assertRaises(m.Rejected):
            a.quiesce(state)
        self.assertEqual(h.commands, [])

    def test_whatsapp_timer_disabled_inactive_and_worker_false_always(self):
        for phase in ('snapshot', 'quiesce', 'resume', 'verify'):
            for change in ('enabled', 'active', 'worker', 'missing', 'integer', 'duplicate'):
                with self.subTest(phase=phase, change=change):
                    h = Host()
                    if phase != 'snapshot':
                        state = h.adapter.snapshot().states[0]
                        if phase == 'resume':
                            h.adapter.quiesce(state)
                            state = replace(state, active=False)
                    h.commands.clear()
                    if change == 'enabled':
                        h.rows[m.WHATSAPP]['UnitFileState'] = 'enabled'
                    elif change == 'active':
                        h.set_active(m.WHATSAPP, True)
                    else:
                        data = {'worker': b'{"whatsapp_enabled":true}', 'missing': b'{}',
                                'integer': b'{"whatsapp_enabled":0}',
                                'duplicate': b'{"whatsapp_enabled":true,"whatsapp_enabled":false}'}[change]
                        h.files[m.CONFIGS[1]] = m.TrustedFile(data, mode=0o600)
                    with self.assertRaises(m.Rejected):
                        if phase == 'snapshot':
                            h.adapter.snapshot()
                        elif phase == 'verify':
                            h.adapter.verify(h.adapter.current)
                        else:
                            getattr(h.adapter, phase)(state)
                    self.assertEqual(h.commands, [])

    def test_fresh_full_state_cas_including_other_timers_and_services(self):
        for change in ('other-timer', 'service', 'resume'):
            h = Host()
            state = h.adapter.snapshot().states[0]
            if change == 'resume':
                h.adapter.quiesce(state)
                state = replace(state, active=False)
            h.commands.clear()
            if change == 'service':
                h.rows[m.PAIRS[2][1]]['ActiveState'] = 'active'
            else:
                h.set_active(m.ALLOWED_TIMERS[2], False)
            with self.assertRaises(m.Rejected):
                (h.adapter.resume if change == 'resume' else h.adapter.quiesce)(state)
            self.assertEqual(h.commands, [])

    def test_unapproved_units_stale_states_and_inactive_resume_have_no_calls(self):
        for case in ('unknown', 'whatsapp', 'stale', 'inactive', 'no-snapshot', 'int-bool'):
            with self.subTest(case=case):
                h = Host()
                h.set_active(m.ALLOWED_TIMERS[1], False)
                states = h.adapter.snapshot().states
                state = states[0]
                fn = h.adapter.quiesce
                if case in ('unknown', 'whatsapp'):
                    state = replace(state, name=m.WHATSAPP if case == 'whatsapp' else '--all')
                elif case == 'stale':
                    state = replace(state, active=False)
                elif case == 'inactive':
                    state, fn = states[1], h.adapter.resume
                elif case == 'int-bool':
                    state = replace(state, active=1)
                else:
                    h.adapter.current = None
                h.inspections.clear()
                with self.assertRaises(m.Rejected):
                    fn(state)
                self.assertEqual(h.commands, [])
                self.assertEqual(h.inspections, [])

    def test_no_retry_after_failed_or_unconfirmed_command(self):
        for effect in ('exception', 'no-effect', 'service-started', 'gate-lost', 'enabled-drift'):
            with self.subTest(effect=effect):
                h = Host()
                state = h.adapter.snapshot().states[0]
                def command(action, unit):
                    if effect == 'exception':
                        raise RuntimeError('SECRET transport details')
                    if effect != 'no-effect':
                        h.set_active(unit, False)
                    if effect == 'service-started':
                        h.rows[m.PAIRS[0][1]]['ActiveState'] = 'active'
                    if effect == 'gate-lost':
                        h.exclusion = False
                    if effect == 'enabled-drift':
                        h.rows[unit]['UnitFileState'] = 'disabled'
                h.command_effect = command
                with self.assertRaises(m.Rejected) as error:
                    h.adapter.quiesce(state)
                self.assertNotIn('SECRET', str(error.exception))
                for fn in (h.adapter.snapshot, lambda: h.adapter.quiesce(state),
                           lambda: h.adapter.verify(h.adapter.current)):
                    with self.assertRaises(m.Rejected):
                        fn()
                self.assertEqual(h.commands, [('stop', state.name)])

    def test_pins_must_be_explicit_exact_and_exhaustive(self):
        h = Host()
        for pins in (None, (), h.approved[:-1], tuple(reversed(h.approved)),
                     ((h.approved[0][0], 'not-a-pin'),) + h.approved[1:]):
            with self.subTest(pins=pins):
                with self.assertRaises(m.Rejected):
                    m.SystemdTimers(h.reader, h.command, pins, h.gate)
        h.files[m.CONFIGS[0]] = m.TrustedFile(b'drift', mode=0o600)
        with self.assertRaises(m.Rejected):
            h.adapter.snapshot()


class ProductionReadTests(unittest.TestCase):
    def test_exact_inspection_and_file_read_bounds(self):
        h = Host()
        h.reader.read()
        self.assertEqual(h.inspections, list(m.UNITS))
        self.assertEqual(len(h.file_reads), 16)
        self.assertTrue(all(limit == m.MAX_FILE for _, limit in h.file_reads))

    def test_private_unit_files_are_accepted_without_chmod_or_losing_mode_pin(self):
        h = Host()
        before = h.reader.read()
        path = '/etc/systemd/system/' + m.ALLOWED_TIMERS[0]
        h.files[path] = replace(h.files[path], mode=0o600)
        after = h.reader.read()
        self.assertNotEqual(before.states[0].pin, after.states[0].pin)
        self.assertTrue(all(state.idle for state in after.states))
        self.assertEqual(h.commands, [])

    def test_configs_must_stay_private_and_unsafe_unit_modes_remain_rejected(self):
        for path, mode in ((m.CONFIGS[0], 0o644), (m.CONFIGS[1], 0o644),
                           ('/etc/systemd/system/' + m.ALLOWED_TIMERS[0], 0o640),
                           ('/etc/systemd/system/' + m.ALLOWED_TIMERS[0], 0o664)):
            with self.subTest(path=path, mode=mode):
                h = Host()
                h.files[path] = replace(h.files[path], mode=mode)
                with self.assertRaises(m.Rejected):
                    h.reader.read()

    def test_rejects_unsafe_paths_before_reading_them(self):
        for field, value in (
            ('FragmentPath', '/tmp/evil'), ('FragmentPath', '/usr/lib/systemd/system/x.timer'),
            ('DropInPaths', '/tmp/evil.conf'),
            ('DropInPaths', '/etc/systemd/system/kan133-backup.timer.d/../evil.conf'),
            ('DropInPaths', '/etc/systemd/system/kan133-backup.timer.d/a\\x20b.conf'),
            ('DropInPaths', ' '.join(['/tmp/x'] * 9)),
            ('DropInPaths', '/etc/systemd/system/kan133-backup.timer.d/a.conf '),
            ('Names', 'kan133-backup.timer alias.timer'),
            ('LoadState', 'not-found'), ('UnitFileState', 'masked')):
            with self.subTest(field=field, value=value):
                h = Host()
                h.rows[m.ALLOWED_TIMERS[0]][field] = value
                with self.assertRaises(m.Rejected):
                    h.reader.read()
                self.assertEqual(h.file_reads, [])

    def test_rejects_untrusted_metadata_oversized_and_unreadable_files(self):
        for item in (m.TrustedFile(b'x', uid=1), m.TrustedFile(b'x', gid=1),
                     m.TrustedFile(b'x', mode=0o666), m.TrustedFile(b''),
                     m.TrustedFile(b'x' * (m.MAX_FILE + 1)), b'not-trusted'):
            with self.subTest(item=type(item)):
                h = Host()
                h.files['/etc/systemd/system/' + m.ALLOWED_TIMERS[0]] = item
                with self.assertRaises(m.Rejected):
                    h.adapter.snapshot()
                self.assertEqual(h.commands, [])
        h = Host()
        del h.files[m.CONFIGS[1]]
        with self.assertRaises(m.Rejected):
            h.adapter.snapshot()

    def test_malformed_show_is_bounded_and_fail_closed(self):
        h = Host()
        valid = h.show('show', m.ALLOWED_TIMERS[0])
        for raw in (b'', b'x' * (m.MAX_OUTPUT + 1), valid + b'Id=duplicate\n',
                    valid + b'Unknown=surprise\n', b'Id=\xff',
                    valid.replace(b'Job=0\n', b''), valid + b'broken\n'):
            with self.subTest(raw=raw[:30]):
                with self.assertRaises(m.Rejected):
                    m._properties(raw, m.ALLOWED_TIMERS[0])


class CaptureTests(unittest.TestCase):
    def test_busy_queued_and_running_are_honest_without_changing_pins(self):
        for changes in (dict(ActiveState='active', SubState='running'),
                        dict(ActiveState='active', SubState='exited'),
                        dict(ActiveState='activating', SubState='start-pre'),
                        dict(ActiveState='deactivating', SubState='stop'),
                        dict(Job='73')):
            with self.subTest(changes=changes):
                host = Host()
                host.rows[m.PAIRS[0][1]].update(changes)
                snap = host.reader.capture()
                self.assertTrue(snap.states[0].active)
                self.assertFalse(snap.states[0].idle)
                self.assertTrue(all(s.idle for s in snap.states[1:]))
                self.assertEqual(tuple((s.name, s.pin) for s in snap.states), host.approved)
                with self.assertRaises(m.Rejected):
                    host.reader.read()
                self.assertEqual(host.commands, [])

    def test_running_timer_and_inactive_timer_with_queued_service(self):
        host = Host()
        host.rows[m.ALLOWED_TIMERS[0]]['SubState'] = 'running'
        host.set_active(m.ALLOWED_TIMERS[1], False)
        host.rows[m.PAIRS[1][1]]['Job'] = '91'
        snap = host.reader.capture()
        self.assertTrue(snap.states[0].active)
        self.assertFalse(snap.states[0].idle)
        self.assertFalse(snap.states[1].active)
        self.assertFalse(snap.states[1].idle)
        with self.assertRaises(m.Rejected):
            host.reader.read()

    def test_capture_keeps_whatsapp_metadata_sources_and_failure_checks_strict(self):
        mutations = (
            lambda h: h.rows[m.PAIRS[-1][1]].update(Job='12'),
            lambda h: h.rows[m.PAIRS[-1][1]].update(ActiveState='active', SubState='running'),
            lambda h: h.set_active(m.WHATSAPP, True),
            lambda h: h.rows[m.WHATSAPP].update(UnitFileState='enabled'),
            lambda h: h.rows[m.PAIRS[0][1]].update(Result='exit-code'),
            lambda h: h.rows[m.PAIRS[0][1]].update(ExecMainStatus='1'),
            lambda h: h.rows[m.PAIRS[0][1]].update(ActiveState='failed', SubState='failed'),
            lambda h: h.rows[m.ALLOWED_TIMERS[0]].update(Job='unknown'),
            lambda h: h.rows[m.ALLOWED_TIMERS[0]].update(Names='alias.timer'),
            lambda h: h.rows[m.ALLOWED_TIMERS[0]].update(NeedDaemonReload='yes'),
            lambda h: h.rows[m.ALLOWED_TIMERS[0]].update(FragmentPath='/usr/lib/untrusted'),
            lambda h: h.files.update({m.CONFIGS[1]: m.TrustedFile(
                b'{"whatsapp_enabled":true}', mode=0o600)}),
            lambda h: h.files.update({m.CONFIGS[0]: m.TrustedFile(b'{}', uid=1000)}),
        )
        for mutate in mutations:
            host = Host()
            mutate(host)
            with self.assertRaises(m.Rejected):
                host.reader.capture()
            self.assertEqual(host.commands, [])


class RunnerTests(unittest.TestCase):
    def test_arbitrary_commands_and_service_mutations_never_spawn(self):
        runner = m.FixedSystemctlRunner()
        with patch.object(m.subprocess, 'Popen') as spawn:
            for action, unit in (('restart', m.ALLOWED_TIMERS[0]),
                                 ('enable', m.ALLOWED_TIMERS[0]),
                                 ('stop', m.PAIRS[0][1]), ('start', m.WHATSAPP),
                                 ('show', '--all'), ('show', 'ssh.service')):
                with self.assertRaises(m.Rejected):
                    runner(action, unit)
            spawn.assert_not_called()

    def test_group_stop_is_one_command_only_for_canonical_app_timers(self):
        units = m.ALLOWED_TIMERS[::2]
        _, spawn, _ = self.invoke(group=units)
        spawn.assert_called_once()
        self.assertEqual(spawn.call_args.args[0][4:], ['stop', *units])
        with patch.object(m.subprocess, 'Popen') as spawn:
            for invalid in ((), list(units), units[::-1], units + units, (m.WHATSAPP,),
                            ('kan135-billing.timer',), ('kan133-monitor.service',), ('--all',)):
                with self.assertRaises(m.Rejected):
                    m.FixedSystemctlRunner().stop_group(invalid)
            spawn.assert_not_called()

    def invoke(self, action='show', chunks=None, wait_error=None, clock=None, group=None):
        process = MagicMock()
        process.stdout.fileno.return_value = 10
        process.stderr.fileno.return_value = 11
        process.poll.return_value = 0
        process.wait.return_value = 0
        if wait_error:
            process.wait.side_effect = wait_error
        selector = MagicMock()
        selector.get_map.side_effect = [True, True, False]
        selector.select.side_effect = [[(types.SimpleNamespace(fileobj=process.stdout), 1)],
                                       [(types.SimpleNamespace(fileobj=process.stderr), 1)]]
        with patch.object(m.subprocess, 'Popen', return_value=process) as spawn, \
                patch.object(m.selectors, 'DefaultSelector') as factory, \
                patch.object(m.os, 'set_blocking'), \
                patch.object(m.os, 'read', side_effect=chunks or [b'Id=test\n', b'']), \
                patch.object(m.time, 'monotonic', side_effect=clock or [0, 0, 0, 0]):
            factory.return_value.__enter__.return_value = selector
            runner = m.FixedSystemctlRunner()
            result = runner(action, m.ALLOWED_TIMERS[0]) if group is None else runner.stop_group(group)
        return result, spawn, process

    def test_fixed_argv_clean_environment_and_time_bound(self):
        for action in ('show', 'stop', 'start'):
            result, spawn, process = self.invoke(action)
            args, kwargs = spawn.call_args
            argv = args[0]
            self.assertEqual(argv[:5], ['/usr/bin/systemctl', '--system', '--no-pager',
                                       '--no-ask-password', action])
            self.assertEqual(argv[-1], m.ALLOWED_TIMERS[0])
            self.assertEqual('--property=' + ','.join(m.PROPERTIES) in argv, action == 'show')
            self.assertFalse(kwargs['shell'])
            self.assertEqual(kwargs['env'], {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C',
                                             'SYSTEMD_PAGER': 'cat', 'SYSTEMD_COLORS': '0'})
            self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
            process.wait.assert_called_once_with(timeout=5)
            self.assertEqual(result, b'Id=test\n')

    def test_output_timeout_and_process_failures_are_static(self):
        for options in ({'chunks': [b'x' * (m.MAX_OUTPUT + 1)]},
                        {'chunks': [b'', b'x' * (m.MAX_OUTPUT + 1)]},
                        {'clock': [0, 6]},
                        {'wait_error': subprocess.TimeoutExpired('SECRET', 5)}):
            with self.subTest(options=list(options)):
                with self.assertRaisesRegex(m.Rejected, '^systemctl-unknown-outcome$'):
                    self.invoke(**options)
        with patch.object(m.subprocess, 'Popen', side_effect=OSError('SECRET')):
            with self.assertRaisesRegex(m.Rejected, '^systemctl-unknown-outcome$'):
                m.FixedSystemctlRunner()('show', m.ALLOWED_TIMERS[0])


if __name__ == '__main__':
    unittest.main()
