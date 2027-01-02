"""Combined real controllers over explicitly synthetic host I/O; not VPS proof."""
import copy
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import maintenance_fence as m
import operational_preparation as prep
import operational_preparation_runtime as native
import operational_schedule as schedule
from maintenance_entry import run_environment
from operational_schedule_test import SyntheticWorld


class PreparedWorld:
    def __init__(self, *, all_active=False, all_inactive=False, queued_on_stop=False, world=SyntheticWorld):
        self.world = w = world(deadline=1800)
        self.f = f = w.f
        if all_active:
            f.harness.timers.states = tuple(replace(s, active=True) for s in f.original_timers)
            f.original_timers = f.harness.timers.states
        if all_inactive:
            f.harness.timers.states = tuple(replace(s, active=False) for s in f.original_timers)
            f.original_timers = f.harness.timers.states
        self.original = f.original_timers
        self.entry, self.writes, self.stops = None, [], []
        self.queued_on_stop = queued_on_stop
        env = self.env = object.__new__(schedule.Environment)
        env.scope, env.lock, env.manifest = f.scope, f.lock, f.fx.manifest
        env.runtime = SimpleNamespace(ROOT=Path('/etc/clicaepede/kan140'))
        env.scheduling, env.readers = w.scheduling, w
        w.check_calendar = Mock(return_value=True)
        env.clock, env.end = f.clock, f.bootstrap.deadline
        env.exercise = env.prepared = env.preparation = env.preparation_runtime = None
        env.require_preparation, env.maintenance_attempted = True, False
        env.boundary, env.static_panel = f.supervision_check, Mock(return_value=True)
        env.complete = SimpleNamespace(_observe=Mock(return_value={}))
        self.bindings = native.Runtime(env)
        self.bindings.production = SimpleNamespace(capture=self.capture, read=self.strict_read)

    def capture(self):
        f, w = self.f, self.world
        return m.TimerSnapshot(tuple(replace(s, idle=s.name[:-6]+'.service' not in w.work)
                                     for s in f.harness.timers.states), True, True)

    def strict_read(self):
        value = self.capture()
        m.require(all(s.idle for s in value.states), 'service-not-idle')
        return value

    def read(self):
        return self.entry

    def write(self, expected, data):
        assert not self.f.lock.held()
        with self.f.lock.acquire(timeout=1):
            assert self.bindings.eligibility(self.env.preparation.original) is True
            assert self.entry == expected
            self.writes.append(data)
            self.entry = m.Entry(data, 'synthetic-prep-'+str(len(self.writes)), 0, 0, 0o600)
        return self.entry

    def runner(self, action, unit):
        assert action == 'stop' and not self.f.lock.held()
        assert self.env.maintenance_attempted is True
        if self.queued_on_stop and not self.world.injected:
            app = unit[:-6]+'.service'
            self.world.injected = True
            self.world.state(app)['Job'] = '23'
            self.world.work[app] = 2
        index = m.TIMERS.index(unit)
        self.f.harness.timers.change(self.f.harness.timers.states[index], False, 'stop')
        self.stops.append(unit)
        self.f.commands.append(('stop', unit))

    def stop_group(self, units):
        assert units == tuple(s.name for s in self.original if s.active)
        for unit in units:
            self.runner('stop', unit)

    def prepare(self):
        with patch.object(native, 'Runtime', return_value=self.bindings), \
                patch.object(native, 'RootJournal', return_value=self), \
                patch.object(schedule.timers, 'FixedSystemctlRunner', return_value=Mock(stop_group=self.stop_group)), \
                patch.object(schedule.time, 'sleep', side_effect=self.f.sleep):
            proof = self.env.prepare()
        f = self.f
        f.exercise.preparation = proof
        f.exercise.preparation_check = self.env.preparation.authenticate
        f.exclusion.preparation = proof
        f.exclusion.preparation_check = self.env.preparation.verify_reference
        return proof


class PreparedIntegrationTests(unittest.TestCase):
    def setUp(self):
        guards = ExitStack()
        self.addCleanup(guards.close)
        for target in ('builtins.open', 'os.open', 'subprocess.Popen', 'socket.socket'):
            guards.enter_context(patch(target, side_effect=AssertionError('synthetic I/O only: '+target)))
        guards.enter_context(patch('os.path.lexists', return_value=False))

    def completed(self, fixture):
        proof = fixture.prepare()
        f, w = fixture.f, fixture.world
        self.assertEqual(tuple((s.name, s.pin, s.active) for s in proof.original),
                         tuple((s.name, s.pin, s.active) for s in fixture.original))
        self.assertTrue(all(not s.active and s.idle for s in fixture.strict_read().states))
        self.assertEqual(f.rows, f.original_rows)
        self.assertFalse(f.lock.held())
        self.assertIs(type(w.run()), m.SuccessProof)
        self.assertEqual(f.exercise.phase, 'completed')
        self.assertEqual(f.harness.timers.states, fixture.original)
        self.assertEqual(f.host_journal.value['stage'], 'restored')
        self.assertEqual(f.release_journal.value['stage'], 'released')
        self.assertEqual(f.release_journal.value['schema'], 2)
        self.assertEqual(f.release_journal.value['preparation'], prep.reference(proof))
        self.assertIsNone(f.evo_state.entry)
        self.assertNotIn(m.GUARD, f.harness.store.files)
        self.assertEqual(w.cron_pids, [42, 0, 43])
        self.assertFalse(f.lock.held())
        self.assertEqual(len(f.commands), len(set(f.commands)))
        self.assertEqual(fixture.stops, [s.name for s in fixture.original if s.active])

    def test_mixed_original_states_survive_preparation_and_full_restore(self):
        self.completed(PreparedWorld())

    def test_all_nine_dispatchers_original_active_restore_exactly(self):
        self.completed(PreparedWorld(all_active=True))

    def test_queued_between_capture_and_stop_drains_outside_lock(self):
        fixture = PreparedWorld(queued_on_stop=True)
        self.completed(fixture)
        self.assertEqual(len(fixture.world.ticks), 2)
        self.assertTrue(all(not held for _, held in fixture.world.ticks))

    def test_prep_reference_tampering_blocks_before_host_pause(self):
        fixture = PreparedWorld()
        fixture.prepare()
        before = copy.deepcopy(fixture.f.commands)
        fixture.entry = replace(fixture.entry, revision='foreign-revision')
        with self.assertRaises(m.Rejected):
            fixture.world.run()
        self.assertEqual(before, fixture.f.commands)
        self.assertNotIn(('stop', 'cron.service'), fixture.f.commands)

    def test_environment_execute_checks_all_nine_final_states(self):
        fixture = PreparedWorld(all_active=True, queued_on_stop=True)
        proof = fixture.prepare()
        env, f = fixture.env, fixture.f
        env.prepare = Mock(return_value=proof)
        env.preflight = Mock(return_value={'status': 'observed'})
        env.build = Mock(return_value=f.exercise)
        env.complete = f.host_completion
        # Deliberately cross the former deadline while the release is in progress.
        start = f.exercise.release_bindings.runner
        def slow_start(action, unit):
            if action == 'start':
                f.now = max(f.now, 1000)
            return start(action, unit)
        f.exercise.release_bindings = replace(f.exercise.release_bindings, runner=slow_start)
        result = env.execute()
        self.assertGreaterEqual(f.now, 1000)
        for unit in m.TIMERS + schedule.h.HOST_UNITS:
            self.assertEqual(f.commands.count(('start', unit)), 1)
        self.assertEqual(result['status'], 'pass')
        self.assertTrue(result['calls_and_bot_paused'])
        self.assertFalse(result['production_cutover'])
        self.assertEqual(env.phase, 'completed')
        env.preflight.assert_called_once_with(prepared_required=True)
        self.assertEqual(f.harness.timers.states, fixture.original)

    def test_calendar_conflict_refused_before_journal_or_stop(self):
        fixture = PreparedWorld(all_active=True)
        fixture.env.readers.check_calendar.return_value = False
        with self.assertRaisesRegex(m.Rejected, 'calendar-unproven'):
            fixture.env.execute()
        self.assertFalse(fixture.env.maintenance_attempted)
        self.assertFalse(fixture.stops)
        self.assertFalse(fixture.writes)

    def test_budget_refused_before_preparation_or_first_stop(self):
        fixture = PreparedWorld(all_active=True)
        env = fixture.env
        env.end = env.clock() + 1499
        with self.assertRaisesRegex(m.Rejected, 'insufficient-rehearsal-budget'):
            env.execute()
        with self.assertRaisesRegex(m.Rejected, 'insufficient-rehearsal-budget'):
            env._preparation_effect()
        self.assertFalse(env.maintenance_attempted)
        self.assertFalse(fixture.stops)
        self.assertFalse(fixture.writes)

    def test_elapsed_after_intent_blocks_group_dispatch(self):
        fixture = PreparedWorld(all_active=True)
        env = fixture.env
        previous = fixture.bindings.eligibility
        def delayed(*args):
            if env.maintenance_attempted:
                fixture.f.now = env.end - 1499
            return previous(*args)
        fixture.bindings.eligibility = delayed
        with self.assertRaises(m.Rejected):
            fixture.prepare()
        self.assertTrue(env.maintenance_attempted)
        self.assertFalse(fixture.stops)

    def test_host_budget_only_before_first_stop_never_during_resume(self):
        fixture = PreparedWorld(all_inactive=True)
        runner = Mock()
        guarded = schedule.FirstStop(runner, fixture.env._require_start_budget)
        fixture.f.now = fixture.env.end - 1499
        with self.assertRaises(m.Rejected):
            guarded('stop', 'cron.service')
        runner.assert_not_called()
        guarded('start', 'cron.service')
        runner.assert_called_once_with('start', 'cron.service')

    def host_only_environment(self):
        fixture = PreparedWorld(all_inactive=True)
        proof = fixture.prepare()
        env, f = fixture.env, fixture.f
        self.assertFalse(env.maintenance_attempted)
        self.assertFalse(fixture.stops)
        env.prepare = Mock(return_value=proof)
        env.preflight = Mock(return_value={'status': 'observed'})
        env.build = Mock(return_value=f.exercise)
        env.exercise = f.exercise
        env.complete = f.host_completion
        return fixture

    def test_all_app_inactive_still_tracks_host_and_guard_effects(self):
        fixture = self.host_only_environment()
        result = run_environment(fixture.env, mode='Execute', exclusive_window_confirmed=True)
        self.assertEqual(result['status'], 'pass')
        self.assertTrue(result['maintenance_attempted'])
        self.assertFalse(result['manual_reconcile_required'])
        self.assertIn(('stop', 'cron.service'), fixture.f.commands)
        self.assertFalse(any(unit in m.TIMERS for verb, unit in fixture.f.commands))

    def test_host_only_rechecks_budget_after_build(self):
        fixture = self.host_only_environment()
        env = fixture.env
        def build():
            fixture.f.now += 250
            return fixture.f.exercise
        env.build = build
        with self.assertRaisesRegex(m.Rejected, 'insufficient-rehearsal-budget'):
            env.execute()
        self.assertFalse(env.maintenance_attempted)
        self.assertEqual(fixture.f.commands, [])

    def test_ambiguous_host_stop_tracks_attempt_even_without_app_stops(self):
        fixture = self.host_only_environment()
        runner = fixture.f.host.runner
        def ambiguous(action, unit):
            runner(action, unit)
            raise RuntimeError('PRIVATE synthetic ambiguous host transport')
        fixture.f.host.runner = ambiguous
        result = run_environment(fixture.env, mode='Execute', exclusive_window_confirmed=True)
        self.assertEqual(result['status'], 'unproven')
        self.assertTrue(result['maintenance_attempted'])
        self.assertTrue(result['manual_reconcile_required'])
        self.assertEqual(result['phase'], 'host-pause')
        self.assertNotIn(('start', 'cron.service'), fixture.f.commands)
        self.assertFalse(fixture.f.lock.held())

    def test_prepared_build_binds_real_timer_reader_object_and_preparation(self):
        fixture = PreparedWorld()
        proof = fixture.prepare()
        env, f, w = fixture.env, fixture.f, fixture.world
        w.scheduling.host = w.scheduling.exercise = None
        w.workers = Mock(return_value=())
        env.api, env.proxy = f.fx.api, f.fx.proxy
        env.proxy.loaded_config = schedule.proxy.DockerLoadedConfig(None)
        env.backup, env.complete = Mock(), Mock()
        env._journal_directory = Mock()
        env.full_gate = Mock(return_value=True)
        env.evidence_bytes = Mock(side_effect=AssertionError('No native I/O'))
        with patch.object(schedule.timers, 'ProductionRead', return_value=fixture.bindings.production), \
                patch.object(schedule.maintenance_store.Files, '__init__',
                             lambda store, check: setattr(store, 'fence', check)):
            exercise = env.build()
        self.assertIs(exercise.preparation, proof)
        self.assertEqual(exercise.preparation_check, env.preparation.authenticate)
        self.assertIs(exercise.exclusion.preparation, proof)
        self.assertEqual(exercise.exclusion.preparation_check, env.preparation.verify_reference)
        self.assertIs(exercise.fence.timers.reader, fixture.bindings.production)
        self.assertEqual(exercise.fence.timers.snapshot(), fixture.strict_read())


if __name__ == '__main__':
    unittest.main()
