"""OFFLINE contract doubles only: no infrastructure or production proof.

The scope double models Coordinator's reusable lock contract, not OS flock.
Actual continuous backup.lock and finish_rollback placement are lifecycle tests.
"""
import copy
from contextlib import contextmanager
from types import SimpleNamespace
import unittest

import migration_operator as op


SHA = 'a' * 64


class OfflineCoordinator:
    def __init__(self, events):
        self.events = events
        self.locked = False
        self.before_deploy = None
        self.before_rollback_resume = None
        self.gates = lambda: op.REQUIRED_GATES
        self.workload_check = lambda item: None
        self.source_freshness = lambda *args, **kwargs: None
        self.target_continuity = SimpleNamespace(capture=lambda: None, verify=lambda: None)
        self.failure = None
        self.blocked = None

    @contextmanager
    def operation_scope(self):
        assert not self.locked, 'nested outer scope'
        self.locked = True
        self.events.append('lock-acquire')
        try:
            yield
        finally:
            self.events.append('lock-release')
            self.locked = False

    @contextmanager
    def _locked(self):
        if self.locked:
            yield
        else:
            with self.operation_scope():
                yield

    def mark(self, name):
        assert self.locked, 'operation outside continuous scope'
        self.events.append(name)
        if self.failure == name:
            raise RuntimeError(name)

    def cutover(self):
        with self._locked():
            self.mark('cutover')
            self.before_deploy()
            self.mark('deploy')
            return {'runtime': 'compose', 'generation': 2, 'routing_included': False}

    def rollback(self, method):
        with self._locked():
            self.mark(method)
            if self.blocked:
                raise op.Rejected(self.blocked)
            self.mark('managed-stop-and-data-proof')
            if self.before_rollback_resume() is not True:
                raise op.Rejected('before-rollback-resume-unproven')
            self.mark('resume')
            return {'runtime': 'swarm', 'generation': 3, 'routing_included': False}

    def recover(self):
        return self.rollback('recover')

    def reconcile_partial(self):
        return self.rollback('reconcile_partial')


class OfflineRouting:
    def __init__(self, coordinator):
        self.c = coordinator
        self.fence = lambda: True
        self.read_domains = lambda: []
        self.rollback_result = copy.deepcopy(op.ROLLBACK_RESULT)

    def begin(self, sha):
        assert sha == SHA
        self.c.mark('begin')

    def gated(self, name, gate):
        self.c.mark(name)
        if gate() is not True:
            raise op.Rejected(name + '-proof-failed')

    def registerNative(self, gate):
        self.gated('registerNative', gate)

    def cutLegacy(self, gate):
        self.gated('cutLegacy', gate)

    def verifyNative(self, gate):
        self.gated('verifyNative', gate)
        return {'phase': 'native-external-gate-passed', 'external_verified': True}

    def rollbackRoutes(self, gate):
        self.gated('rollbackRoutes', gate)
        return self.rollback_result


class MigrationOperatorOfflineTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.c = OfflineCoordinator(self.events)
        self.r = OfflineRouting(self.c)
        self.proofs = {}
        for name in ('before_deploy', 'native_preproof', 'public_postproof', 'managed_quiesced'):
            self.proofs[name] = self.proof(name)

    def proof(self, name, result=True):
        def collect():
            self.c.mark('proof-' + name)
            return result
        return collect

    def operator(self):
        return op.MigrationOperator(coordinator=self.c, routing=self.r, **self.proofs)

    def test_cutover_order_and_one_continuous_scope(self):
        result = self.operator().cutover(SHA)
        self.assertEqual(self.events, [
            'lock-acquire', 'begin', 'cutover', 'registerNative', 'proof-before_deploy',
            'deploy', 'cutLegacy', 'proof-native_preproof', 'verifyNative',
            'proof-public_postproof', 'lock-release'])
        self.assertTrue(result['routing']['external_verified'])
        self.assertNotIn('production_ready', result)

    def test_explicit_rollback_routes_before_any_resume(self):
        for method in ('recover', 'reconcile_partial'):
            with self.subTest(method=method):
                self.setUp()
                result = getattr(self.operator(), method)()
                self.assertEqual(result['runtime'], 'swarm')
                self.assertEqual(self.events, [
                    'lock-acquire', method, 'managed-stop-and-data-proof',
                    'rollbackRoutes', 'proof-managed_quiesced', 'resume', 'lock-release'])

    def test_missing_dependency_fails_before_hooks_or_routing(self):
        cases = [('coordinator', name) for name in (
            'operation_scope', 'cutover', 'recover', 'reconcile_partial', 'gates',
            'workload_check', 'source_freshness', 'target_continuity')]
        cases += [('routing', name) for name in (
            'begin', 'registerNative', 'cutLegacy', 'verifyNative', 'rollbackRoutes',
            'fence', 'read_domains')]
        for owner, name in cases:
            with self.subTest(owner=owner, name=name):
                self.setUp()
                setattr(self.c if owner == 'coordinator' else self.r, name, None)
                with self.assertRaises(op.Rejected):
                    self.operator()
                self.assertIsNone(self.c.before_deploy)
                self.assertIsNone(self.c.before_rollback_resume)
                self.assertEqual(self.events, [])

    def test_each_target_method_is_mandatory(self):
        for name in ('capture', 'verify'):
            with self.subTest(name=name):
                self.setUp()
                setattr(self.c.target_continuity, name, None)
                with self.assertRaises(op.Rejected):
                    self.operator()
                self.assertEqual(self.events, [])

    def test_all_proof_callbacks_are_required_even_for_recovery(self):
        for name in self.proofs:
            for missing in (None, True, False, 'approved'):
                with self.subTest(name=name, missing=missing):
                    self.setUp()
                    self.proofs[name] = missing
                    with self.assertRaises(op.Rejected):
                        self.operator()
                    self.assertIsNone(self.c.before_deploy)
                    self.assertEqual(self.events, [])

    def test_missing_or_preexisting_hooks_are_not_overwritten(self):
        for name in ('before_deploy', 'before_rollback_resume'):
            for missing in (False, True):
                with self.subTest(name=name, missing=missing):
                    self.setUp()
                    original = lambda: True
                    if missing:
                        delattr(self.c, name)
                    else:
                        setattr(self.c, name, original)
                    with self.assertRaises(op.Rejected):
                        self.operator()
                    if not missing:
                        self.assertIs(getattr(self.c, name), original)
                    other = 'before_deploy' if name == 'before_rollback_resume' else 'before_rollback_resume'
                    self.assertIsNone(getattr(self.c, other))
                    self.assertEqual(self.events, [])

    def test_changed_dependencies_are_rechecked_before_every_operation(self):
        for method in ('cutover', 'recover', 'reconcile_partial'):
            for name in ('workload_check', 'source_freshness', 'before_rollback_resume'):
                with self.subTest(method=method, name=name):
                    self.setUp()
                    operator = self.operator()
                    setattr(self.c, name, None)
                    with self.assertRaises(op.Rejected):
                        getattr(operator, method)(*([SHA] if method == 'cutover' else []))
                    self.assertEqual(self.events, [])

    def test_invalid_hash_does_not_begin(self):
        operator = self.operator()
        for value in (None, '', 'A' * 64, 'a' * 63, 'a' * 64 + '\n'):
            with self.subTest(value=value), self.assertRaises(op.Rejected):
                operator.cutover(value)
        self.assertEqual(self.events, [])

    def test_failed_proofs_stop_at_the_boundary_without_auto_recovery(self):
        forbidden = {'before_deploy': 'deploy', 'native_preproof': 'verifyNative',
                     'public_postproof': 'resume'}
        for name in forbidden:
            for result in (False, None, 1, {'approved': True}):
                with self.subTest(name=name, result=result):
                    self.setUp()
                    self.proofs[name] = self.proof(name, result)
                    with self.assertRaises(op.Rejected):
                        self.operator().cutover(SHA)
                    self.assertNotIn(forbidden[name], self.events)
                    self.assertNotIn('recover', self.events)
                    self.assertNotIn('rollbackRoutes', self.events)
                    self.assertEqual(self.events[-1], 'lock-release')

    def test_each_failure_propagates_without_retry_or_recovery(self):
        for step in ('begin', 'cutover', 'registerNative', 'deploy', 'cutLegacy',
                     'verifyNative', 'proof-before_deploy', 'proof-native_preproof',
                     'proof-public_postproof'):
            with self.subTest(step=step):
                self.setUp()
                self.c.failure = step
                with self.assertRaisesRegex(RuntimeError, '^' + step + '$'):
                    self.operator().cutover(SHA)
                self.assertEqual(self.events.count(step), 1)
                self.assertNotIn('recover', self.events)
                self.assertNotIn('rollbackRoutes', self.events)
                self.assertFalse(self.c.locked)

    def test_rollback_result_requires_exact_types_fields_and_values(self):
        invalid = [None, True, {}, {**op.ROLLBACK_RESULT, 'old_restarted': 0},
                   {**op.ROLLBACK_RESULT, 'data_rollback_proven': 0},
                   {**op.ROLLBACK_RESULT, 'old_restarted': True},
                   {**op.ROLLBACK_RESULT, 'data_rollback_proven': True},
                   {**op.ROLLBACK_RESULT, 'phase': 'done'},
                   {**op.ROLLBACK_RESULT, 'extra': True}]
        for method in ('recover', 'reconcile_partial'):
            for result in invalid:
                with self.subTest(method=method, result=result):
                    self.setUp()
                    self.r.rollback_result = result
                    with self.assertRaises(op.Rejected):
                        getattr(self.operator(), method)()
                    self.assertNotIn('resume', self.events)
                    self.assertEqual(self.events.count('rollbackRoutes'), 1)
                    self.assertEqual(self.events[-1], 'lock-release')

    def test_managed_quiescence_failure_or_exception_blocks_resume(self):
        for method in ('recover', 'reconcile_partial'):
            for result in (False, None, 1):
                with self.subTest(method=method, result=result):
                    self.setUp()
                    self.proofs['managed_quiesced'] = self.proof('managed_quiesced', result)
                    with self.assertRaises(op.Rejected):
                        getattr(self.operator(), method)()
                    self.assertNotIn('resume', self.events)
            self.setUp()
            self.c.failure = 'rollbackRoutes'
            with self.assertRaisesRegex(RuntimeError, 'rollbackRoutes'):
                getattr(self.operator(), method)()
            self.assertNotIn('resume', self.events)

    def test_legacy_and_incomplete_data_rejections_remain_blocked(self):
        for reason in ('manual-reconciliation-required', 'rollback-copy-unproven',
                       'partial-recovery-unproven'):
            for method in ('recover', 'reconcile_partial'):
                with self.subTest(reason=reason, method=method):
                    self.setUp()
                    self.c.blocked = reason
                    with self.assertRaisesRegex(op.Rejected, reason):
                        getattr(self.operator(), method)()
                    self.assertNotIn('rollbackRoutes', self.events)
                    self.assertNotIn('resume', self.events)


class RealCompositionOfflineTests(unittest.TestCase):
    """Real Coordinator + Routing, exclusively in-memory infrastructure doubles."""

    def setup_composition(self, *, before_result=True, post_result=True):
        import native_routing as nr
        from managed_lifecycle_test import Harness
        from native_routing_test import API, Memory

        h, api, store = Harness(), API(), Memory()
        locks = []
        original = h.backup.locked

        @contextmanager
        def counted(root):
            with original(root):
                locks.append('acquire')
                try:
                    yield
                finally:
                    locks.append('release')

        h.backup.locked = counted
        workload_checks = []
        h.c.workload_check = lambda item: workload_checks.append(item['Id'])

        def fenced():
            self.assertTrue(h.files.held)
            return True  # Offline writer-fence double, never external evidence.

        routing = nr.Routing(api, store, api.read, domain_id='kan140-offline-test', fence=fenced,
                             proxy_cleanup=lambda domain: fenced())  # Offline cleanup double only.

        def before():
            fenced()
            self.assertEqual(h.source, h.compose)
            self.assertFalse(h.enabled)
            self.assertIn('cutover', h.copied)
            self.assertNotIn('deployComposeService', h.calls)
            return before_result

        def native():
            fenced()
            self.assertTrue(h.c.verify_compose())
            self.assertTrue(workload_checks)
            self.assertEqual(h.calls.count('deployComposeService'), 1)
            return True  # Offline native backend/proxy proof double.

        def public():
            fenced()
            self.assertFalse(any(key in nr.decode(store.route)['http']['routers']
                                 for key in nr.SELECTORS))
            return post_result  # Offline external HTTPS proof double.

        def quiesced():
            fenced()
            self.assertFalse(h.enabled)
            h.c.quiescent(set(h.runtime.VOLUMES.values()))
            self.assertIn('rollback', h.copied)
            self.assertFalse(any(event.startswith('resume-') for event in h.files.events))
            return True

        operator = op.MigrationOperator(coordinator=h.c, routing=routing,
            before_deploy=before, native_preproof=native, public_postproof=public,
            managed_quiesced=quiesced)
        return h, api, store, locks, operator

    def test_actual_classes_share_scope_and_restore_routes_before_resume(self):
        import native_routing as nr

        h, api, store, locks, operator = self.setup_composition()
        result = operator.cutover(nr.digest(store.route))
        self.assertTrue(result['routing']['external_verified'])
        self.assertEqual(locks, ['acquire', 'release'])
        h.data = 'current-offline-managed-data'
        operator.recover()
        self.assertEqual(locks, ['acquire', 'release', 'acquire', 'release'])
        self.assertEqual(api.calls, ['createDomain', 'destroyDomain'])
        self.assertTrue(nr.decode(store.record)['restored'])
        self.assertEqual(h.copied['rollback'], h.data)
        route_done = h.files.events.index('restore-routing-before-resume-done')
        resumes = [i for i, event in enumerate(h.files.events) if event.startswith('resume-')]
        self.assertTrue(resumes)
        self.assertTrue(all(route_done < i for i in resumes))

    def test_actual_gate_collector_missing_evidence_cannot_begin_routing(self):
        import native_routing as nr

        h, api, store, locks, operator = self.setup_composition()
        existing_collector = h.c.gates
        calls = []

        def stale_evidence():
            self.assertTrue(h.files.held)
            calls.append('collect')
            return existing_collector() - {'workers-paused'}

        h.c.gates = stale_evidence
        original_route = store.route
        with self.assertRaisesRegex(op.Rejected, 'external-gates-unproven'):
            operator.cutover(nr.digest(store.route))
        self.assertEqual(calls, ['collect'])
        self.assertIsNone(store.record)
        self.assertEqual(store.route, original_route)
        self.assertEqual(store.writes, [])
        self.assertEqual(api.calls, [])
        self.assertEqual(h.files.events, [])
        self.assertEqual(locks, ['acquire', 'release'])

    def test_actual_gate_collector_exception_cannot_begin_routing(self):
        import native_routing as nr

        h, api, store, locks, operator = self.setup_composition()
        calls = []

        def unavailable_evidence():
            self.assertTrue(h.files.held)
            calls.append('collect')
            raise RuntimeError('offline-evidence-unavailable')

        h.c.gates = unavailable_evidence
        original_route = store.route
        with self.assertRaisesRegex(RuntimeError, 'offline-evidence-unavailable'):
            operator.cutover(nr.digest(store.route))
        self.assertEqual(calls, ['collect'])
        self.assertIsNone(store.record)
        self.assertEqual(store.route, original_route)
        self.assertEqual(store.writes, [])
        self.assertEqual(api.calls, [])
        self.assertEqual(h.files.events, [])
        self.assertEqual(locks, ['acquire', 'release'])

    def test_actual_legacy_state_cannot_be_recovered_after_failed_registration_gate(self):
        import native_routing as nr

        h, api, store, locks, operator = self.setup_composition(before_result=False)
        with self.assertRaisesRegex(nr.Rejected, 'before-deploy-gate-required'):
            operator.cutover(nr.digest(store.route))
        with self.assertRaisesRegex(op.Rejected, 'manual-reconciliation-required'):
            operator.recover()
        self.assertEqual(api.calls, [])
        self.assertNotIn('rollback', h.copied)
        self.assertEqual(locks, ['acquire', 'release', 'acquire', 'release'])

    def test_actual_failed_public_gate_does_not_automatically_recover(self):
        import native_routing as nr

        h, api, store, locks, operator = self.setup_composition(post_result=False)
        with self.assertRaisesRegex(nr.Rejected, 'external-native-gate-required'):
            operator.cutover(nr.digest(store.route))
        self.assertEqual(api.calls, ['createDomain'])
        self.assertFalse(nr.decode(store.record)['external_verified'])
        self.assertNotIn('rollback', h.copied)
        self.assertEqual(locks, ['acquire', 'release'])


if __name__ == '__main__':
    unittest.main()
