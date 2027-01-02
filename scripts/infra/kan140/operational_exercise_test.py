"""EXPLICIT SYNTHETIC doubles only. No production commands, SSH or live I/O.

Run with python -B -m unittest operational_exercise_test from this directory.
Real merged189 Fence, private HostScheduling/Exclusion/TwoPhaseRelease execute;
only trusted transports, persistence and lock ownership are synthetic.
"""
import copy
import json
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
import maintenance_fence as m
from maintenance_fence_test import Harness, Timers
import operational_host as h
import operational_exclusion as x
from operational_exclusion_test import Fixture as ExclusionFixture
import operational_exercise as e


class SyntheticLock:
    def __init__(self, fixture):
        self.f, self.active, self.entries = fixture, False, 0

    def held(self):
        return self.active

    @contextmanager
    def acquire(self, timeout):
        assert timeout == 1 and not self.active
        self.active = True
        self.entries += 1
        self.f.lock._generation = self.f.lock.acquisition_id + 1
        self.f.events.append('lock-enter')
        try:
            self.f.hit('lock')
            yield
        finally:
            self.active = False
            self.f.events.append('lock-exit')


class SyntheticJournal:
    def __init__(self, fixture, path):
        self.f, self.path, self.value = fixture, path, None

    def read(self):
        self.f.bootstrap.journal_policy()
        return copy.deepcopy(self.value)

    def write(self, expected, value):
        self.f.bootstrap.journal_policy()
        assert self.value == expected
        self.value = copy.deepcopy(value)
        label = value.get('exercise', {}).get('stage') if value['stage'] == 'paused' else None
        self.f.hit(label or value['stage'])

    def adapter(self):
        # Explicit in-memory replacement for private root/Linux persistence.
        adapter = object.__new__(h.JsonJournal)
        adapter.path, adapter.lock = self.path, self.f.lock
        adapter.check = self.f.bootstrap.journal_policy
        adapter.read, adapter.write = self.read, self.write
        return adapter


class SyntheticEvo:
    def __init__(self, fixture):
        self.f, self.entry = fixture, None

    def read(self, path):
        assert path == h.EVO_GUARD
        self.f.bootstrap.evo_policy()
        return self.entry

    def write(self, path, expected, raw):
        assert path == h.EVO_GUARD and expected is None and self.entry is None
        self.f.bootstrap.evo_policy()
        intent = self.f.host_journal.value['exercise']
        assert intent['stage'] == 'evo-write-intent'
        assert intent['data_sha256'] == m.sha(raw)
        assert raw == h.evo_guard(self.f.scope.owner)
        self.entry = m.Entry(raw, 'synthetic-evo-r1', 0, 0, 0o644)
        self.f.hit('evo-write')

    def delete(self, path, expected):
        assert path == h.EVO_GUARD and expected == self.entry
        self.f.bootstrap.evo_policy()
        self.f.retire(path, expected)
        self.entry = None
        self.f.hit('evo-delete')

    def adapter(self):
        adapter = object.__new__(h.EvolutionGuardStore)
        adapter.fence = self.f.bootstrap.evo_policy
        adapter.read, adapter.write, adapter.delete = self.read, self.write, self.delete
        return adapter


class SyntheticFixture:
    def __init__(self, manifest_setup=None, *, deadline=999):
        self.events, self.commands, self.fail = [], [], None
        self.now, self.pending, self.loaded_value = 100.0, 0, None
        self.bootstrap_result, self.complete_result = True, None
        self.supervised, self.slow_loaded = True, False
        self.lingering, self.delete_attempts, self.absence_calls = {}, {}, []
        self.absence_pending = {m.GUARD: 0, h.EVO_GUARD: 0}
        self.absence_edit = None
        self.creation_pending, self.creation_calls, self.creation_edit = 0, 0, None
        self.harness, self.fx = Harness(), ExclusionFixture()
        self.fx.manifest['exercise_scope'] = x.EXERCISE_SCOPE
        self.fx.manifest['panel_source_kind'] = 'fixture'
        if manifest_setup is not None:
            manifest_setup(self.fx)
        self.fx.build(deadline=deadline)
        self.scope = e.ExerciseScope(self.fx.owner, self.fx.pins, self.fx.host_pins,
                                     scope=self.fx.manifest['exercise_scope'])
        self.lock_state = SyntheticLock(self)
        self.lock = object.__new__(h.SharedLock)
        self.lock.held, self.lock.acquire = self.lock_state.held, self.lock_state.acquire
        self.bootstrap = e.Bootstrap(self.scope, self.lock, self.bootstrap_check,
            self.supervision_check, deadline=deadline, clock=self.clock)
        self.host_journal = SyntheticJournal(self, h.HOST_JOURNAL)
        self.release_journal = SyntheticJournal(self, h.RELEASE_JOURNAL)
        self.hj, self.rj = self.host_journal.adapter(), self.release_journal.adapter()
        self.evo_state = SyntheticEvo(self)
        self.evo = self.evo_state.adapter()
        self.admin_write_attempts = 0
        write_admin = self.harness.store.write
        def tracked_admin_write(path, expected, data):
            if path == m.GUARD:
                self.admin_write_attempts += 1
            write_admin(path, expected, data)
            if path == m.GUARD:
                self.hit('admin-write')
        self.harness.store.write = tracked_admin_write
        delete_admin = self.harness.store.delete
        def tracked_admin_delete(path, expected):
            self.retire(path, expected)
            delete_admin(path, expected)
        self.harness.store.delete = tracked_admin_delete
        self.admin_store = e.ConvergentStore(self.harness.store, self.bootstrap,
            path=m.GUARD, loaded_absence=self.loaded_absence, proxy_id='f' * 64,
            sleep=self.sleep, wait_seconds=0.4)
        self.harness.pins = self.scope.pins
        self.harness.timers = Timers(self.harness.events, self.scope.pins)
        self.original_timers = self.harness.timers.states
        self.rows = self.fx.rows
        for unit in h.HOST_UNITS:
            self.rows[unit].update(ActiveState='active',
                SubState='waiting' if unit.endswith('.timer') else 'running')
        self.original_rows = copy.deepcopy(self.rows)
        self.host = h.HostScheduling(self.hj, self.bootstrap.host_policy,
            approved_pins=self.scope.host_pins, inventory=self.fx.inventory,
            runner=self.host_runner, lock=self.lock, process_contract=self.synthetic_processes,
            completion_check=self.host_completion, clock=self.clock, sleep=self.sleep)
        self.exclusion = self.fx.build(lock=self.lock, guard_store=self.admin_store, deadline=deadline,
            evo_store=self.evo, release_journal=self.rj,
            timer_reader=self.harness.timers.snapshot, completion_check=self.completion_check,
            independent_flock=self.synthetic_flock)
        self.exclusion.proxy.loaded_config.side_effect = self.loaded_config
        self.fence = m.Fence(self.admin_store, self.harness.timers, self.exclusion,
                            self.harness.probe, self.scope.pins, self.scope.owner)
        quiesce = self.harness.timers.quiesce
        def stop_timer(state):
            assert self.lock.held() and state.name in m.TIMERS
            self.commands.append(('stop', state.name))
            quiesce(state)
            self.hit('timer-stop:' + state.name)
        self.harness.timers.quiesce = stop_timer
        self.exercise = self.make()

    def make(self):
        return e.MaintenanceExercise(bootstrap=self.bootstrap, host=self.host,
            evo_store=self.evo, fence=self.fence, exclusion=self.exclusion,
            release=e.ReleaseBindings(self.rj, self.completion_check,
                                      self.harness.timers.snapshot, self.timer_runner),
            loaded_guard=self.loaded_guard, complete=self.complete, sleep=self.sleep,
            wait_seconds=0.4)

    def clock(self):
        return self.now

    def supervision_check(self):
        return self.supervised

    def bootstrap_check(self, scope, operation):
        assert scope == self.scope and scope.scope == x.EXERCISE_SCOPE
        assert operation in ('host-policy', 'host-journal', 'host-pause', 'evo-guard')
        if operation != 'host-policy':
            assert self.lock.held()
        # Deliberately NOT Exclusion.check: pre-pause/guard-absent and restored
        # states need separate independently reviewed allowances in production.
        return self.bootstrap_result

    def synthetic_processes(self, processes, rows, pins):
        assert processes == () and pins == self.scope.host_pins
        return True

    def synthetic_flock(self):
        return replace(self.fx.flock, held=self.lock.held())

    def hit(self, phase):
        self.events.append(phase)
        if self.fail == phase:
            raise TimeoutError('SYNTHETIC unknown outcome; private detail')

    def host_runner(self, verb, unit):
        assert verb in ('stop', 'start') and unit in h.HOST_UNITS
        assert self.lock.held() is (verb == 'stop')
        assert self.host_journal.value[verb + '_intent'] == unit
        self.commands.append((verb, unit))
        self.rows[unit].update(ActiveState='active' if verb == 'start' else 'inactive',
            SubState=('waiting' if unit.endswith('.timer') else 'running')
                     if verb == 'start' else 'dead')
        self.hit('host-' + verb + ':' + unit)

    def timer_runner(self, verb, unit):
        assert verb == 'start' and unit in m.TIMERS and not self.lock.held()
        assert self.release_journal.value['start_intent'] == unit
        self.commands.append((verb, unit))
        self.harness.timers.states = tuple(replace(s, active=True) if s.name == unit else s
                                          for s in self.harness.timers.states)
        self.hit('timer-start:' + unit)

    def sleep(self, seconds):
        assert 0 <= seconds <= 0.1
        # Only bounded, read-only loaded-guard polling is permitted under lock.
        if self.lock.held():
            assert self.exercise.phase in ('evo-loaded', 'fence-arm', 'release-commit', 'release-convergence')
        self.now += seconds

    def loaded_guard(self, scope, entry, deadline):
        assert self.lock.held() and self.evo_state.entry == entry
        self.hit('loaded-callback')
        if self.slow_loaded:
            self.now = deadline + 1
        if self.loaded_value is not None:
            return self.loaded_value
        ready = self.pending == 0
        self.pending = max(0, self.pending - 1)
        return e.LoadedGuard(scope.owner, entry, self.now, ready)

    def loaded_config(self, *args):
        self.fx.admin = self.harness.store.read(m.GUARD) or self.lingering.get(m.GUARD)
        self.fx.evo = self.evo_state.entry or self.lingering.get(h.EVO_GUARD)
        raw = self.fx.loaded(*args)
        if self.creation_pending and m.GUARD not in self.delete_attempts:
            doc = json.loads(m.guard_bytes(self.scope.owner))['http']
            for name in doc['routers']:
                raw['routers'].pop(name+'@file', None)
            for name in doc['middlewares']:
                raw['middlewares'].pop(name+'@file', None)
        return raw

    def retire(self, path, entry):
        assert self.lock.held() and path in (m.GUARD, h.EVO_GUARD)
        self.delete_attempts[path] = self.delete_attempts.get(path, 0) + 1
        assert self.delete_attempts[path] == 1
        self.lingering[path] = entry

    def loaded_absence(self, scope, path, entry, deadline):
        assert self.lock.held() and path in (m.GUARD, h.EVO_GUARD)
        if path == m.GUARD and path not in self.delete_attempts:
            self.creation_calls += 1
            raw = self.loaded_config()
            self.creation_pending = max(0, self.creation_pending-1)
            observation = e.LoadedAbsence(scope.owner, path, entry, 'f'*64, self.now,
                                          raw['routers'], raw['middlewares'])
            return self.creation_edit(observation) if self.creation_edit else observation
        assert self.delete_attempts[path] == 1
        self.absence_calls.append(path)
        self.hit('absence:' + path)
        if self.absence_pending[path]:
            self.absence_pending[path] -= 1
        else:
            self.lingering.pop(path, None)
        raw = self.loaded_config()
        observation = e.LoadedAbsence(scope.owner, path, entry, 'f' * 64, self.now,
                                      raw['routers'], raw['middlewares'])
        return self.absence_edit(observation) if self.absence_edit else observation

    def complete(self, scope, verification):
        assert self.lock.held() and self.exclusion.armed == verification
        self.hit('complete-callback')
        return self.complete_result if self.complete_result is not None else e.ExerciseCompletion(
            scope.scope, scope.owner, verification, 'synthetic-exercise-evidence',
            'e' * 64, 'e' * 64, True)

    def completion_check(self, proof):
        # Synthetic independent evidence resolution, not an unconditional ack.
        value = self.host_journal.value
        row = value.get('exercise', {}).get('completion', {}) if value else {}
        return (type(proof) is m.SuccessProof and row.get('completion_id') == proof.completion_id
                and row.get('scope') == x.EXERCISE_SCOPE and row.get('no_data_cut') is True
                and row.get('baseline_sha256') == row.get('final_sha256') == 'e' * 64)

    def host_completion(self, proof, pins):
        return pins == self.scope.host_pins and self.completion_check(proof)


class ExerciseTests(unittest.TestCase):
    def test_admin_creation_waits_for_actual_loaded_rules_before_next_gate(self):
        f = SyntheticFixture()
        f.creation_pending = 2
        f.exercise.run()
        self.assertEqual(f.creation_calls, 3)
        self.assertEqual(f.exercise.phase, 'completed')

    def test_admin_creation_timeout_never_restores_or_replays_write(self):
        f = SyntheticFixture()
        f.creation_pending = 10000
        with self.assertRaisesRegex(m.Rejected, 'exercise-interrupted'):
            f.exercise.run()
        self.assertIsNotNone(f.harness.store.read(m.GUARD))
        self.assertFalse(any(verb == 'start' for verb, _ in f.commands))
        self.assertTrue(f.admin_store.write_used)
        with self.assertRaisesRegex(m.Rejected, 'write-scope'):
            f.admin_store.write(m.GUARD, None, m.guard_bytes(f.scope.owner))

    def test_admin_creation_foreign_loaded_identity_rejects(self):
        f = SyntheticFixture()
        f.creation_edit = lambda observation: replace(observation, owner='f'*32)
        with self.assertRaisesRegex(m.Rejected, 'exercise-interrupted'):
            f.exercise.run()
        self.assertFalse(any(verb == 'start' for verb, _ in f.commands))

    def test_admin_creation_partial_loading_waits_for_both_routers(self):
        f = SyntheticFixture()
        seen = []
        def partial(observation):
            seen.append(True)
            if len(seen) == 1:
                routers = copy.deepcopy(observation.routers)
                routers.pop('kan140-api-maintenance-https@file')
                return replace(observation, routers=routers)
            return observation
        f.creation_edit = partial
        f.exercise.run()
        self.assertEqual(f.creation_calls, 2)
        self.assertEqual(f.admin_write_attempts, 1)

    def test_admin_creation_stale_loaded_observation_rejects(self):
        f = SyntheticFixture()
        f.creation_edit = lambda observation: replace(observation, observed_at=f.now-1)
        with self.assertRaisesRegex(m.Rejected, 'exercise-interrupted'):
            f.exercise.run()
        self.assertEqual(f.admin_write_attempts, 1)
        self.assertFalse(any(verb == 'start' for verb, _ in f.commands))

    def test_admin_creation_ambiguous_write_is_never_replayed(self):
        f = SyntheticFixture()
        f.fail = 'admin-write'
        with self.assertRaisesRegex(m.Rejected, 'exercise-interrupted'):
            f.exercise.run()
        self.assertEqual(f.admin_write_attempts, 1)
        self.assertIsNotNone(f.harness.store.read(m.GUARD))
        self.assertFalse(any(verb == 'start' for verb, _ in f.commands))

    def test_merged189_module_not_obsolete_proxy(self):
        self.assertEqual(Path(m.__file__).parent, SOURCE)
        self.assertEqual(Path(sys.modules['operational_proxy'].__file__).parent, SOURCE)

    def test_complete_flow_real_components_one_initial_lock_no_start_under_lock(self):
        f = SyntheticFixture()
        proof = f.exercise.run()
        self.assertIs(type(proof), m.SuccessProof)
        self.assertEqual(f.exercise.phase, 'completed')
        self.assertFalse(f.lock.held())
        self.assertEqual(f.rows, f.original_rows)
        self.assertEqual(f.harness.timers.states, f.original_timers)
        self.assertIsNone(f.evo_state.entry)
        self.assertNotIn(m.GUARD, f.harness.store.files)
        self.assertIn(m.JOURNAL, f.harness.store.files)
        self.assertEqual(f.release_journal.value['stage'], 'released')
        self.assertEqual(f.host_journal.value['stage'], 'restored')
        first_exit = f.events.index('lock-exit')
        for phase in ('paused', 'evo-write-intent', 'evo-write', 'evo-loaded', 'armed',
                      'exercise-completed', 'owner-routes-committed',
                      'maintenance-committed-timer-restore-pending'):
            self.assertLess(f.events.index(phase), first_exit)
        self.assertEqual(f.events[:first_exit].count('lock-enter'), 1)
        self.assertLess(first_exit, f.events.index('timer-start:' + m.TIMERS[0]))
        self.assertLess(f.events.index('released'), f.events.index('host-start:cron.service'))
        for verb, unit in f.commands:
            self.assertIn(verb, ('stop', 'start'))
            self.assertIn(unit, h.HOST_UNITS + m.TIMERS)
        self.assertEqual(len(f.commands), len(set(f.commands)))
        with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
            f.exercise.run()

    def test_unknown_outcome_every_effect_phase_poison_no_retry_or_restore(self):
        phases = ['lock', 'pause-planned', 'paused', 'evo-write-intent', 'evo-write',
                  'evo-written', 'loaded-callback', 'evo-loaded', 'armed',
                  'complete-callback', 'exercise-completed', 'owner-routes-committed',
                  'guard-delete-intent', 'evo-delete',
                  'maintenance-committed-timer-restore-pending', 'timer-start-intent',
                  'timer-start-confirmed', 'released', 'start-intent', 'start-confirmed',
                  'restored']
        phases += ['host-' + action + ':' + u for action in ('stop', 'start') for u in h.HOST_UNITS]
        phases += ['timer-stop:' + u for u in m.TIMERS]
        phases += ['timer-start:' + s.name for s in SyntheticFixture().original_timers if s.active]
        for phase in phases:
            with self.subTest(phase=phase):
                f = SyntheticFixture()
                f.fail = phase
                with self.assertRaisesRegex(m.Rejected, '^exercise-interrupted-manual-reconcile$'):
                    f.exercise.run()
                self.assertIn(phase, f.events)
                self.assertTrue(f.exercise.failed and f.bootstrap.poisoned)
                self.assertFalse(f.lock.held())
                before = copy.deepcopy((f.commands, f.events))
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertEqual(before, (f.commands, f.events))

    def test_fence_and_mark_and_commit_and_restore_fail_after_real_work(self):
        for target, method in ((m.Fence, 'arm'), (x.Exclusion, 'mark_armed'),
                               (h.HostScheduling, 'commit'), (e.TwoPhaseRelease, 'commit'),
                               (e.TwoPhaseRelease, 'restore'), (h.HostScheduling, 'restore')):
            with self.subTest(target=target.__name__, method=method):
                f = SyntheticFixture()
                original = getattr(target, method)
                def interrupted(instance, *args, original=original):
                    original(instance, *args)
                    raise TimeoutError('SYNTHETIC after-effect')
                with patch.object(target, method, interrupted):
                    with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                        f.exercise.run()
                self.assertFalse(f.lock.held())
                calls = list(f.commands)
                with self.assertRaises(m.Rejected):
                    f.exercise.run()
                self.assertEqual(calls, f.commands)

    def test_waitloaded_pending_bounded_independent_not_ack_or_exception_retry(self):
        f = SyntheticFixture()
        f.pending = 2
        f.exercise.run()
        self.assertEqual(f.events.count('loaded-callback'), 3)
        for mode in ('pending', 'slow', 'ack', 'supervision', 'bootstrap-ack'):
            with self.subTest(mode=mode):
                f = SyntheticFixture()
                if mode == 'pending': f.pending = 100
                if mode == 'slow': f.slow_loaded = True
                if mode == 'ack': f.loaded_value = True
                if mode == 'supervision': f.supervised = False
                if mode == 'bootstrap-ack': f.bootstrap_result = 1
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertNotIn('armed', f.events)
                self.assertFalse(any(verb == 'start' for verb, _ in f.commands))
                self.assertLessEqual(f.events.count('loaded-callback'), 5)

    def test_completion_cannot_claim_cut_or_drift_or_unverified_ack(self):
        for mode in ('ack', 'cut', 'baseline', 'foreign', 'id'):
            with self.subTest(mode=mode):
                f = SyntheticFixture()
                def bad(scope, verification):
                    row = e.ExerciseCompletion(scope.scope, scope.owner, verification,
                        'synthetic-exercise-evidence', 'e' * 64, 'e' * 64, True)
                    return {'ack': True, 'cut': replace(row, no_data_cut=False),
                            'baseline': replace(row, final_sha256='f' * 64),
                            'foreign': replace(row, scope='MIGRATION'),
                            'id': replace(row, completion_id='bad/id')}[mode]
                f.exercise.complete = bad
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertIsNotNone(f.evo_state.entry)
                self.assertIn(m.GUARD, f.harness.store.files)
                self.assertFalse(any(verb == 'start' for verb, _ in f.commands))

    def test_loaded_evidence_owner_revision_freshness_and_literal_boolean(self):
        for mode in ('owner', 'revision', 'stale', 'boolean', 'future'):
            with self.subTest(mode=mode):
                f = SyntheticFixture()
                def bad(scope, entry, deadline):
                    row = e.LoadedGuard(scope.owner, entry, f.now, True)
                    return {'owner': replace(row, owner='b' * 32),
                            'revision': replace(row, entry=replace(entry, revision='other')),
                            'stale': replace(row, observed_at=f.now - 1),
                            'boolean': replace(row, loaded=1),
                            'future': replace(row, observed_at=deadline + 1)}[mode]
                f.exercise.loaded = bad
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertNotIn('armed', f.events)
                self.assertEqual(f.host_journal.value['exercise']['stage'], 'evo-written')

    def test_independent_completion_denial_does_not_restore_or_delete_guards(self):
        for target in ('host', 'release', 'exclusion'):
            with self.subTest(target=target):
                f = SyntheticFixture()
                def denied(*args):
                    return 1  # Truthy acknowledgements MUST NOT authorize effects.
                if target == 'host': f.host.complete = denied
                if target == 'exclusion': f.exclusion.complete = denied
                if target == 'release':
                    f.exercise.release_bindings = replace(f.exercise.release_bindings,
                                                         completion_check=denied)
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertIsNotNone(f.evo_state.entry)
                self.assertIn(m.GUARD, f.harness.store.files)
                self.assertFalse(any(verb == 'start' for verb, _ in f.commands))

    def test_fresh_orchestrator_cannot_resume_interrupted_intent(self):
        f = SyntheticFixture()
        f.fail = 'evo-write'
        with self.assertRaises(m.Rejected):
            f.exercise.run()
        self.assertEqual(f.host_journal.value['exercise']['stage'], 'evo-write-intent')
        self.assertIsNotNone(f.evo_state.entry)
        before = copy.deepcopy((f.commands, f.events))
        other = f.make()
        with self.assertRaises(m.Rejected):
            other.run()
        self.assertEqual(before, (f.commands, f.events))

    def test_journal_gates_nonrecursive_bootstrap_pre_pause_and_after_restore(self):
        f = SyntheticFixture()
        check = f.exclusion.check
        in_exclusion = False
        def guarded(owner, pins):
            nonlocal in_exclusion
            self.assertFalse(in_exclusion)
            in_exclusion = True
            try:
                return check(owner, pins)
            finally:
                in_exclusion = False
        f.exclusion.check = guarded
        f.exercise.run()
        self.assertEqual(f.rows, f.original_rows)
        f = SyntheticFixture()
        f.rj.check = f.exclusion.check
        with self.assertRaisesRegex(m.Rejected, 'binding-scope'):
            f.make()

    def test_existing_guard_and_journal_not_adopted(self):
        for resource in ('evo', 'host', 'release'):
            with self.subTest(resource=resource):
                f = SyntheticFixture()
                if resource == 'evo':
                    f.evo_state.entry = m.Entry(h.evo_guard(f.scope.owner), 'old', 0, 0, 0o644)
                if resource == 'host': f.host_journal.value = {'stage': 'old-intent'}
                if resource == 'release': f.release_journal.value = {'stage': 'old-intent'}
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertNotIn('evo-write', f.events)

    def test_guard_absence_zero_and_delayed_reload_deletes_each_once(self):
        for delay in (0, 2):
            with self.subTest(delay=delay):
                f = SyntheticFixture()
                f.absence_pending = {m.GUARD: delay, h.EVO_GUARD: delay}
                f.exercise.run()
                self.assertEqual(f.delete_attempts, {m.GUARD: 1, h.EVO_GUARD: 1})
                self.assertEqual(f.absence_calls[:delay + 1], [h.EVO_GUARD] * (delay + 1))
                self.assertEqual(f.absence_calls[delay + 1:], [m.GUARD] * (delay + 2))
                self.assertFalse(f.lingering)
                self.assertIs(f.exclusion.evo, f.evo)
                self.assertIs(f.fence.store, f.admin_store)
                self.assertIs(f.exercise.release.extra.store, f.evo)

    def test_without_convergence_barrier_reproduces_evo_before_admin_race(self):
        f = SyntheticFixture()
        f.absence_pending[h.EVO_GUARD] = 2
        with patch.object(e.ConvergentStore, 'wait_absent', return_value=None):
            with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                f.exercise.run()
        self.assertEqual(f.delete_attempts, {h.EVO_GUARD: 1})
        self.assertEqual(f.release_journal.value['deleted'], ['evo'])
        self.assertIn(m.GUARD, f.harness.store.files)
        self.assertFalse(any(verb == 'start' for verb, _ in f.commands))

    def test_guard_absence_timeout_retains_partial_intent_no_write_replay(self):
        for path in (h.EVO_GUARD, m.GUARD):
            with self.subTest(path=path):
                f = SyntheticFixture()
                f.absence_pending[path] = 100
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertEqual(f.delete_attempts[h.EVO_GUARD], 1)
                self.assertEqual(f.delete_attempts.get(m.GUARD, 0), int(path == m.GUARD))
                self.assertEqual(f.release_journal.value['deleted'], [] if path == h.EVO_GUARD else ['evo'])
                self.assertFalse(any(verb == 'start' for verb, _ in f.commands))
                self.assertLessEqual(f.absence_calls.count(path), 5)
                before = copy.deepcopy((f.commands, f.events, f.delete_attempts))
                with self.assertRaises(m.Rejected): f.exercise.run()
                with self.assertRaises(m.Rejected):
                    f.exercise.release.extra.delete(h.EVO_GUARD, f.exercise.release.entry)
                self.assertEqual(before, (f.commands, f.events, f.delete_attempts))

    def test_qualified_file_guard_references_in_loaded_config(self):
        f = SyntheticFixture()
        original = f.fx.loaded
        seen = set()
        def qualified(*args):
            frame = original(*args)
            for name, row in frame['routers'].items():
                if '-maintenance-' in name and name.endswith('@file'):
                    row['middlewares'] = [ref + '@file' for ref in row['middlewares']]
                    seen.add(name)
            return frame
        f.fx.loaded = qualified
        f.exercise.run()
        self.assertEqual(len(seen), 4)
        self.assertEqual(f.exercise.phase, 'completed')

    def test_convergence_rejects_other_providers_and_rule_drift(self):
        for guard in (h.evo_guard, m.guard_bytes):
            data = guard('a' * 32)
            doc = json.loads(data)['http']
            for name, expected in doc['routers'].items():
                ref = expected['middlewares'][0]
                row = dict(expected, status='enabled', middlewares=[ref + '@file'])
                frame = SimpleNamespace(routers={name + '@file': row}, middlewares={})
                entry = SimpleNamespace(data=data)
                self.assertFalse(e.ConvergentStore._absent(frame, entry))
                for changes in (dict(middlewares=[ref + '@docker']), dict(middlewares=[ref + '@file@file']),
                                dict(middlewares=[ref + '@file', ref]), dict(middlewares=['other@file']),
                                dict(priority=1), dict(rule='Host(`other`)')):
                    frame.routers[name + '@file'] = dict(row, **changes)
                    with self.assertRaisesRegex(m.Rejected, 'foreign-loaded-router'):
                        e.ConvergentStore._absent(frame, entry)

    def test_partial_loaded_removal_waits_for_both_routers_and_middleware(self):
        f = SyntheticFixture()
        f.absence_pending[h.EVO_GUARD] = 2
        calls = 0
        def partially_removed(row):
            nonlocal calls
            if row.path == h.EVO_GUARD:
                calls += 1
                routers = copy.deepcopy(row.routers)
                middleware = copy.deepcopy(row.middlewares)
                if calls == 1:
                    routers.pop('kan140-evolution-maintenance-http@file', None)
                elif calls == 2:
                    routers.pop('kan140-evolution-maintenance-http@file', None)
                    routers.pop('kan140-evolution-maintenance-https@file', None)
                    self.assertIn('kan140-evolution-maintenance-owner@file', middleware)
                return replace(row, routers=routers, middlewares=middleware)
            return row
        f.absence_edit = partially_removed
        f.exercise.run()
        self.assertEqual(calls, 3)
        self.assertEqual(f.delete_attempts, {h.EVO_GUARD: 1, m.GUARD: 1})

    def test_absence_wrong_owner_stale_proof_proxy_partial_error_never_retried(self):
        for mode in ('owner', 'entry', 'path', 'proxy', 'stale', 'ack', 'foreign-header', 'error', 'slow'):
            with self.subTest(mode=mode):
                f = SyntheticFixture()
                f.absence_pending[h.EVO_GUARD] = 2
                def invalid(row):
                    if mode == 'owner': return replace(row, owner='b' * 32)
                    if mode == 'entry': return replace(row, entry=replace(row.entry, revision='stale'))
                    if mode == 'path': return replace(row, path=m.GUARD)
                    if mode == 'proxy': return replace(row, proxy_id='c' * 64)
                    if mode == 'stale': return replace(row, observed_at=f.now - 1)
                    if mode == 'ack': return True
                    if mode == 'error': raise TimeoutError('SYNTHETIC partial transport output')
                    if mode == 'slow':
                        f.now += 1
                        return row
                    middleware = copy.deepcopy(row.middlewares)
                    middleware['kan140-evolution-maintenance-owner@file']['headers'][
                        'customResponseHeaders'][m.HEADER] = 'b' * 32
                    return replace(row, middlewares=middleware)
                f.absence_edit = invalid
                with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                    f.exercise.run()
                self.assertEqual(f.absence_calls, [h.EVO_GUARD])
                self.assertEqual(f.delete_attempts, {h.EVO_GUARD: 1})
                self.assertIn(m.GUARD, f.harness.store.files)
                self.assertFalse(any(verb == 'start' for verb, _ in f.commands))

    def test_fresh_combined_absence_required_before_restore(self):
        for pending in (2, 100):
            with self.subTest(pending=pending):
                f = SyntheticFixture()
                remaining = pending
                def late_evo(row):
                    nonlocal remaining
                    if f.exercise.phase == 'release-convergence' and remaining:
                        remaining -= 1
                        # File absent, but an old loaded Evo middleware is still
                        # present in the same fresh snapshot as absent admin.
                        middleware = copy.deepcopy(row.middlewares)
                        middleware['kan140-evolution-maintenance-owner@file'] = dict(
                            headers=dict(customResponseHeaders={m.HEADER: f.scope.owner}),
                            status='enabled')
                        return replace(row, middlewares=middleware)
                    return row
                f.absence_edit = late_evo
                if pending == 2:
                    f.exercise.run()
                    self.assertEqual(remaining, 0)
                else:
                    with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                        f.exercise.run()
                    self.assertFalse(any(verb == 'start' for verb, _ in f.commands))
                    self.assertEqual(f.release_journal.value['deleted'], ['evo', 'admin'])
                self.assertEqual(f.delete_attempts, {h.EVO_GUARD: 1, m.GUARD: 1})

    def test_ambiguous_delete_does_not_poll_or_repeat_and_stale_success_never_deletes(self):
        f = SyntheticFixture()
        f.harness.store.fail_after = 'guard-delete'
        with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
            f.exercise.run()
        self.assertEqual(f.delete_attempts, {h.EVO_GUARD: 1, m.GUARD: 1})
        self.assertEqual(f.absence_calls, [h.EVO_GUARD])
        self.assertEqual(f.release_journal.value['deleted'], ['evo'])
        self.assertFalse(any(verb == 'start' for verb, _ in f.commands))
        f = SyntheticFixture()
        commit = e.TwoPhaseRelease.commit
        def stale(instance, proof):
            return commit(instance, replace(proof,
                verification=replace(proof.verification, journal_revision='stale')))
        with patch.object(e.TwoPhaseRelease, 'commit', stale):
            with self.assertRaisesRegex(m.Rejected, 'manual-reconcile'):
                f.exercise.run()
        self.assertEqual(f.delete_attempts, {})
        self.assertEqual(f.absence_calls, [])


if __name__ == '__main__':
    unittest.main()
