"""Real migration controllers over synthetic host and panel I/O only."""
from contextlib import contextmanager
import unittest

from managed_lifecycle_test import Harness
from migration_operator import MigrationOperator
import native_routing as nr
from native_routing_test import API, Memory


class RoundtripIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.h = h = Harness()
        self.api, self.store = API(), Memory()
        self.original = self.store.route
        self.events = []
        self.proxy_clean = True
        locked = h.backup.locked

        @contextmanager
        def observed_lock(path):
            self.events.append('acquire')
            try:
                with locked(path):
                    yield
            finally:
                self.events.append('release')

        h.backup.locked = observed_lock
        h.c.workload_check = self.workload
        self.routing = nr.Routing(self.api, self.store, self.api.read,
                                  domain_id='kan140-native-evo', fence=lambda: h.files.held,
                                  proxy_cleanup=self.cleanup_proxy)
        self.operator = MigrationOperator(
            coordinator=h.c, routing=self.routing, before_deploy=self.before_deploy,
            native_preproof=self.preproof, public_postproof=self.postproof,
            managed_quiesced=self.quiesced)

    def workload(self, item):
        self.assertTrue(self.h.files.held)
        role = item['Config']['Labels']['com.docker.compose.service']
        self.assertEqual(item['Config']['Image'], self.h.compose['services'][role]['image'])
        return True

    def before_deploy(self):
        self.assertTrue(self.h.files.held)
        self.assertEqual(self.h.copies, ['cutover'])
        self.assertNotIn('deployComposeService', self.h.calls)
        self.events.append('register')
        return True

    def preproof(self):
        self.assertTrue(self.h.files.held)
        self.assertEqual(self.h.owner['runtime'], 'compose')
        self.assertTrue(self.h.enabled)
        self.assertEqual(self.api.read(), [self.routing.domain])
        self.assertEqual(self.store.route, self.original)
        self.events.append('preproof')
        return True

    def postproof(self):
        self.assertTrue(self.h.files.held)
        routers = nr.decode(self.store.route)['http']['routers']
        self.assertTrue(set(nr.SELECTORS).isdisjoint(routers))
        self.h.data = 'current-managed-data'
        self.events.append('postproof')
        return True

    def quiesced(self):
        h = self.h
        self.assertTrue(h.files.held)
        self.assertFalse(h.enabled)
        h.c.quiescent(set(h.runtime.VOLUMES.values()))
        self.assertTrue(nr.decode(self.store.record)['external_verified'])
        self.assertEqual(h.copied['rollback'], 'current-managed-data')
        for service in h.sdk.services.values():
            self.assertEqual(service['Spec']['Mode']['Replicated']['Replicas'], 0)
        self.events.append('quiesced')
        return True

    def cleanup_proxy(self, domain):
        self.assertTrue(self.h.files.held)
        self.assertEqual(domain, self.routing.domain)
        self.assertEqual(self.api.read(), [])
        self.events.append('cleanup')
        return self.proxy_clean

    def checkpoint(self, stage):
        self.assertTrue(self.h.files.held)
        self.events.append(stage)
        return True

    def verify_return(self):
        h = self.h
        self.assertTrue(h.files.held)
        self.assertEqual(self.store.route, self.original)
        self.assertTrue(nr.decode(self.store.record)['restored'])
        self.assertEqual(self.api.read(), [])
        self.assertEqual((h.owner['runtime'], h.owner['generation']), ('swarm', 3))
        self.assertEqual(h.owner['volumes'], h.runtime.SWARM_VOLUMES)
        self.assertTrue(h.c.rollback_healthy(h.c.state['rollback_services']))
        self.events.append('returned')
        return True

    def rehearse(self):
        return self.operator.rehearse(nr.digest(self.original), checkpoint=self.checkpoint,
                                      verify_return=self.verify_return)

    def supervised(self, verify=None):
        from operational_host import SharedLock
        from roundtrip_supervisor import Supervisor
        import time
        from pathlib import Path
        h = self.h
        h.backup.ROOT = Path('/var/lib/clicaepede/kan133')
        h.runtime._lock_depth = 0
        locked = h.backup.locked

        @contextmanager
        def tracked(path):
            with locked(path):
                h.runtime._lock_depth = 1
                try:
                    yield
                finally:
                    h.runtime._lock_depth = 0

        h.backup.locked = tracked
        lock = SharedLock(h.backup, h.runtime, ownership_check=lambda: h.files.held)
        with lock.acquire(timeout=1):
            sup = Supervisor(self.operator, lock=lock, owner='a'*32, policy_sha256='b'*64,
                             route_sha256=nr.digest(self.original), deadline=time.monotonic()+60,
                             verify_public_return=verify or (lambda cid: cid == 'f'*64 and self.verify_return()))
            result = sup.run()
            with self.assertRaisesRegex(RuntimeError, 'roundtrip-receipt-invalid'):
                sup.verify_completion(dict(result, generation=2))
            return result

    def test_supervised(self):
        import roundtrip_supervisor as rt
        result = self.supervised()
        record = self.h.files.read(rt.RECORD)
        self.assertEqual(tuple(e['stage'] for e in record['history']), rt.STEPS)
        self.assertEqual(result['receipt'], rt.lifecycle.digest(record))
        self.assertFalse(result['maintenance_released'])
        self.assertEqual(self.events.count('acquire'), 1)
        self.assertEqual(self.events.count('release'), 1)

    def test_return_not_confirmed(self):
        with self.assertRaisesRegex(RuntimeError, 'roundtrip-return-unproven'):
            self.supervised(lambda cid: False)
        self.assertEqual(self.h.files.read('roundtrip.json')['history'][-1]['stage'], 'return-published')

    def test_owner_corrupted_during_public_check(self):
        def corrupt(cid):
            self.verify_return()
            self.h.files.write('ownership.json', {})
            return True
        with self.assertRaisesRegex(RuntimeError, 'roundtrip-owner-drift'):
            self.supervised(corrupt)

    def test_replacement_after_public_check_blocks_receipt(self):
        def replace(cid):
            self.verify_return()
            item = self.h.sdk.items.pop(cid)
            item['Id'] = 'b'*64
            self.h.sdk.items[item['Id']] = item
            return True
        with self.assertRaisesRegex(RuntimeError, 'roundtrip-proof-drift'):
            self.supervised(replace)

    def test_journal_cannot_be_reused(self):
        self.h.files.values['roundtrip.json'] = {}
        with self.assertRaisesRegex(RuntimeError, 'roundtrip-existing'):
            self.supervised()
        self.assertEqual(self.api.calls, [])

    def test_current_data_and_routes_return_under_one_lock(self):
        result = self.rehearse()
        self.assertFalse(self.h.files.held)
        self.assertIs(result['return_verified'], True)
        self.assertEqual(self.events, [
            'acquire', 'cutover-intent', 'register', 'preproof', 'postproof',
            'compose-verified', 'return-intent', 'quiesced', 'cleanup',
            'return-published', 'returned', 'return-verified', 'release'])
        self.assertEqual(self.api.calls, ['createDomain', 'destroyDomain'])
        self.assertEqual(self.store.writes.count('route'), 2)
        self.assertEqual(self.h.calls.count('deployComposeService'), 1)
        self.assertEqual(self.h.copied, {'cutover': 'legacy-data', 'rollback': 'current-managed-data'})

    def test_unproven_proxy_cleanup_blocks_resume_after_domain_deletion(self):
        self.proxy_clean = False
        with self.assertRaisesRegex(nr.Rejected, 'proxy-cleanup-unproven'):
            self.rehearse()
        self.assertFalse(self.h.files.held)
        self.assertEqual(self.events, [
            'acquire', 'cutover-intent', 'register', 'preproof', 'postproof',
            'compose-verified', 'return-intent', 'quiesced', 'cleanup', 'release'])
        self.assertEqual(self.api.calls, ['createDomain', 'destroyDomain'])
        self.assertFalse(nr.decode(self.store.record)['restored'])
        self.assertEqual(self.store.writes.count('route'), 1)
        self.assertEqual(self.h.files.read('ownership.json')['state'], 'recovering')
        self.assertFalse(self.h.enabled)
        self.assertFalse(any(item['State']['Running'] for item in self.h.sdk.items.values()))


if __name__ == '__main__':
    unittest.main()
