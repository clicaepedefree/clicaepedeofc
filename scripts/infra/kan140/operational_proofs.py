"""Read-only callbacks; caller owns the shared lock and writer fence.

Collector contracts are exact dictionaries (no extra fields). Each collector
must perform fresh observations, not convert an acknowledgement to this schema.
verify_domain_backend(host, domain_id, evolution_id): schema, observed_at_ns,
host, domain_id, evolution_id, router_count=2, backend_count=1, alias_count=1,
access_guard_count=4. Counts refer to verified matching definitions/attachments.
verify_create_domain_pin(pin): schema, observed_at_ns, pin, workloads_started=0;
must verify installed implementation against the reviewed SHA256 pin.
remote_public_probe.verify_public(host, domain_id, evolution_id, ids_hash): schema,
observed_at_ns, host, domain_id, evolution_id, missing_status=401,
invalid_status=401, valid_status=200, redirect_status=301 or 308,
tls_valid=True, backend_attributed=True, instance_ids_sha256, denied_count=4.
The public client validates redirect destination, API identities and deny policy.
No credential values or raw responses may be returned by either collector.
"""
import copy
import json
import re
import threading
import time

import managed_cutover as managed
import managed_lifecycle as lifecycle
import migration_contract
import native_routing
import panel_client as panel
import panel_preparation as preparation
import workload_contract


class Rejected(RuntimeError):
    pass


def require(value, code):
    if not value:
        raise Rejected(code)


# Same app role/database/secret as pinned kan132/evolution-entrypoint.sh;
# migration_contract separately uses the admin role in the Postgres container.
DIRECT = r"""
const fs=require('node:fs'),crypto=require('node:crypto'),{Pool}=require('pg');
const pool=new Pool({host:'postgres',database:'evolution',user:'evolution',
 password:fs.readFileSync('/run/secrets/pg_app_password','utf8').trim(),
 connectionTimeoutMillis:3000,query_timeout:4000});
(async()=>{try {
 const request=token=>fetch('http://127.0.0.1:8080/instance/fetchInstances',{
  headers:token?{apikey:token}:{},signal:AbortSignal.timeout(4000)});
 const missing=(await request(null)).status,invalid=(await request('kan140-invalid')).status;
 const response=await request(fs.readFileSync('/run/secrets/api_key','utf8').trim());
 if(missing!==401||invalid!==401||response.status!==200)throw Error();
 const list=await response.json();if(!Array.isArray(list)||list.length>10000)throw Error();
 const ids=list.map(i=>i.id??i.instance?.id).sort();
 if(ids.some(i=>typeof i!=='string')||new Set(ids).size!==ids.length)throw Error();
 const rows=(await pool.query('SELECT id FROM "Instance" ORDER BY id')).rows;
 if(JSON.stringify(ids)!==JSON.stringify(rows.map(i=>i.id).sort()))throw Error();
 console.log(JSON.stringify({missing_status:missing,invalid_status:invalid,valid_status:200,
  instance_count:ids.length,instance_ids_sha256:crypto.createHash('sha256').update(JSON.stringify(ids)).digest('hex')}));
 }finally{await pool.end();}})().catch(()=>process.exit(1));
"""


class LiveProofs:
    def __init__(self, coordinator, routing, docker, engine, runtime, api,
                 external_check, pristine_files, remote_public_probe, *, create_domain_pin):
        self.c, self.r, self.docker = coordinator, routing, docker
        self.engine, self.runtime, self.api = engine, runtime, api
        require(coordinator.engine is engine and coordinator.runtime is runtime and
                coordinator.api is api, 'coordinator-authority-mismatch')
        self.external, self.public = external_check, remote_public_probe
        require(type(create_domain_pin) is str and
                re.fullmatch('[a-f0-9]{64}', create_domain_pin), 'create-domain-pin-required')
        require(type(pristine_files) is list and bool(pristine_files), 'pristine-files-required')
        self.pristine = copy.deepcopy(pristine_files)
        self.pin = create_domain_pin
        require(all(callable(getattr(external_check, n, None)) for n in
                    ('verify_domain_backend', 'verify_create_domain_pin')) and
                callable(getattr(remote_public_probe, 'verify_public', None)), 'collector-required')

    def _guard(self):
        require(self.c._scope_owner is threading.current_thread(), 'shared-operation-scope-required')
        require(self.c.clock() < self.c.end, 'proof-deadline')
        require(self.r.fence() is True, 'external-fence-required')
        require(self.c.gates() == lifecycle.REQUIRED_GATES, 'external-gates-unproven')
        self.c.validate_stage()

    def _controller(self, enabled):
        self.c.idle()
        record = preparation.service_record(self.api.call('inspectComposeService', panel.service_payload()))
        preparation.source_matches(record, self.c.state['stage']['compose'])
        require(record.get('enabled') is enabled, 'controller-state')
        require(preparation.actions_terminal(self.api.call('listActions', panel.actions_payload())),
                'actions-not-terminal')

    def _collect(self, method, expected, *, redirect=False):
        start = time.time_ns()
        row = method()
        extra = {'redirect_status'} if redirect else set()
        require(type(row) is dict and set(row) == set(expected) | {'schema', 'observed_at_ns'} | extra,
                'collector-schema')
        if redirect:
            require(type(row['redirect_status']) is int and row['redirect_status'] in (301, 308),
                    'public-redirect')
        require(type(row['schema']) is int and row['schema'] == 1 and
                type(row['observed_at_ns']) is int and start <= row['observed_at_ns'] <= time.time_ns(),
                'collector-stale')
        require(all(type(row[k]) is type(v) and row[k] == v for k, v in expected.items()),
                'collector-evidence')
        self._guard()
        return row

    def workload_check(self, item):
        role = item['Config']['Labels']['com.docker.compose.service']
        definition = self.c.state['stage']['compose']['services'][role]
        images = self.docker.data('image', 'inspect', definition['image'])
        require(type(images) is list and len(images) == 1, 'image-inspection')
        networks = {}
        for name in item['NetworkSettings']['Networks']:
            rows = self.docker.data('network', 'inspect', name)
            require(type(rows) is list and len(rows) == 1, 'network-inspection')
            networks[name] = rows[0]
        workload_contract.validate(role, item, definition, images[0], networks)

    def before_deploy(self):
        self._guard()
        self._controller(False)
        require(self.c.swarm_zero(), 'legacy-not-zero')
        self.c.quiescent(set(self.runtime.VOLUMES.values()) | set(managed.OLD_VOLUMES.values()))
        expected = copy.deepcopy(self.c.state['cutover_copy'])
        self.c.copy_proven(expected)
        current = self.c.source_freshness(copy.deepcopy(expected), deadline=self.c.end)
        self.c.copy_proven(current)
        require(lifecycle.same(current, expected), 'cutover-copy-diverged')
        self._collect(lambda: self.external.verify_create_domain_pin(self.pin),
                      {'pin': self.pin, 'workloads_started': 0})
        self._controller(False)
        require(self.c.swarm_zero(), 'legacy-not-zero')
        self._guard()
        return True

    def _active(self):
        self._guard()
        self._controller(True)
        require(self.c.verify_compose() is True, 'compose-not-ready')
        stage = self.c.state['stage']
        owner = {'schema': 1, 'state': 'active', 'runtime': 'compose', 'generation': 2,
                 'project': lifecycle.PROJECT, 'source': {'path': str(self.runtime.ROOT / 'compose.json'),
                 'sha256': stage['source_sha256']}, 'services': {r: stage['compose']['services'][r]['image']
                 for r in managed.ROLES}, 'volumes': self.runtime.VOLUMES, 'mount_hashes': stage['mount_hashes']}
        require(lifecycle.same(self.runtime.load(), owner), 'owner-drift')
        items = {}
        for item in self.engine.inventory():
            if item['Config']['Labels'].get('com.docker.compose.project') != lifecycle.PROJECT:
                continue
            if item['Id'] == self.c.state.get('fixture_id'):
                continue  # verify_compose checks the fixture pin and stopped state.
            self.c.validate_managed(item)
            self.workload_check(item)
            state = item['State']
            require(state['Running'] is True and state['Restarting'] is False and
                    state.get('Health', {}).get('Status') == 'healthy' and
                    state.get('OOMKilled', False) is False, 'managed-not-healthy')
            role = item['Config']['Labels']['com.docker.compose.service']
            require(role not in items, 'duplicate-role')
            items[role] = item
        require(set(items) == set(managed.ROLES), 'managed-role-set')
        require(self.r._domains() == self.r.domain, 'native-domain-drift')
        self._guard()
        return items

    def _direct(self, evo):
        require(self.c.quiet_check(evo) is True, 'provider-not-silent')
        raw = self.docker.run('exec', evo, 'node', '-e', DIRECT).stdout
        try:
            row = json.loads(raw)
        except (ValueError, TypeError):
            raise Rejected('direct-api-response') from None
        require(type(row) is dict and set(row) == {'missing_status', 'invalid_status', 'valid_status',
                'instance_count', 'instance_ids_sha256'}, 'direct-api-schema')
        require(all(type(row[k]) is int and row[k] == v for k, v in
                    (('missing_status', 401), ('invalid_status', 401), ('valid_status', 200))) and
                type(row['instance_count']) is int and 0 <= row['instance_count'] <= 10000 and
                type(row['instance_ids_sha256']) is str and
                re.fullmatch('[a-f0-9]{64}', row['instance_ids_sha256']), 'direct-api-proof')
        return row

    def _native(self, items):
        evo = items['evolution']['Id']
        row = self._direct(evo)
        proof = migration_contract.observe(self.docker, items['postgres']['Id'], evo,
                                           pristine_files=self.pristine)
        require(proof.get('status') == 'pass' and proof.get('image_origin_verified') is True,
                'migration-proof')
        identity = {'host': panel.HOSTNAME, 'domain_id': self.r.domain['id'], 'evolution_id': evo}
        self._collect(lambda: self.external.verify_domain_backend(panel.HOSTNAME, self.r.domain['id'], evo),
                      {**identity, 'router_count': 2, 'backend_count': 1, 'alias_count': 1, 'access_guard_count': 4})
        return identity, row['instance_ids_sha256']

    def native_preproof(self):
        items = self._active()
        self._native(items)
        self._unchanged(items)
        return True

    def _unchanged(self, items):
        pins = lambda rows: {r: lifecycle.container_pin(i) for r, i in rows.items()}
        require(lifecycle.same(pins(items), pins(self._active())), 'native-container-drift')

    def public_postproof(self):
        items = self._active()
        identity, ids_hash = self._native(items)
        routers = native_routing.validate_route(native_routing.decode(self.r.store.read_route()),
                                               self.r.protected, legacy=False)
        require(not any(k in routers for k in native_routing.SELECTORS), 'legacy-route-present')
        self._collect(lambda: self.public.verify_public(identity['host'], identity['domain_id'], identity['evolution_id'], ids_hash),
                      {**identity, 'missing_status': 401, 'invalid_status': 401, 'valid_status': 200,
                       'tls_valid': True, 'backend_attributed': True,
                       'instance_ids_sha256': ids_hash, 'denied_count': 4}, redirect=True)
        require(self._native(items) == (identity, ids_hash), 'public-backend-drift')
        self._unchanged(items)
        return True

    def public_return(self, exchange, expected_ids, expected_writer):
        """A new challenge against the recovered writer, never the Compose receipt."""
        def snapshot():
            self._guard()
            self._controller(False)
            records = self.c.state['rollback_services']
            require(self.c.rollback_healthy(records, check_quiet=True) is True,
                    'return-not-healthy')
            sid = records['evolution']['service_id']
            writers = [i for i in self.c.engine.inventory()
                       if i['State']['Running'] and not i['State']['Restarting']
                       and i['Config']['Labels'].get('com.docker.swarm.service.id') == sid]
            require(len(writers) == 1, 'return-writer-count')
            evo = writers[0]['Id']
            require(evo == expected_writer, 'return-writer-drift')
            row = self._direct(evo)
            require(row['instance_count'] == 1 and row['instance_ids_sha256'] == expected_ids,
                    'return-instance-drift')
            require(self.r.proxy_cleanup(self.r.domain) is True, 'return-proxy-drift')
            return evo

        evo = snapshot()
        host, domain = panel.HOSTNAME, self.r.domain['id']
        self._collect(lambda: exchange.verify_public(host, domain, evo, expected_ids),
                      dict(host=host, domain_id=domain, evolution_id=evo, missing_status=401,
                           invalid_status=401, valid_status=200, tls_valid=True,
                           backend_attributed=True, instance_ids_sha256=expected_ids,
                           denied_count=4), redirect=True)
        require(snapshot() == evo, 'return-writer-drift')
        return True

    def managed_quiesced(self):
        self._guard()
        self._controller(False)
        for item in self.engine.inventory():
            if item['Config']['Labels'].get('com.docker.compose.project') != lifecycle.PROJECT:
                continue
            if item['Id'] == self.c.state.get('fixture_id'):
                require(lifecycle.container_pin(item) == self.c.state['fixture_pin'], 'fixture-drift')
            else:
                self.c.validate_managed(item, conformance=False)
            require(item['State']['Running'] is False and item['State']['Restarting'] is False and
                    item['HostConfig']['RestartPolicy']['Name'] == 'no', 'managed-writer-live')
        self.c.quiescent(set(self.runtime.VOLUMES.values()) | set(managed.OLD_VOLUMES.values()))
        self.c.verify_rollback_targets()
        self._controller(False)
        self._guard()
        return True
