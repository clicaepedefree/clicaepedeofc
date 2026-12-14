"""Pure boundary tests; no remote calls or native mutation."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import maintenance_entry as entry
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


if __name__ == '__main__':
    unittest.main()
