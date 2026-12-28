"""Offline doubles only; never imports credentials or constructs a network client."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import subprocess
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parents[3]
sys.dont_write_bytecode = True
import operational_proofs as p


class ProofTests(unittest.TestCase):
    def setUp(self):
        self.items = {}
        for index, role in enumerate(p.managed.ROLES):
            self.items[role] = {'Id': str(index + 1) * 64,
                'Config': {'Labels': {'com.docker.compose.project': p.lifecycle.PROJECT,
                                     'com.docker.compose.service': role}},
                'Mounts': [], 'HostConfig': {'RestartPolicy': {'Name': 'no'}},
                'State': {'Running': True, 'Restarting': False, 'Health': {'Status': 'healthy'}}}
        self.copy = [{'digest': 'a' * 64, 'entries': 1, 'bytes': 0} for _ in range(3)]
        compose = {'services': {r: {'image': 'image-' + r} for r in self.items}}
        self.state = {'stage': {'compose': compose, 'source_sha256': 'b' * 64, 'mount_hashes': {}},
                      'cutover_copy': self.copy}
        self.c = NS(_scope_owner=threading.current_thread(), clock=time.monotonic,
            end=time.monotonic() + 300, state=self.state, gates=Mock(return_value=p.lifecycle.REQUIRED_GATES),
            validate_stage=Mock(), quiet_check=Mock(return_value=True), idle=Mock(), swarm_zero=Mock(return_value=True), quiescent=Mock(),
            copy_proven=Mock(), source_freshness=Mock(side_effect=lambda rows, **kw: copy.deepcopy(rows)),
            verify_compose=Mock(return_value=True), validate_managed=Mock(), verify_rollback_targets=Mock())
        self.runtime = NS(ROOT=Path('/runtime'), VOLUMES={r: 'managed-' + r for r in self.items})
        self.runtime.load = Mock(return_value={'schema': 1, 'state': 'active', 'runtime': 'compose',
            'generation': 2, 'project': p.lifecycle.PROJECT,
            'source': {'path': str(self.runtime.ROOT / 'compose.json'), 'sha256': 'b' * 64},
            'services': {r: 'image-' + r for r in self.items}, 'volumes': self.runtime.VOLUMES, 'mount_hashes': {}})
        self.enabled = True
        self.api = NS(call=Mock(side_effect=lambda op, payload:
            {'enabled': self.enabled} if op == 'inspectComposeService' else []))
        self.engine = NS(inventory=Mock(side_effect=lambda: copy.deepcopy(list(self.items.values()))))
        self.routing = NS(fence=Mock(return_value=True), domain={'id': 'domain'},
            _domains=Mock(return_value={'id': 'domain'}), protected={},
            store=NS(read_route=Mock(return_value=b'{}')))
        self.direct = {'missing_status': 401, 'invalid_status': 401, 'valid_status': 200,
                       'instance_count': 0, 'instance_ids_sha256': 'c' * 64}
        self.docker = NS(run=Mock(side_effect=lambda *a: NS(stdout=json.dumps(self.direct).encode())),
                         data=Mock(return_value=[{'Id': 'image-id'}]))
        def row(**values):
            return dict(schema=1, observed_at_ns=time.time_ns(), **values)
        self.external = NS(
            verify_create_domain_pin=Mock(side_effect=lambda pin: row(pin=pin, workloads_started=0)),
            verify_domain_backend=Mock(side_effect=lambda h, d, e: row(host=h, domain_id=d,
                evolution_id=e, router_count=2, backend_count=1, alias_count=1, access_guard_count=4)))
        self.public = NS(verify_public=Mock(side_effect=lambda h, d, e, digest: row(host=h, domain_id=d,
            evolution_id=e, missing_status=401, invalid_status=401, valid_status=200,
            redirect_status=308, tls_valid=True, backend_attributed=True,
            instance_ids_sha256='c' * 64, denied_count=4)))
        self.c.engine, self.c.runtime, self.c.api = self.engine, self.runtime, self.api
        self.proofs = p.LiveProofs(self.c, self.routing, self.docker, self.engine, self.runtime,
            self.api, self.external, [{'name': 'migration', 'checksum': 'd' * 64}], self.public,
            create_domain_pin='e' * 64)
        for target, kwargs in (
            ('preparation.service_record', {'side_effect': lambda record: record}),
            ('preparation.source_matches', {}), ('preparation.actions_terminal', {'return_value': True}),
            ('workload_contract.validate', {}),
            ('migration_contract.observe', {'return_value': {'status': 'pass', 'image_origin_verified': True}}),
            ('native_routing.validate_route', {'return_value': {}})):
            mocker = patch('operational_proofs.' + target, **kwargs)
            mocker.start()
            self.addCleanup(mocker.stop)
        # Effective contract is tested separately with its exact inspection inputs.
        self.proofs.workload_check = Mock()

    def test_all_four_callbacks_and_no_mutating_commands(self):
        self.enabled = False
        self.assertIs(self.proofs.before_deploy(), True)
        self.enabled = True
        self.assertIs(self.proofs.native_preproof(), True)
        self.assertIs(self.proofs.public_postproof(), True)
        self.enabled = False
        for item in self.items.values():
            item['State']['Running'] = False
        self.assertIs(self.proofs.managed_quiesced(), True)
        self.assertTrue(all(c.args[0] in ('inspectComposeService', 'listActions')
                            for c in self.api.call.call_args_list))
        self.assertTrue(all(c.args[0] == 'exec' for c in self.docker.run.call_args_list))

    def test_return_proof_checks_actual_swarm_instance_twice(self):
        self.enabled = False
        self.direct['instance_count'] = 1
        self.state['rollback_services'] = {'evolution': {'service_id': 'svc'}}
        self.items['evolution']['Config']['Labels'] = {'com.docker.swarm.service.id': 'svc'}
        self.c.rollback_healthy = Mock(return_value=True)
        self.routing.proxy_cleanup = Mock(return_value=True)
        self.assertTrue(self.proofs.public_return(self.public, 'c'*64, self.items['evolution']['Id']))
        self.assertEqual(self.c.rollback_healthy.call_count, 2)
        self.assertEqual(self.routing.proxy_cleanup.call_count, 2)
        with self.assertRaisesRegex(p.Rejected, 'return-instance-drift'):
            self.proofs.public_return(self.public, 'a'*64, self.items['evolution']['Id'])
        with self.assertRaisesRegex(p.Rejected, 'return-writer-drift'):
            self.proofs.public_return(self.public, 'c'*64, 'b'*64)
        self.public.verify_public.assert_called_once()

    def test_before_deploy_rejects_diverged_copy(self):
        self.enabled = False
        self.c.source_freshness.side_effect = lambda *a, **k: []
        with self.assertRaisesRegex(p.Rejected, 'cutover-copy-diverged'):
            self.proofs.before_deploy()

    def test_before_deploy_rejects_old_writer(self):
        self.enabled = False
        self.c.swarm_zero.return_value = False
        with self.assertRaisesRegex(p.Rejected, 'legacy-not-zero'):
            self.proofs.before_deploy()

    def test_create_pin_cannot_be_acknowledgement(self):
        self.enabled = False
        self.external.verify_create_domain_pin.side_effect = None
        self.external.verify_create_domain_pin.return_value = True
        with self.assertRaisesRegex(p.Rejected, 'collector-schema'):
            self.proofs.before_deploy()

    def test_native_negative_evidence(self):
        for key, value in [('valid_status', 401), ('missing_status', True), ('instance_count', -1)]:
            with self.subTest(key=key), patch.dict(self.direct, {key: value}):
                with self.assertRaises(p.Rejected):
                    self.proofs.native_preproof()

    def test_proxy_negative_evidence(self):
        original = self.external.verify_domain_backend.side_effect
        for change in ({'observed_at_ns': 0}, {'alias_count': True}, {'backend_count': 2},
                       {'evolution_id': 'foreign'}, {'extra': 'untrusted'}):
            with self.subTest(change=change):
                self.external.verify_domain_backend.side_effect = lambda *a: {**original(*a), **change}
                with self.assertRaises(p.Rejected):
                    self.proofs.native_preproof()

    def test_public_rechecks_silence_after_roundtrip(self):
        self.c.quiet_check.side_effect = [True, False]
        with self.assertRaisesRegex(p.Rejected, 'provider-not-silent'):
            self.proofs.public_postproof()
        self.public.verify_public.assert_called_once()

    def test_public_rechecks_attribution_after_roundtrip(self):
        original = self.public.verify_public.side_effect
        def drift(*args):
            self.direct['instance_ids_sha256'] = 'f' * 64
            return original(*args)
        self.public.verify_public.side_effect = drift
        with self.assertRaisesRegex(p.Rejected, 'public-backend-drift'):
            self.proofs.public_postproof()

    def test_public_negative_evidence(self):
        original = self.public.verify_public.side_effect
        for change in ({'tls_valid': False}, {'backend_attributed': False}, {'denied_count': 0},
                       {'instance_ids_sha256': 'f' * 64}, {'redirect_status': 302}):
            with self.subTest(change=change):
                self.public.verify_public.side_effect = lambda *a: {**original(*a), **change}
                with self.assertRaises(p.Rejected):
                    self.proofs.public_postproof()

    def test_public_rejects_bare_boolean(self):
        self.public.verify_public.side_effect = None
        self.public.verify_public.return_value = True
        with self.assertRaises(p.Rejected):
            self.proofs.public_postproof()

    def test_owner_drift(self):
        self.runtime.load.return_value['generation'] = 3
        with self.assertRaisesRegex(p.Rejected, 'owner-drift'):
            self.proofs.native_preproof()

    def test_quiesced_allows_resumed_rollback_without_source_rehash(self):
        self.enabled = False
        for item in self.items.values():
            item['State']['Running'] = False
        rollback = copy.deepcopy(self.items['postgres'])
        rollback['Config']['Labels'] = {'com.docker.swarm.service.id': 'rollback-service'}
        rollback['State']['Running'] = True
        self.engine.inventory.side_effect = lambda: list(self.items.values()) + [rollback]
        self.c.source_freshness.side_effect = AssertionError('must not rehash')
        self.assertIs(self.proofs.managed_quiesced(), True)
        self.c.verify_rollback_targets.assert_called_once_with()

    def test_quiesced_rejects_managed_writer(self):
        self.enabled = False
        self.items['redis']['State']['Running'] = True
        with self.assertRaisesRegex(p.Rejected, 'managed-writer-live'):
            self.proofs.managed_quiesced()

    def test_shared_lock_required(self):
        self.c._scope_owner = None
        with self.assertRaisesRegex(p.Rejected, 'shared-operation-scope-required'):
            self.proofs.native_preproof()

    def test_workload_inspection_inputs(self):
        item = self.items['evolution']
        item['NetworkSettings'] = {'Networks': {'easypanel': {}, 'internal': {}}}
        p.LiveProofs.workload_check(self.proofs, item)
        self.assertEqual(self.docker.data.call_args_list[0].args, ('image', 'inspect', 'image-evolution'))
        self.assertEqual(self.docker.data.call_count, 3)
        p.workload_contract.validate.assert_called_once()

    def test_constructor_requires_pin_and_real_collector_interfaces(self):
        args = (self.c, self.routing, self.docker, self.engine, self.runtime, self.api,
                self.external, self.proofs.pristine, self.public)
        for pin in (True, '', 'not-a-sha'):
            with self.subTest(pin=pin), self.assertRaisesRegex(p.Rejected, 'create-domain-pin-required'):
                p.LiveProofs(*args, create_domain_pin=pin)
        self.public.verify_public = True
        with self.assertRaisesRegex(p.Rejected, 'collector-required'):
            p.LiveProofs(*args, create_domain_pin='e' * 64)

    def test_native_rejects_migration_failure(self):
        p.migration_contract.observe.return_value = {'status': 'fail'}
        with self.assertRaisesRegex(p.Rejected, 'migration-proof'):
            self.proofs.native_preproof()

    def test_native_rejects_unhealthy_fresh_inventory(self):
        self.items['evolution']['State']['Health']['Status'] = 'unhealthy'
        with self.assertRaisesRegex(p.Rejected, 'managed-not-healthy'):
            self.proofs.native_preproof()

    def test_native_rejects_identity_change_during_probe(self):
        original = self.external.verify_domain_backend.side_effect
        def changed(*args):
            self.items['evolution']['Config']['changed'] = True
            return original(*args)
        self.external.verify_domain_backend.side_effect = changed
        with self.assertRaisesRegex(p.Rejected, 'native-container-drift'):
            self.proofs.native_preproof()

    def test_rejects_wrong_controller_fence_and_deadline(self):
        with self.assertRaisesRegex(p.Rejected, 'controller-state'):
            self.proofs.before_deploy()
        self.routing.fence.return_value = False
        with self.assertRaisesRegex(p.Rejected, 'external-fence-required'):
            self.proofs.native_preproof()
        self.routing.fence.return_value = True
        self.c.end = time.monotonic() - 1
        with self.assertRaisesRegex(p.Rejected, 'proof-deadline'):
            self.proofs.native_preproof()

    def test_public_rejects_remaining_legacy_selector(self):
        p.native_routing.validate_route.return_value = {p.native_routing.SELECTORS[0]: {}}
        with self.assertRaisesRegex(p.Rejected, 'legacy-route-present'):
            self.proofs.public_postproof()
        self.public.verify_public.assert_not_called()


class DirectTests(unittest.TestCase):
    HARNESS = r"""
const assert=require('node:assert/strict'),vm=require('node:vm');
const input=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const reads=[],queries=[],requests=[],output=[];let ended=false;
class Pool {
 constructor(config){assert.deepEqual(JSON.parse(JSON.stringify(config)),{
  host:'postgres',database:'evolution',user:'evolution',password:'fake-app',
  connectionTimeoutMillis:3000,query_timeout:4000});}
 async query(sql){queries.push(sql);assert.equal(sql,'SELECT id FROM "Instance" ORDER BY id');
  return {rows:input.database.map(id=>({id}))};}
 async end(){ended=true;}
}
const context={require:name=>{
 if(name==='pg')return {Pool};
 if(name==='node:crypto')return require(name);
 assert.equal(name,'node:fs');return {readFileSync:(path,encoding)=>{
  reads.push(path);assert.equal(encoding,'utf8');
  if(path==='/run/secrets/pg_app_password')return 'fake-app\n';
  assert.equal(path,'/run/secrets/api_key');return 'fake-key\n';}};
 },AbortSignal,console:{log:value=>output.push(JSON.parse(value))},
 process:{exit:()=>{throw Error('direct-rejected');}},
 fetch:async(url,options)=>{
  assert.equal(url,'http://127.0.0.1:8080/instance/fetchInstances');
  const token=options.headers.apikey;requests.push(token??null);
  return {status:token==='fake-key'?(input.valid_status??200):401,json:async()=>input.api};
 }};
Promise.resolve(vm.runInNewContext(input.code,context)).then(()=>{
 assert.equal(ended,true);assert.equal(output.length,1);
 assert.deepEqual(reads,['/run/secrets/pg_app_password','/run/secrets/api_key']);
 assert.deepEqual(requests,[null,'kan140-invalid','fake-key']);
 assert.equal(queries.length,1);console.log(JSON.stringify(output[0]));
}).catch(()=>{if(!ended)console.error('pool-not-closed');process.exitCode=1;});
"""

    def run_direct(self, api, database, **options):
        return subprocess.run(['node', '-e', self.HARNESS], input=json.dumps(
            dict(code=p.DIRECT, api=api, database=database, **options)), text=True,
            capture_output=True, timeout=10)

    def test_role_database_and_secret_match_pinned_managed_source(self):
        source = REPO / 'scripts/infra/kan132/evolution-entrypoint.sh'
        raw = source.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), p.managed.CONFIG_PINS[source.name])
        self.assertIn('postgresql://evolution:$(cat /run/secrets/pg_app_password)@postgres:5432/evolution?schema=public',
                      raw.decode())
        init = (REPO / 'scripts/infra/kan132/postgres-init.sh').read_text()
        self.assertIn('CREATE ROLE evolution LOGIN', init)
        self.assertIn('ALTER DATABASE evolution OWNER TO evolution', init)

    def test_direct_executes_real_js_and_compares_sorted_instance_ids(self):
        result = self.run_direct([{'id': 'b'}, {'instance': {'id': 'a'}}], ['a', 'b'])
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(result.stdout)
        self.assertEqual(row['instance_count'], 2)
        self.assertEqual(row['instance_ids_sha256'], hashlib.sha256(b'["a","b"]').hexdigest())

    def test_direct_accepts_actual_empty_database_not_fabricated_ids(self):
        result = self.run_direct([], [])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['instance_ids_sha256'], hashlib.sha256(b'[]').hexdigest())

    def test_direct_rejects_mismatch_duplicates_bad_ids_and_invalid_auth(self):
        cases = [([{'id': 'a'}], ['b'], {}), ([{'id': 'a'}, {'id': 'a'}], ['a', 'a'], {}),
                 ([{}], [], {}), ([{'id': 1}], [1], {}), ([], [], {'valid_status': 401})]
        for api, database, options in cases:
            with self.subTest(api=api, database=database, options=options):
                result = self.run_direct(api, database, **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, '')
                self.assertNotIn('pool-not-closed', result.stderr)


if __name__ == '__main__':
    unittest.main()
