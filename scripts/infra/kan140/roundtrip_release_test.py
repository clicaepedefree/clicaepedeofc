"""Combined PREP, roundtrip and both scheduler releases over synthetic I/O."""
from dataclasses import replace
import time
import unittest

import maintenance_fence as m
import operational_exclusion as x
from operational_schedule_test import SyntheticWorld
from prepared_integration_test import PreparedWorld
import roundtrip_integration_test as integration
from roundtrip_release import Completion
from roundtrip_supervisor import Supervisor
import native_routing as nr


class World(SyntheticWorld):

    def manifest_setup(self, fx):
        super().manifest_setup(fx)
        fx.manifest.update(exercise_scope=x.RETURN_SCOPE, panel_source_kind='roundtrip',
                           returned_panel_sha256=m.sha(b'returned-inline'),
                           legacy_route_sha256=nr.digest(nr_test_route()),
                           instance_ids_sha256='a'*64)


def nr_test_route():
    return integration.Memory().route


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.w = w = PreparedWorld(world=World, all_active=True)
        self.f = f = w.f
        proof = w.prepare()
        self.t = t = integration.RoundtripIntegrationTests()
        t.setUp()
        f.lock.backup, f.lock.runtime = t.h.backup, t.h.runtime

        self.expected = 'a'*64

        def public(ids, cid):
            f.fx.content = 'returned-inline'
            return ids == 'a'*64 and cid == 'f'*64 and t.verify_return()

        def factory():
            self.assertTrue(f.lock.held())
            t.h.files.held = True
            return Supervisor(t.operator, lock=f.lock, owner=f.scope.owner,
                              policy_sha256=f.scope.pins.policy_sha256,
                              route_sha256=nr.digest(t.original), deadline=time.monotonic()+60,
                              instance_ids_sha256=self.expected, verify_public_return=public)

        complete = self.complete = Completion(f.scope, f.lock, proof, w.env.preparation.verify_reference,
            factory, lambda: f.host_journal.value, t.store, f.supervision_check)
        f.host.complete = f.exclusion.complete = f.exercise.complete = complete
        f.exercise.release_bindings = replace(f.exercise.release_bindings, completion_check=complete)

    def test_full_return(self):
        proof = self.w.world.run()
        self.assertTrue(proof.completion_id.startswith('roundtrip-'))
        self.assertEqual(self.f.host_journal.value['stage'], 'restored')
        self.assertEqual(self.f.release_journal.value['stage'], 'released')
        self.assertEqual(self.f.harness.timers.states, self.w.original)
        self.assertEqual(self.t.h.copied['rollback'], 'current-managed-data')
        self.assertEqual(len([u for action,u in self.f.commands if action == 'start']), 9)
        self.assertTrue(self.complete(proof))

    def test_mismatched_instance_rejected_before_cut(self):
        self.expected = 'b'*64
        with self.assertRaises(m.Rejected):
            self.w.world.run()
        self.assertTrue(self.complete.used)
        self.assertFalse(self.t.api.calls)
        self.assertFalse(self.f.delete_attempts)

    def test_real_panel_check_rejects_wrong_returned_source(self):
        from operational_schedule import Environment
        from unittest.mock import patch
        env, f = self.w.env, self.f
        env.proxy, env.api = f.fx.proxy, f.fx.api
        env.loaded = f.loaded_config
        env.evidence_bytes = lambda path: nr_test_route()
        with patch('operational_completion.LEGACY_SHA', nr.digest(nr_test_route())):
            self.assertTrue(Environment.static_panel(env))
            self.w.world.run()
            env.complete = self.complete
            self.assertTrue(Environment.static_panel(env))
            f.fx.content = 'approved-inline'
            with self.assertRaisesRegex(m.Rejected, 'environment-panel-fixture'):
                Environment.static_panel(env)

    def test_no_cut_authorization_cannot_trigger_return(self):
        from maintenance_entry import run_environment
        from unittest.mock import Mock
        env = self.w.env
        env.execute = Mock()
        for mode, granted in (('Execute', True), ('Roundtrip', False)):
            result = run_environment(env, mode=mode, exclusive_window_confirmed=granted)
            self.assertEqual(result['status'], 'unproven')
        env.execute.assert_not_called()

    def test_changed_preparation_blocks_release(self):
        def changed():
            self.w.entry = replace(self.w.entry, revision='changed')
            return True
        self.t.verify_return = changed
        with self.assertRaises(m.Rejected):
            self.w.world.run()
        self.assertFalse(self.f.delete_attempts)
        self.assertFalse(any(a == 'start' for a,_ in self.f.commands))

    def test_replaced_writer_stops_next_timer(self):
        f = self.f
        runner = f.exercise.release_bindings.runner
        def start(action, unit):
            runner(action, unit)
            self.t.h.sdk.items['f'*64]['RestartCount'] = 1
        f.exercise.release_bindings = replace(f.exercise.release_bindings, runner=start)
        with self.assertRaises(m.Rejected):
            self.w.world.run()
        self.assertEqual([u for action,u in f.commands if action == 'start'], [m.TIMERS[0]])

    def test_rejected_public_proof_never_releases(self):
        self.t.verify_return = lambda: False
        with self.assertRaises(m.Rejected):
            self.w.world.run()
        self.assertFalse(self.f.delete_attempts)
        self.assertFalse(any(a == 'start' for a,_ in self.f.commands))
