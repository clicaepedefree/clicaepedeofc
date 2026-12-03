"""Offline scope and routing-order regressions; every infrastructure input is a double."""
from contextlib import contextmanager
import threading
import unittest

import managed_lifecycle as lifecycle
from managed_lifecycle_test import Harness


class ScopeTests(unittest.TestCase):
    def counted(self):
        h = Harness()
        original = h.backup.locked
        entries = []
        @contextmanager
        def counted(path):
            with original(path):
                entries.append('acquire')
                try:
                    yield
                finally:
                    entries.append('release')
        h.backup.locked = counted
        return h, entries

    def test_one_lock_covers_route_work_cutover_and_explicit_recovery(self):
        h, entries = self.counted()
        with h.c.operation_scope():
            self.assertTrue(h.files.held)
            h.c.cutover()
            self.assertEqual(entries, ['acquire'])
            self.assertTrue(h.files.held)
            h.data = 'newer-managed-data'
            h.c.recover()
            self.assertEqual(entries, ['acquire'])
            self.assertTrue(h.files.held)
        self.assertEqual(entries, ['acquire', 'release'])
        self.assertFalse(h.files.held)

    def test_nested_scope_rejects_before_reacquiring_lock(self):
        h, entries = self.counted()
        with h.c.operation_scope():
            with self.assertRaisesRegex(lifecycle.Rejected, 'operation-scope-active'):
                with h.c.operation_scope():
                    self.fail('nested scope')
            self.assertEqual(entries, ['acquire'])
        self.assertEqual(entries, ['acquire', 'release'])

    def test_exception_unwinds_scope_and_next_scope_acquires_again(self):
        h, entries = self.counted()
        with self.assertRaisesRegex(RuntimeError, 'scope-test'):
            with h.c.operation_scope():
                raise RuntimeError('scope-test')
        with h.c.operation_scope():
            self.assertTrue(h.files.held)
        self.assertEqual(entries, ['acquire', 'release', 'acquire', 'release'])

    def test_cross_thread_use_rejects_without_mutating(self):
        h, entries = self.counted()
        errors = []
        def other():
            try:
                h.c.cutover()
            except BaseException as error:
                errors.append(error)
        with h.c.operation_scope():
            thread = threading.Thread(target=other, daemon=True)
            thread.start()
            thread.join(2)
            self.assertFalse(thread.is_alive())
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], lifecycle.Rejected)
            self.assertEqual(str(errors[0]), 'operation-scope-thread')
            self.assertEqual(h.files.values, {})
            self.assertEqual(entries, ['acquire'])

    def test_recursive_lifecycle_call_is_rejected_without_new_lock(self):
        h, entries = self.counted()
        def recursive():
            with self.assertRaisesRegex(lifecycle.Rejected, 'lifecycle-operation-active'):
                h.c.cutover()
        h.c.before_deploy = recursive
        h.c.cutover()
        self.assertEqual(entries, ['acquire', 'release'])

    def test_restore_routing_hook_runs_locked_before_any_rollback_resume(self):
        h = Harness()
        h.c.cutover()
        observed = []
        def routes():
            self.assertTrue(h.files.held)
            self.assertFalse(h.enabled)
            self.assertEqual(h.files.events[-1], 'restore-routing-before-resume-intent')
            self.assertTrue(all(h.c.rollback_service(r, h.c.state['rollback_services'])
                                ['Spec']['Mode']['Replicated']['Replicas'] == 0 for r in lifecycle.ROLES))
            self.assertNotIn('resume-postgres-intent', h.files.events)
            observed.append('routes-restored')
            return True
        h.c.before_rollback_resume = routes
        h.data = 'newer-data'
        h.c.recover()
        self.assertEqual(observed, ['routes-restored'])
        self.assertLess(h.files.events.index('restore-routing-before-resume-done'),
                        h.files.events.index('resume-postgres-intent'))

    def test_unproved_routes_block_all_resumes_and_verified_reconcile_retries_only_hook(self):
        for value in (False, None, 1, {'ok': True}):
            with self.subTest(value=value):
                h = Harness()
                h.c.cutover()
                h.data = 'newer-data'
                h.c.before_rollback_resume = lambda: value
                with self.assertRaisesRegex(lifecycle.Rejected, 'rollback-routing-unproven'):
                    h.c.recover()
                self.assertNotIn('resume-postgres-intent', h.files.events)
                self.assertEqual(h.files.read('lifecycle.json')['phase'], 'restore-routing-before-resume-intent')
                copies = list(h.copies)
                h.c.before_rollback_resume = lambda: True
                h.c.reconcile_partial()
                self.assertEqual(h.copies, copies)
                self.assertEqual(h.files.read('ownership.json')['runtime'], 'swarm')

    def test_hook_exception_preserves_fence_and_prevents_resumes(self):
        h = Harness()
        h.c.cutover()
        def fail():
            raise lifecycle.Interrupted()
        h.c.before_rollback_resume = fail
        with self.assertRaises(lifecycle.Interrupted):
            h.c.recover()
        self.assertTrue(h.files.exists('managed'))
        self.assertNotIn('resume-postgres-intent', h.files.events)
        self.assertFalse(h.files.held)
