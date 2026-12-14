"""Pure boundary tests; no remote calls or native mutation."""
import json
from pathlib import Path
import subprocess
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock

import maintenance_entry as entry
import maintenance_fence as m
from operational_preparation_test import Fixture as PreparationFixture
from operational_schedule import Environment
import operational_schedule as schedule
from unittest.mock import patch


class EntryTests(unittest.TestCase):
    def test_mixed_old_runtime_components_reject_before_any_native_binding(self):
        kinds = (schedule.m.Fence, schedule.timers.ProductionRead, schedule.h.SharedLock,
                 schedule.b.BootstrapReadCheck, schedule.x.Exclusion,
                 schedule.e.MaintenanceExercise, schedule.e.TwoPhaseRelease,
                 schedule.Readers, schedule.Classifier)
        for kind in kinds:
            with self.subTest(kind=kind.__name__), patch.object(kind, 'PREPARATION_PROTOCOL', 1), \
                    patch.object(schedule.Readers, '__init__',
                                 side_effect=AssertionError('native binding reached')) as readers:
                with self.assertRaisesRegex(schedule.m.Rejected, 'runtime-protocol-mismatch'):
                    Environment(None, None, None, {}, 'a'*64,
                        admin_address='unused', default_hostname='unused', deadline=1)
                readers.assert_not_called()

    def environment(self):
        env = object.__new__(Environment)
        env.phase, env.maintenance_attempted = 'new', False
        env.preparation = env.exercise = None
        env.boundary = Mock(return_value=True)
        env.preflight = Mock(return_value=dict(status='observed', production_cutover=False))
        env.execute = Mock(return_value=dict(status='pass', production_cutover=False))
        return env

    def test_default_observation_never_prepares_or_executes(self):
        env = self.environment()
        result = entry.run_environment(env)
        self.assertEqual(result['status'], 'observed')
        env.execute.assert_not_called()
        env.preflight.assert_called_once_with()

    def test_execute_requires_fresh_window_before_any_gate(self):
        for confirmed in (False, 1, 'yes'):
            env = self.environment()
            result = entry.run_environment(env, mode='Execute', exclusive_window_confirmed=confirmed)
            self.assertEqual(result['status'], 'unproven')
            env.execute.assert_not_called()
            env.boundary.assert_not_called()

    def test_actual_dispatch_uses_environment_complete_prepared_path(self):
        env = self.environment()
        result = entry.run_environment(env, mode='Execute', exclusive_window_confirmed=True)
        self.assertEqual(result['status'], 'pass')
        env.execute.assert_called_once_with()
        env.preflight.assert_not_called()

    def test_failure_during_prep_preserves_first_stop_tracking(self):
        env = self.environment()
        def failed():
            env.phase = 'preparation'
            env.preparation = SimpleNamespace(started=True)
            env.maintenance_attempted = True
            raise RuntimeError('PRIVATE-TOKEN-MUST-NOT-LEAVE')
        env.execute.side_effect = failed
        result = entry.run_environment(env, mode='Execute', exclusive_window_confirmed=True)
        self.assertTrue(result['maintenance_attempted'])
        self.assertTrue(result['manual_reconcile_required'])
        self.assertEqual(result['phase'], 'preparation')
        self.assertNotIn('PRIVATE', str(result))
        env.execute.assert_called_once_with()

    def test_prep_journal_failure_before_stop_still_requires_reconciliation(self):
        env = self.environment()
        env.preparation = SimpleNamespace(started=True)
        env.execute.side_effect = RuntimeError('private')
        result = entry.run_environment(env, mode='Execute', exclusive_window_confirmed=True)
        self.assertFalse(result['maintenance_attempted'])
        self.assertTrue(result['manual_reconcile_required'])

    def test_ambiguous_success_cannot_be_reported_passed(self):
        env = self.environment()
        env.execute.return_value = dict(status='pass', production_cutover=True)
        self.assertEqual(entry.run_environment(env, mode='Execute',
            exclusive_window_confirmed=True)['status'], 'unproven')

    def rejected(self, error, env=None):
        env = env or self.environment()
        env.phase = 'preparation'
        env.preparation = SimpleNamespace(started=True)
        env.maintenance_attempted = True
        env.execute.side_effect = error
        result = entry.run_environment(env, mode='Execute', exclusive_window_confirmed=True)
        self.assertEqual(result['error_code'], 'operator-rejected-inspect-private-journals')
        self.assertTrue(result['maintenance_attempted'])
        self.assertTrue(result['manual_reconcile_required'])
        self.assertEqual(result['phase'], 'preparation')
        self.assertEqual(result['frames'], result['exception_chain'][0]['frames'])
        self.assertNotIn('PRIVATE', json.dumps(result))
        return result['exception_chain']

    def test_real_preparation_retains_builtin_timeout_and_trusted_lock_causes(self):
        backup = ModuleType('backup')
        backup.__file__ = '/opt/clicaepede/kan133/backup.py'
        backup.LockBusy = type('LockBusy', (Exception,), {'__module__': 'backup'})
        for cause, label in ((FileNotFoundError('PRIVATE path'), 'FileNotFoundError'),
                (subprocess.TimeoutExpired(['PRIVATE argv'], 5,
                    output=b'PRIVATE stdout', stderr=b'PRIVATE stderr'), 'TimeoutExpired'),
                (backup.LockBusy('PRIVATE lock'), 'LockBusy')):
            with self.subTest(label=label):
                env = self.environment()
                env.backup = backup
                f = PreparationFixture()
                f.prep.eligibility = Mock(side_effect=cause)
                try:
                    f.prep.run()
                except m.Rejected as error:
                    chain = self.rejected(error, env)
                self.assertEqual([row['error_type'] for row in chain], ['Rejected', label])
                self.assertEqual(chain[0]['error_code'], 'preparation-adapter-failed-manual-reconcile')
                self.assertEqual(chain[1]['error_code'], 'redacted')

    def test_unknown_names_subclasses_and_untrusted_lock_binding_are_redacted(self):
        class PrivateError(Exception):
            def __str__(self):
                raise AssertionError('exception stringification forbidden')
        class PrivateFileError(FileNotFoundError):
            pass
        class PrivateRejected(m.Rejected):
            pass
        busy = type('LockBusy', (Exception,), {'__module__': 'backup'})
        for cause in (PrivateError('PRIVATE'), PrivateFileError('PRIVATE'),
                      PrivateRejected('systemctl-unknown-outcome'), busy('PRIVATE')):
            chain = self.rejected(cause)
            self.assertEqual(chain[0]['error_type'], 'redacted')
            self.assertEqual(chain[0]['error_code'], 'redacted')
        for backup in (SimpleNamespace(LockBusy=busy), ModuleType('backup')):
            env = self.environment()
            env.backup = backup
            backup.LockBusy = busy
            backup.__file__ = '/PRIVATE/backup.py'
            self.assertEqual(self.rejected(busy('PRIVATE'), env)[0]['error_type'], 'redacted')

    def test_only_exact_rejected_literal_codes_are_exported(self):
        for code in entry._ERROR_CODES:
            self.assertEqual(self.rejected(m.Rejected(code))[0]['error_code'], code)
        class PrivateString(str):
            pass
        for error in (m.Rejected('PRIVATE'), m.Rejected('restore-job-observation-drift'),
                      m.Rejected(), m.Rejected('systemctl-unknown-outcome', 'PRIVATE'),
                      m.Rejected(PrivateString('systemctl-unknown-outcome'))):
            self.assertEqual(self.rejected(error)[0]['error_code'], 'redacted')

    def test_unknown_exception_metaclass_hash_is_never_called(self):
        calls = []
        class PrivateMeta(type):
            def __hash__(cls):
                calls.append(True)
                raise AssertionError('must not hash unknown exception type')
        class PrivateError(Exception, metaclass=PrivateMeta):
            def __str__(self):
                raise AssertionError('must not stringify unknown exception')
        chain = self.rejected(PrivateError('PRIVATE'))
        self.assertEqual(chain[0]['error_type'], 'redacted')
        self.assertEqual(calls, [])

    def test_chains_are_bounded_cycle_safe_and_follow_explicit_cause_first(self):
        errors = [RuntimeError('PRIVATE') for _ in range(10)]
        for before, after in zip(errors, errors[1:]):
            before.__cause__ = after
        errors[0].__context__ = FileNotFoundError('PRIVATE')
        self.assertEqual(len(self.rejected(errors[0])), 6)
        errors[0].__cause__ = errors[0]
        self.assertEqual(len(self.rejected(errors[0])), 1)
        errors[0].__cause__ = None
        errors[0].__context__ = errors[0]
        self.assertEqual(len(self.rejected(errors[0])), 1)
        errors[0].__context__ = FileNotFoundError('PRIVATE')
        self.assertEqual(self.rejected(errors[0])[1]['error_type'], 'FileNotFoundError')

    def test_frames_only_export_library_source_basenames_and_eight_lines(self):
        source = ('def fail(depth):\n'
                  '    if depth:\n'
                  '        return fail(depth - 1)\n'
                  '    raise FileNotFoundError("PRIVATE path")\n')
        library = Path(entry.__file__).resolve().parent
        for filename, admitted in ((library / 'operational_readers.py', True),
                (library / 'PRIVATE.py', False),
                (library.parent / 'operational_readers.py', False),
                (Path('operational_readers.py'), False)):
            namespace = {}
            exec(compile(source, str(filename), 'exec'), namespace)
            try:
                namespace['fail'](12)
            except FileNotFoundError as error:
                frames = entry._frames(error)
            self.assertEqual(len(frames), 8 if admitted else 0)
            for frame in frames:
                self.assertEqual(set(frame), {'file', 'line'})
                self.assertEqual(frame['file'], 'operational_readers.py')
                self.assertIs(type(frame['line']), int)


if __name__ == '__main__':
    unittest.main()
