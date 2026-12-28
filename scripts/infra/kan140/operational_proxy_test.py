"""Synthetic fixtures ONLY: none of these results attest to a live host."""
import copy
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import operational_proxy as proxy
import panel_client as panel


def raw(value):
    return json.dumps(value).encode()


class Fixture:
    def __init__(self):
        self.calls = []
        self.source = b'function Ce(t,e){return `${t}_${e}`} // SYNTHETIC, not installed source'
        self.domain = panel.create_domain_payload('adopted-id', certificate_resolver='letsencrypt')
        self.domains = [self.domain]
        self.service = {'type': 'compose', 'projectName': panel.PROJECT,
                        'name': panel.SERVICE, 'enabled': True}
        self.evo, self.traefik = 'e' * 64, 'f' * 64
        self.nid = 'a' * 64
        self.items = {
            proxy.PANEL_CONTAINER: {'Id': proxy.PANEL_CONTAINER, 'Image': proxy.PANEL_IMAGE,
                'Config': {'Labels': {'com.docker.swarm.service.name': 'easypanel'}},
                'HostConfig': {}, 'Mounts': [],
                'State': {'Running': True, 'Restarting': False, 'Paused': False,
                          'Dead': False, 'OOMKilled': False}},
        }
        self.net = {'Name': 'easypanel', 'Id': self.nid, 'Containers': {}}
        for i, cid in enumerate((self.evo, self.traefik)):
            endpoint, ip = str(i) * 64, '10.0.0.' + str(i + 2)
            labels = ({'com.docker.compose.project': 'clica-qa_evolution-qa',
                       'com.docker.compose.service': 'evolution'} if cid == self.evo else
                      {'com.docker.swarm.service.name': 'easypanel-traefik'})
            self.items[cid] = {'Id': cid, 'Image': 'sha256:' + cid, 'HostConfig': {},
                'Config': {'Labels': labels, 'Env': ['TRAEFIK_PROVIDERS_FILE_DIRECTORY=/data/config',
                    'TRAEFIK_API_INSECURE=true', 'TRAEFIK_API_DASHBOARD=true',
                    'TRAEFIK_PROVIDERS_FILE_WATCH=true']},
                'State': {'Running': True, 'Restarting': False, 'Paused': False,
                          'Dead': False, 'OOMKilled': False,
                          'Health': {'Status': 'healthy', 'Log': []}},
                'Mounts': [{'Type': 'bind', 'Source': '/etc/easypanel/traefik', 'Destination': '/data'}],
                'NetworkSettings': {'Networks': {'easypanel': {'NetworkID': self.nid,
                    'EndpointID': endpoint, 'IPAddress': ip,
                    'Aliases': [proxy.ALIAS] if cid == self.evo else [], 'DNSNames': []}}}}
            self.net['Containers'][cid] = {'EndpointID': endpoint, 'IPv4Address': ip + '/24'}
        self.check = proxy.ExternalCheck(self, self, self, admin_address='192.0.2.10',
                                         default_hostname='qa.easypanel.host', loaded_config=self.loaded_config)
        self.custom = json.dumps(self.check.guards).encode()
        name = 'clica-qa_evolution-qa-0'
        common = {'rule': f'Host({json.dumps(panel.HOSTNAME)}) && PathPrefix("/")',
                  'service': name, 'priority': 0}
        self.main = {'http': {'routers': {
            'http-' + name: {**common, 'entryPoints': ['http'],
                'middlewares': ['redirect-to-https', 'bad-gateway-error-page']},
            'https-' + name: {**common, 'entryPoints': ['https'],
                'middlewares': ['bad-gateway-error-page'], 'tls': {
                    'certResolver': 'letsencrypt', 'domains': [{'main': panel.HOSTNAME}]}}},
            'services': {name: {'loadBalancer': {'passHostHeader': True,
                'servers': [{'url': f'http://{proxy.ALIAS}:8080/'}]}}},
            'middlewares': {'redirect-to-https': {'redirectScheme': {
                'scheme': 'https', 'permanent': True}}, 'bad-gateway-error-page': {'errors': {
                    'query': '/api/errors/bad-gateway', 'service': 'easypanel', 'status': ['502']}}}}}

    def trusted_bytes(self, path):
        self.calls.append(('read', path))
        return raw(self.main) if path == proxy.MAIN else self.custom

    def data(self, kind, operation, identity):
        self.calls.append((kind, operation, identity))
        assert operation == 'inspect'
        return copy.deepcopy([self.net if kind == 'network' else
                              {'Id': proxy.PANEL_IMAGE} if kind == 'image' else self.items[identity]])

    def run(self, *args):
        self.calls.append(args)
        if args == ('ps', '--no-trunc', '-q', '--filter',
                    'label=com.docker.swarm.service.name=easypanel-traefik'):
            return SimpleNamespace(stdout=(self.traefik + '\n').encode())
        assert args == ('exec', proxy.PANEL_CONTAINER, 'cat', '/app/backend.js')
        return SimpleNamespace(stdout=self.source)

    def removal(self):
        self.domains = []
        self.service['enabled'] = False
        self.main['http']['routers'] = {}
        self.main['http']['services'] = {}
        self.loaded = {'routers': {k + '@file': {**copy.deepcopy(v), 'status': 'enabled',
                     'using': v['entryPoints']} for k, v in self.check.guards['http']['routers'].items()},
                       'services': {}, 'middlewares': {}}

    def loaded_config(self, proxy_id, address):
        self.calls.append(('loaded_config', proxy_id, address))
        assert proxy_id == self.traefik and address == '10.0.0.3'
        return {'schema': 1, 'observed_at_ns': time.time_ns(), 'proxy_id': proxy_id,
                **copy.deepcopy(self.loaded)}

    def call(self, operation, payload):
        self.calls.append((operation, copy.deepcopy(payload)))
        assert operation in ('listDomains', 'inspectComposeService')
        assert payload == ({} if operation == 'listDomains' else panel.service_payload())
        return copy.deepcopy(self.domains if operation == 'listDomains' else self.service)


class ProxyTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        patcher = patch.object(proxy, 'BACKEND_SHA256', hashlib.sha256(self.f.source).hexdigest())
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_previous_admin_address_rejected(self):
        self.f.custom = json.dumps(proxy.panel_access.access_guards(
            '192.0.2.253', 'qa.easypanel.host')).encode()
        with self.assertRaisesRegex(proxy.Rejected, 'access-guard-pin'):
            self.observe()

    def observe(self):
        return self.f.check.verify_domain_backend(panel.HOSTNAME, 'adopted-id', self.f.evo)

    def test_exact_backend_contract_and_fresh_time(self):
        start = time.time_ns()
        row = self.observe()
        end = time.time_ns()
        stamp = row.pop('observed_at_ns')
        self.assertIs(type(stamp), int)
        self.assertTrue(start <= stamp <= end)
        self.assertEqual(row, {'schema': 1, 'host': panel.HOSTNAME, 'domain_id': 'adopted-id',
                              'evolution_id': self.f.evo, 'router_count': 2, 'backend_count': 1,
                              'alias_count': 1, 'access_guard_count': 4})
        self.assertGreaterEqual(self.f.calls.count(('listDomains', {})), 2)

    def test_exact_create_contract_no_mutation(self):
        start = time.time_ns()
        row = self.f.check.verify_create_domain_pin(proxy.BACKEND_SHA256)
        self.assertEqual(set(row), {'schema', 'observed_at_ns', 'pin', 'workloads_started'})
        self.assertTrue(start <= row['observed_at_ns'] <= time.time_ns())
        self.assertEqual(row['workloads_started'], 0)
        self.assertFalse(any(c[0] in ('createDomain', 'deployComposeService') for c in self.f.calls))

    def test_real_pins_are_not_synthetic_evidence(self):
        with patch.object(proxy, 'BACKEND_SHA256',
                          'cb444f926aff132d827710b564d2a2f68bd839553c39f57cf34e088cb70b37da'):
            with self.assertRaisesRegex(proxy.Rejected, 'backend-pin'):
                self.f.check.verify_create_domain_pin(proxy.BACKEND_SHA256)

    def test_create_rejects_unreviewed_pin_without_io(self):
        with self.assertRaisesRegex(proxy.Rejected, 'unreviewed'):
            self.f.check.verify_create_domain_pin('0' * 64)
        self.assertEqual(self.f.calls, [])

    def test_negative_observations(self):
        name = 'clica-qa_evolution-qa-0'
        changes = [
            lambda f: f.items[proxy.PANEL_CONTAINER].update(Image='wrong'),
            lambda f: setattr(f, 'source', f.source + b'drift'),
            lambda f: setattr(f, 'custom', f.custom + b' '),
            lambda f: f.domain.update(host='other.example'),
            lambda f: f.domain['serviceDestination'].update(composeService='redis'),
            lambda f: f.domains.append(copy.deepcopy(f.domain)),
            lambda f: f.domains.append({**f.domain, 'id': 'foreign'}),
            lambda f: f.domains.append({**f.domain, 'id': 'wild', 'host': 'clicaepede.com.br', 'wildcard': True}),
            lambda f: f.service.update(enabled=False),
            lambda f: f.main['http']['routers']['https-' + name].update(service='easypanel'),
            lambda f: f.main['http']['routers']['https-' + name].update(priority=True),
            lambda f: f.main['http']['routers']['http-' + name].update(tls={}),
            lambda f: f.main['http']['routers']['https-' + name]['tls'].update(certResolver='other'),
            lambda f: f.main['http']['routers']['https-' + name].update(middlewares=['not-started-error-page']),
            lambda f: f.main['http']['routers'].update(extra={'rule': 'HostRegexp(`.+`)', 'service': name}),
            lambda f: f.main['http']['services'][name]['loadBalancer']['servers'].append({'url': 'http://other:8080/'}),
            lambda f: f.main['http']['services'].update(duplicate=copy.deepcopy(f.main['http']['services'][name])),
            lambda f: f.main['http']['middlewares']['redirect-to-https']['redirectScheme'].update(permanent=False),
            lambda f: f.items[f.evo]['Config']['Labels'].update({'com.docker.compose.project': 'wrong'}),
            lambda f: f.items[f.evo]['NetworkSettings']['Networks']['easypanel'].update(Aliases=[]),
            lambda f: f.items[f.traefik]['NetworkSettings']['Networks']['easypanel'].update(Aliases=[proxy.ALIAS]),
            lambda f: f.items[f.evo]['NetworkSettings']['Networks']['easypanel'].update(NetworkID='wrong'),
            lambda f: f.net['Containers'].pop(f.evo),
            lambda f: f.items[f.evo]['State'].update(Running=False),
            lambda f: f.items[f.traefik].update(Mounts=[]),
            lambda f: f.items[f.traefik]['Config'].update(Env=[]),
        ]
        for change in changes:
            with self.subTest(change=changes.index(change)):
                original = self.f
                self.f = Fixture()
                change(self.f)
                with self.assertRaises(proxy.Rejected):
                    self.observe()
                self.f = original

    def test_guard_rules_checked_even_with_matching_test_hash(self):
        doc = json.loads(self.f.custom)
        doc['http']['routers'].pop('kan140-deny-alternate-https')
        self.f.custom = raw(doc)
        with patch.object(self.f.check, 'guard_sha256', hashlib.sha256(self.f.custom).hexdigest()):
            with self.assertRaisesRegex(proxy.Rejected, 'access-guard-rules'):
                self.observe()

    def test_prefix_must_come_from_source(self):
        self.f.source = b'function Ce(t,e){return `${e}_${t}`} // synthetic'
        with patch.object(proxy, 'BACKEND_SHA256', hashlib.sha256(self.f.source).hexdigest()):
            with self.assertRaisesRegex(proxy.Rejected, 'service-prefix-source'):
                self.observe()

    def test_actual_minified_prefix_form_without_space_after_return(self):
        # Exact helper shape observed in the pinned installed backend.
        self.f.source = b'function Ce(t,e){return`${t}_${e}`}var next=0;'
        with patch.object(proxy, 'BACKEND_SHA256', hashlib.sha256(self.f.source).hexdigest()):
            self.assertEqual(self.f.check._installed(), 'clica-qa_evolution-qa')

    def test_storage_index_is_not_domain_id(self):
        self.f.domains.insert(0, {**self.f.domain, 'id': 'other', 'host': 'other.example'})
        http = self.f.main['http']
        old, new = 'clica-qa_evolution-qa-0', 'clica-qa_evolution-qa-1'
        for entry in ('http', 'https'):
            row = http['routers'].pop(entry + '-' + old)
            row['service'] = new
            http['routers'][entry + '-' + new] = row
        http['services'][new] = http['services'].pop(old)
        self.assertEqual(self.observe()['router_count'], 2)

    def test_duplicate_json_keys_and_nan_rejected(self):
        for value in (b'{"http":{},"http":{}}', b'{"http":NaN}', b'http: {}'):
            with self.subTest(value=value), self.assertRaises(Exception):
                proxy.decode(value)

    def test_errors_never_expose_adapter_secret(self):
        with patch.object(self.f, 'data', side_effect=RuntimeError('SECRET-SENTINEL')):
            with self.assertRaises(proxy.Rejected) as caught:
                self.observe()
        self.assertEqual(str(caught.exception), 'proxy-observation-failed')
        self.assertTrue(caught.exception.__suppress_context__)

    def test_files_changed_during_observation_rejected(self):
        original = self.f.trusted_bytes
        count = 0

        def changing(path):
            nonlocal count
            value = original(path)
            if path == proxy.MAIN:
                count += 1
                if count > 1:
                    return value + b' '
            return value

        with patch.object(self.f, 'trusted_bytes', side_effect=changing):
            with self.assertRaisesRegex(proxy.Rejected, 'proxy-read-drift'):
                self.observe()

    def test_removed_returns_literal_true_after_all_reads(self):
        self.f.removal()
        self.assertIs(self.f.check.verify_removed(self.f.domain), True)
        self.assertEqual(sum(c[0] == 'loaded_config' for c in self.f.calls), 2)
        self.assertGreaterEqual(self.f.calls.count(('listDomains', {})), 2)

    def maintenance(self, *, qualified=False, admin=False):
        self.f.removal()
        guards = [proxy.operational_host.evo_guard('a' * 32)]
        if admin:
            guards.append(proxy.maintenance_fence.guard_bytes('a' * 32))
        for guard in guards:
            http = json.loads(guard)['http']
            for name, row in http['routers'].items():
                if qualified:
                    row['middlewares'][0] += '@file'
                self.f.loaded['routers'][name + '@file'] = dict(
                    row, status='enabled', using=row['entryPoints'],
                    observability=proxy.GUARD_OBSERVABILITY)
            for name, row in http['middlewares'].items():
                self.f.loaded['middlewares'][name + '@file'] = dict(
                    row, status='enabled', usedBy=[k + '@file' for k in http['routers']])

    def test_native_loaded_ownership_and_routing(self):
        original = Fixture()
        self.maintenance(qualified=True, admin=True)
        f = self.f
        f.domains, f.main = original.domains, original.main
        used = []
        for name, row in f.main['http']['routers'].items():
            used.append(name+'@file')
            f.loaded['routers'][used[-1]] = dict(row, status='enabled',
                priority=len(row['rule'].encode()), middlewares=[k+'@file' for k in row['middlewares']])
        url = 'http://'+proxy.ALIAS+':8080/'
        target = 'clica-qa_evolution-qa-0@file'
        svc = f.loaded['services'][target] = dict(status='enabled', usedBy=used[::-1],
            serverStatus={url:'UP'}, loadBalancer=dict(servers=[{'url':url}], strategy='wrr',
                passHostHeader=True, responseForwarding={'flushInterval':'100ms'}))
        check = lambda: f.check.verify_loaded_native('adopted-id', 'a'*32)
        self.assertIs(check(), True)
        with patch.dict(svc, serverStatus={url:'DOWN'}), self.assertRaises(proxy.Rejected):
            check()
        with patch.dict(f.loaded['routers'][used[0]], service='wrong'), self.assertRaises(proxy.Rejected):
            check()
        with patch.dict(f.loaded['routers'], {'kan131-evolution-qa-http@file':{}}), self.assertRaises(proxy.Rejected):
            check()

    def test_loaded_provider_qualification_is_exact(self):
        self.f.removal()
        key = 'http-error-page'
        rule = self.f.check._reviewed_routers()[key]
        rule['middlewares'] = [x+'@file' for x in rule['middlewares']]
        self.f.loaded['routers'][key+'@file'] = dict(rule, status='enabled')
        self.assertIs(self.f.check.verify_removed(self.f.domain), True)
        rule['middlewares'][0] = 'redirect-to-https@docker'
        with self.assertRaises(proxy.Rejected):
            self.f.check.verify_removed(self.f.domain)

    def test_removed_exact_maintenance(self):
        for qualified in (True, False):
            for admin in (True, False):
                with self.subTest(qualified=qualified, admin=admin):
                    self.maintenance(qualified=qualified, admin=admin)
                    self.assertIs(self.f.check.verify_removed(
                        self.f.domain, maintenance_owner='a' * 32), True)

    def test_removed_requires_trusted_owner_and_complete_guard(self):
        self.maintenance()
        for owner in (None, 'b' * 32, 'a' * 31, True):
            with self.subTest(owner=owner), self.assertRaisesRegex(proxy.Rejected, 'maintenance'):
                self.f.check.verify_removed(self.f.domain, maintenance_owner=owner)
        self.f.removal()
        with self.assertRaisesRegex(proxy.Rejected, 'maintenance-missing'):
            self.f.check.verify_removed(self.f.domain, maintenance_owner='a' * 32)

    def test_removed_rejects_changed_or_foreign_maintenance(self):
        router = 'kan140-evolution-maintenance-https@file'
        middleware = 'kan140-evolution-maintenance-owner@file'
        for key, change in (
                (router, {'rule': 'Host(`other.example`)'}),
                (router, {'service': 'other'}), (router, {'priority': True}),
                (router, {'tls': {'options': 'other'}}),
                (router, {'middlewares': [middleware.replace('@file', '@docker')]}),
                (router, {'status': 'disabled'}), (router, {'extra': True}),
                (middleware, {'status': 'disabled'}), (middleware, {'extra': True}),
                ('kan140-api-maintenance-owner@file', {'headers': {}})):
            with self.subTest(key=key, change=change):
                self.maintenance(admin=True)
                self.f.loaded['routers' if key == router else 'middlewares'][key].update(change)
                with self.assertRaisesRegex(proxy.Rejected, 'maintenance'):
                    self.f.check.verify_removed(self.f.domain, maintenance_owner='a' * 32)
        for kind, key in (('routers', router), ('middlewares', middleware)):
            for case in ('missing', 'foreign', 'main'):
                with self.subTest(kind=kind, case=case):
                    self.maintenance()
                    rows = self.f.loaded[kind]
                    if case == 'missing':
                        del rows[key]
                    elif case == 'foreign':
                        rows[key.replace('@file', '@docker')] = rows[key]
                    else:
                        self.f.main['http'][kind][key.split('@')[0]] = rows[key]
                    with self.assertRaisesRegex(proxy.Rejected, 'maintenance'):
                        self.f.check.verify_removed(self.f.domain, maintenance_owner='a' * 32)

    def test_removed_rechecks_maintenance_owner(self):
        self.maintenance()
        original = self.f.loaded_config

        def changing(*args):
            result = original(*args)
            row = self.f.loaded['middlewares']['kan140-evolution-maintenance-owner@file']
            row['headers']['customResponseHeaders'][proxy.maintenance_fence.HEADER] = 'b' * 32
            return result

        with patch.object(self.f.check, 'loaded_config', changing):
            with self.assertRaisesRegex(proxy.Rejected, 'maintenance-middleware'):
                self.f.check.verify_removed(self.f.domain, maintenance_owner='a' * 32)

    def test_loaded_guard_observability_absent_or_exact_default(self):
        for count in (0, 1, 4):
            with self.subTest(present=count):
                f = Fixture()
                f.removal()
                for guard in list(f.loaded['routers'].values())[:count]:
                    guard['observability'] = copy.deepcopy(proxy.GUARD_OBSERVABILITY)
                self.assertIs(f.check.verify_removed(f.domain), True)

    def test_loaded_guard_observability_rejects_values_keys_and_types(self):
        default = proxy.GUARD_OBSERVABILITY
        invalid = [None, [], {}, {**default, 'extra': True},
                   {k: v for k, v in default.items() if k != 'metrics'}]
        for field in ('accessLogs', 'metrics', 'tracing'):
            invalid.extend({**default, field: value} for value in (False, 1, 0, 'true', None))
        invalid.extend({**default, 'traceVerbosity': value} for value in ('detailed', True, 1, None))
        for value in invalid:
            with self.subTest(value=value):
                f = Fixture()
                f.removal()
                f.loaded['routers']['kan140-deny-alternate-http@file']['observability'] = value
                with self.assertRaisesRegex(proxy.Rejected, 'loaded-router-observability'):
                    f.check.verify_removed(f.domain)
        for change in ({'priority': 1}, {'priority': True}, {'unreviewed': True},
                       {'middlewares': ['native-dependent']}):
            with self.subTest(base_change=change):
                f = Fixture()
                f.removal()
                guard = f.loaded['routers']['kan140-deny-alternate-http@file']
                guard['observability'] = copy.deepcopy(default)
                guard.update(change)
                with self.assertRaises(proxy.Rejected):
                    f.check.verify_removed(f.domain)

    def test_cleanup_legacy_exception_requires_exact_config(self):
        for change in ({}, {'middlewares': ['native-dependent']}, {'extra': True},
                       {'priority': True}, {'tls': {'unreviewed': True}}):
            with self.subTest(change=change):
                f = Fixture()
                f.removal()
                row = copy.deepcopy(proxy.native_routing.legacy_routers()['kan131-evolution-qa-https'])
                row.update(status='enabled', using=['https'],
                           observability=copy.deepcopy(proxy.GUARD_OBSERVABILITY))
                row.update(change)
                f.loaded['routers']['kan131-evolution-qa-https@file'] = row
                if not change:
                    self.assertIs(f.check.verify_removed(f.domain), True)
                else:
                    with self.assertRaisesRegex(proxy.Rejected, 'cleanup-reviewed-router-drift'):
                        f.check.verify_removed(f.domain)

    def test_cleanup_rejects_renamed_overlapping_rules_and_direct_ip(self):
        rules = ['HostRegexp(`^.+[.]clicaepede[.]com[.]br$`)',
                 'HostRegexp(`.+`)', '!Host(`other.example`)',
                 'Host(`other.example`) || PathPrefix(`/`)']
        for loaded in (False, True):
            for rule in rules:
                with self.subTest(loaded=loaded, rule=rule):
                    f = Fixture()
                    f.removal()
                    config = f.loaded if loaded else f.main['http']
                    config['routers']['renamed@file' if loaded else 'renamed'] = {
                        'rule': rule, 'service': 'renamed-direct'}
                    config['services']['renamed-direct'] = {'loadBalancer': {
                        'servers': [{'url': 'http://10.0.0.2:8080/'}]}}
                    with self.assertRaisesRegex(proxy.Rejected, 'cleanup-unknown-router-rule'):
                        f.check.verify_removed(f.domain)

    def test_cleanup_allows_exact_reviewed_globals_and_unrelated_host(self):
        f = Fixture()
        f.removal()
        for name, row in f.check._reviewed_routers().items():
            if name in proxy.native_routing.SELECTORS:
                continue
            f.loaded['routers'][name + '@file'] = {**copy.deepcopy(row), 'status': 'enabled'}
        f.loaded['routers']['other@file'] = {'rule': 'Host("other.example") && PathPrefix("/")',
                                            'service': 'other', 'status': 'enabled'}
        self.assertIs(f.check.verify_removed(f.domain), True)

    def test_cleanup_internal_templates_full_key_and_exact_configuration(self):
        f = Fixture()
        f.removal()
        for key, config in proxy.INTERNAL_ROUTERS.items():
            f.loaded['routers'][key] = {**copy.deepcopy(config), 'status': 'enabled',
                'using': config['entryPoints'],
                'observability': copy.deepcopy(proxy.GUARD_OBSERVABILITY)}
        self.assertIs(f.check.verify_removed(f.domain), True)
        for key, config in proxy.INTERNAL_ROUTERS.items():
            for change in ({'priority': config['priority'] - 1}, {'priority': True},
                           {'priority': float(config['priority'])},
                           {'priority': 9223372036854776000},
                           {'entryPoints': ['https']}, {'service': 'renamed-direct'},
                           {'middlewares': ['native-dependent']}, {'extra': True},
                           {'ruleSyntax': 'v3'}):
                with self.subTest(key=key, change=change):
                    bad = Fixture()
                    bad.removal()
                    bad.loaded['routers'][key] = {**copy.deepcopy(config), **change}
                    with self.assertRaisesRegex(proxy.Rejected, 'cleanup-internal-router-drift'):
                        bad.check.verify_removed(bad.domain)
            for loaded, renamed in ((True, key.replace('@internal', '@file')),
                                    (True, key.replace('@internal', '@docker')), (False, key)):
                with self.subTest(key=renamed, loaded=loaded):
                    bad = Fixture()
                    bad.removal()
                    target = bad.loaded if loaded else bad.main['http']
                    target['routers'][renamed] = copy.deepcopy(config)
                    with self.assertRaises(proxy.Rejected):
                        bad.check.verify_removed(bad.domain)

    def test_cleanup_file_guard_requires_file_provider(self):
        for name, config in self.f.check.guards['http']['routers'].items():
            for suffix in ('@internal', '@docker', ''):
                with self.subTest(name=name, suffix=suffix):
                    f = Fixture()
                    f.removal()
                    f.loaded['routers'][name + suffix] = {**copy.deepcopy(config), 'status': 'enabled'}
                    with self.assertRaisesRegex(proxy.Rejected, 'cleanup-reviewed-router-drift'):
                        f.check.verify_removed(f.domain)

    def test_concrete_loaded_reader_preserves_large_integer_priorities(self):
        doc = {'routers': copy.deepcopy(proxy.INTERNAL_ROUTERS), 'services': {}, 'middlewares': {}}
        response = SimpleNamespace(returncode=0, stdout=raw(doc))
        with patch.object(self.f, 'run', return_value=response):
            row = proxy.DockerLoadedConfig(self.f)(self.f.traefik, '10.0.0.3')
        for key, expected in proxy.INTERNAL_ROUTERS.items():
            self.assertIs(type(row['routers'][key]['priority']), int)
            self.assertEqual(row['routers'][key]['priority'], expected['priority'])
        self.assertIn('process.stdout.write(b)', proxy.LOADED_JS)
        self.assertNotIn('JSON.stringify', proxy.LOADED_JS)

    def test_removed_rejects_db_file_loaded_and_guard_failures(self):
        name = 'clica-qa_evolution-qa-0'
        changes = [
            lambda f: f.domains.append(f.domain),
            lambda f: f.service.update(enabled=True),
            lambda f: f.main['http']['routers'].update({ 'http-' + name: {
                'rule': 'Host("' + panel.HOSTNAME + '")', 'service': 'easypanel'}}),
            lambda f: f.main['http']['services'].update({name: {}}),
            lambda f: f.loaded['routers'].update({'http-' + name + '@file': {
                'rule': 'Host("' + panel.HOSTNAME + '")', 'service': 'easypanel', 'status': 'disabled'}}),
            lambda f: f.loaded['routers'].update({'renamed@file': {
                'rule': 'Host("' + panel.HOSTNAME + '")', 'service': 'easypanel'}}),
            lambda f: f.loaded['services'].update({name + '@file': {'status': 'disabled'}}),
            lambda f: f.loaded['services'].update({'renamed@file': {'loadBalancer': {
                'servers': [{'url': 'http://' + proxy.ALIAS + ':8080/'}]}}}),
            lambda f: setattr(f, 'custom', f.custom + b' '),
            lambda f: f.loaded['routers'].pop('kan140-deny-alternate-https@file'),
            lambda f: f.loaded['routers']['kan140-deny-alternate-http@file'].update(status='disabled'),
            lambda f: f.loaded['routers']['kan140-deny-alternate-http@file'].update(priority=1),
            lambda f: setattr(f.check, 'loaded_config', None),
            lambda f: setattr(f.check, 'loaded_config', lambda *args: True),
            lambda f: setattr(f.check, 'loaded_config', lambda *args: {
                'schema': 1, 'observed_at_ns': 0, 'proxy_id': f.traefik, **f.loaded}),
        ]
        for i, change in enumerate(changes):
            with self.subTest(case=i):
                f = Fixture()
                f.removal()
                change(f)
                with self.assertRaises(proxy.Rejected):
                    f.check.verify_removed(f.domain)

    def test_removed_rejects_guard_loss_during_read(self):
        self.f.removal()
        original = self.f.check.loaded_config

        def lose(*args):
            row = original(*args)
            self.f.custom += b' '
            return row

        self.f.check.loaded_config = lose
        with self.assertRaisesRegex(proxy.Rejected, 'access-guard-pin'):
            self.f.check.verify_removed(self.f.domain)

    def test_health_logs_change_without_identity_false_failure(self):
        original = self.f.data
        count = 0

        def rolling(*args):
            nonlocal count
            rows = original(*args)
            if args[0] == 'container':
                count += 1
                rows[0]['State'].setdefault('Health', {'Status': 'healthy'})['Log'] = [count]
            return rows

        with patch.object(self.f, 'data', side_effect=rolling):
            self.assertEqual(self.observe()['alias_count'], 1)

    def test_stable_snapshot_preserves_identity_and_health_checks(self):
        item = self.f.items[self.f.evo]
        before = proxy.stable_container(item)
        for field, value in (('Image', 'different'), ('HostConfig', {'Privileged': True}),
                             ('Config', {}), ('Mounts', [])):
            changed = copy.deepcopy(item)
            changed[field] = value
            self.assertFalse(proxy.same(before, proxy.stable_container(changed)))
        for state in ({'Running': False}, {'Paused': True}, {'OOMKilled': True},
                      {'Health': {'Status': 'unhealthy'}}, {'Health': {'Status': 'starting'}}):
            with self.subTest(state=state):
                original = copy.deepcopy(item['State'])
                item['State'].update(state)
                with self.assertRaises(proxy.Rejected):
                    self.observe()
                item['State'] = original

    def test_concrete_loaded_reader_bounds_and_secret_errors(self):
        reader = proxy.DockerLoadedConfig(self.f)
        with patch.object(self.f, 'run', return_value=SimpleNamespace(
                returncode=0, stdout=raw({'routers': {}, 'services': {}, 'middlewares': {}}))) as run:
            row = reader(self.f.traefik, '10.0.0.3')
            self.assertEqual(row['routers'], {})
            self.assertEqual(run.call_args.args,
                ('exec', proxy.PANEL_CONTAINER, 'node', '-e', proxy.LOADED_JS, '10.0.0.3'))
        for response in (SimpleNamespace(returncode=1, stdout=b'SECRET'),
                         SimpleNamespace(returncode=0, stdout=b' ' * (proxy.LIMIT + 1)),
                         SimpleNamespace(returncode=0, stdout=b'{}')):
            with patch.object(self.f, 'run', return_value=response), self.assertRaises(proxy.Rejected):
                reader(self.f.traefik, '10.0.0.3')
        self.assertIn('AbortSignal.timeout(5000)', proxy.LOADED_JS)
        self.assertIn('n>2097152', proxy.LOADED_JS)


class ProxyFileTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        ms = proxy.maintenance_store
        self.stack.enter_context(patch.object(ms.sys, 'platform', 'linux'))
        self.stack.enter_context(patch.object(ms.os, 'geteuid', return_value=0, create=True))
        self.fence = self.stack.enter_context(patch.object(proxy.ProxyFiles, '_gate', autospec=True))
        self.files = proxy.ProxyFiles(lambda: True)

    def test_paths_and_write_delete_are_denied(self):
        with patch.object(self.files, '_parent') as parent:
            for path in ('/tmp/main.yaml', '/etc/easypanel/traefik/config/../main.yaml'):
                with self.assertRaises(proxy.Rejected):
                    self.files.read(path)
            for method in (self.files.write, self.files.delete):
                with self.assertRaisesRegex(proxy.Rejected, 'proxy-read-only'):
                    method(proxy.MAIN.as_posix(), None, b'{}')
            parent.assert_not_called()

    def test_metadata_root_0644_and_32k_limit(self):
        fields = dict(st_mode=stat.S_IFREG | 0o644, st_uid=0, st_gid=0, st_nlink=1, st_size=10)
        self.files._metadata(SimpleNamespace(**fields), proxy.MAIN)
        for change in ({'st_mode': stat.S_IFREG | 0o600}, {'st_uid': 1}, {'st_gid': 1},
                       {'st_nlink': 2}, {'st_size': 32769}, {'st_mode': stat.S_IFLNK | 0o644}):
            with self.subTest(change=change), self.assertRaises(proxy.Rejected):
                self.files._metadata(SimpleNamespace(**(fields | change)), proxy.MAIN)

    def test_read_uses_inherited_read_at_and_fence(self):
        entry = SimpleNamespace(data=b'{}')
        with patch.object(self.files, '_parent') as parent, \
                patch.object(self.files, '_read_at', return_value=entry) as read:
            parent.return_value.__enter__.return_value = 4
            self.assertEqual(self.files.trusted_bytes(proxy.MAIN), b'{}')
            read.assert_called_once_with(4, PurePosixPath(proxy.MAIN.as_posix()))
            self.fence.assert_called()
        with patch.object(self.files, '_parent'), patch.object(self.files, '_read_at', return_value=None):
            with self.assertRaisesRegex(proxy.Rejected, 'proxy-file-missing'):
                self.files.read(proxy.CUSTOM.as_posix())

    def test_real_gate_rejects_lost_fence(self):
        with patch.object(proxy.maintenance_store.sys, 'platform', 'linux'), \
                patch.object(proxy.maintenance_store.os, 'geteuid', return_value=0, create=True):
            # Call the inherited implementation directly; no filesystem access.
            self.files.fence = lambda: False
            with self.assertRaises(proxy.maintenance_store.Rejected):
                proxy.maintenance_store.Files._gate(self.files)


@unittest.skipUnless(sys.platform == 'linux' and os.environ.get('KAN140_PROXY_NATIVE') == 'true',
                     'opt-in isolated Linux/root filesystem test')
class NativeProxyFiles(unittest.TestCase):
    def test_root_owned_json_files_without_production_path_access(self):
        self.assertEqual(os.geteuid(), 0)
        with tempfile.TemporaryDirectory(dir='/root', prefix='kan140-proxy-test-') as root:
            for name in ('main.yaml', 'custom.yaml'):
                path = Path(root) / name
                path.write_bytes(b'{}')
                path.chmod(0o644)

            class TemporaryFiles(proxy.ProxyFiles):
                def _path(self, path):
                    allowed = super()._path(path)
                    return PurePosixPath(root) / allowed.name

            files = TemporaryFiles(lambda: True)
            self.assertEqual(files.trusted_bytes(proxy.MAIN), b'{}')
            self.assertEqual(files.trusted_bytes(proxy.CUSTOM), b'{}')
            (Path(root) / 'main.yaml').chmod(0o600)
            with self.assertRaises(proxy.Rejected):
                files.trusted_bytes(proxy.MAIN)


if __name__ == '__main__':
    unittest.main()
