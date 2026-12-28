"""Private external_check for operational_proofs; import-only and read-only.

Inject the local Docker adapter, authenticated ADMIN panel API and a runtime
whose trusted_bytes(Path) securely reads the root-owned proxy config files.
ProxyFiles supplies the fixed-path 0644 reader (the kan133 runtime is 0600-only).
Caller holds backup.lock AND excludes panel/domain/config/network writers for
the entire proof. Repeated reads detect drift, not arbitrary concurrent ABA.
No SSH, CLI entry point, credential acquisition, deployment or public probe.
The reviewed backend pin establishes createDomain's no-workload-start behavior;
we never invoke that mutation to test it. This is not a public TLS/API proof.

For proxy_cleanup=collector.verify_removed, inject loaded_config explicitly:
DockerLoadedConfig(docker), or a trusted equivalent callable(proxy_id, ipv4).
It must freshly query THAT running Traefik's internal /api/rawdata, returning
exactly schema=1, observed_at_ns (local time.time_ns after the read), proxy_id,
routers, services, middlewares: exhaustive provider-qualified rawdata maps,
including disabled/error definitions and their statuses. No cache, filtering,
file-derived maps, acknowledgements or redacted-away routing definitions.
The reader is trusted infrastructure, not a source of self-attesting booleans.
Payloads can contain forward-auth token URLs: never log, persist or return them.
The installed hs() evidence enables the insecure internal API on port 8080;
it does not prove that API is reachable or currently loaded. Fail closed.
Source only: review/merge and approved installation precede operational use.
"""
import copy
import functools
import hashlib
import ipaddress
import json
from pathlib import Path, PurePosixPath
import re
import stat
import time

import managed_lifecycle
import maintenance_fence
import maintenance_store
import native_routing
import operational_host
import panel_access
import panel_client as panel
import panel_preparation


BACKEND_SHA256 = 'cb444f926aff132d827710b564d2a2f68bd839553c39f57cf34e088cb70b37da'
PANEL_IMAGE = 'sha256:90e71e7093ced541339ad72793e9855561d6ea1c6e5ef4f1cb68ba140cce26a6'
PANEL_CONTAINER = '995e91e70dae1ec9164e5771dc5ecb3773573aae4afcada2bb1aaa926d4bc16a'

MAIN = Path('/etc/easypanel/traefik/config/main.yaml')
CUSTOM = MAIN.with_name('custom.yaml')
ALIAS = 'clica-qa_evolution-qa_evolution'
LIMIT = 2 * 1024 * 1024
GUARD_OBSERVABILITY = {'accessLogs': True, 'metrics': True, 'tracing': True,
                       'traceVerbosity': 'minimal'}
INTERNAL_ROUTERS = {
    'acme-http@internal': {
        'entryPoints': ['http'], 'service': 'acme-http@internal',
        'rule': 'PathPrefix(`/.well-known/acme-challenge/`)',
        'ruleSyntax': 'default', 'priority': 9223372036854775807},
    'api@internal': {
        'entryPoints': ['traefik'], 'service': 'api@internal',
        'rule': 'PathPrefix(`/api`)', 'ruleSyntax': 'default',
        'priority': 9223372036854775806},
    'dashboard@internal': {
        'entryPoints': ['traefik'], 'service': 'dashboard@internal',
        'middlewares': ['dashboard_redirect@internal', 'dashboard_stripprefix@internal'],
        'rule': 'PathPrefix(`/`)', 'ruleSyntax': 'default',
        'priority': 9223372036854775805},
}

# Runs only when explicitly injected and invoked, inside the pinned panel Node.
# Stream-limit BEFORE buffering/output; suppress all remote error details.
LOADED_JS = r"""
(async()=>{const r=await fetch('http://'+process.argv[1]+':8080/api/rawdata',{
 signal:AbortSignal.timeout(5000),redirect:'error',cache:'no-store'});
 if(r.status!==200||!r.body)throw Error();
 let n=0,a=[];for await(const c of r.body){n+=c.length;if(n>2097152)throw Error();a.push(c)}
 const b=Buffer.concat(a);JSON.parse(b.toString('utf8'));process.stdout.write(b);
})().catch(()=>process.exit(1));
"""


class Rejected(RuntimeError):
    """Only static local codes; never include response bodies or exceptions."""


def require(value, code):
    if not value:
        raise Rejected(code)


def sanitized(method):
    @functools.wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Rejected:
            raise
        except Exception:
            raise Rejected('proxy-observation-failed') from None
    return call


def decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, 'proxy-duplicate-key')
            result[key] = value
        return result

    def invalid(_):
        raise Rejected('proxy-invalid-number')

    require(type(raw) is bytes and 0 < len(raw) <= LIMIT, 'proxy-size')
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=invalid)
    require(type(value) is dict, 'proxy-object')
    return value


def same(left, right):
    # JSON canonical comparison distinguishes bool from int.
    def encode(value):
        return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return encode(left) == encode(right)


def same_guard_router(config, expected):
    # Traefik rawdata qualifies local middleware references with their provider.
    # Compare a second exact shape only for our two file-backed deny guards.
    if same(config, expected):
        return True
    refs = expected.get('middlewares')
    if refs not in (['kan140-evolution-maintenance-owner'], ['kan140-api-maintenance-owner']):
        return False
    return same(config, dict(expected, middlewares=[refs[0] + '@file']))


def running(item, *, health_required=False):
    state = item['State']
    require(state.get('Running') is True and state.get('Restarting') is False
            and state.get('Paused') is False and state.get('Dead') is False
            and state.get('OOMKilled') is False, 'container-not-running')
    health = state.get('Health')
    if health_required or health is not None:
        require(type(health) is dict and health.get('Status') == 'healthy', 'container-not-healthy')


def stable_container(item):
    """Preserve restart/identity evidence, exclude rolling health log timestamps."""
    state = item['State']
    return copy.deepcopy({**{key: item[key] for key in
                             ('Id', 'Image', 'Config', 'HostConfig', 'Mounts')},
        'Networks': item.get('NetworkSettings', {}).get('Networks', {}),
        'RestartCount': item.get('RestartCount'),
        'State': {key: state.get(key) for key in
                  ('Pid', 'StartedAt', 'FinishedAt', 'Running', 'Restarting',
                   'Paused', 'Dead', 'OOMKilled', 'ExitCode', 'Error')},
        'HealthStatus': state.get('Health', {}).get('Status')})


class DockerLoadedConfig:
    """Explicit read-only adapter; private rawdata never escapes its caller.

    Collector verifies the pinned panel and active proxy before/after this read.
    Use the inspected proxy's shared-network IPv4, not an unattributed DNS reply.
    """
    def __init__(self, docker):
        self.docker = docker

    @sanitized
    def __call__(self, proxy_id, address):
        require(type(proxy_id) is str and re.fullmatch('[a-f0-9]{64}', proxy_id), 'loaded-proxy-id')
        ip = ipaddress.IPv4Address(address)
        require(not (ip.is_unspecified or ip.is_loopback or ip.is_multicast), 'loaded-proxy-address')
        result = self.docker.run('exec', PANEL_CONTAINER, 'node', '-e', LOADED_JS, str(ip))
        require(result.returncode == 0, 'loaded-api-unavailable')
        doc = decode(result.stdout)
        require(all(type(doc.get(k)) is dict for k in ('routers', 'services', 'middlewares')),
                'loaded-api-shape')
        return {'schema': 1, 'observed_at_ns': time.time_ns(), 'proxy_id': proxy_id,
                **{k: doc[k] for k in ('routers', 'services', 'middlewares')}}


class ProxyFiles(maintenance_store.Files):
    """Read-only, fixed paths; inherited Linux/root/fresh-fence constructor.

    Reuses descriptor-relative no-symlink traversal, metadata/birthtime/rebind
    checks and the 32768-byte JSON limit. Both files are JSON despite .yaml.
    No alternate production root or relaxed metadata mode. Caller supervises
    total deadline; fence must check it as well as continuous writer exclusion.
    """
    def _path(self, path):
        require(type(path) is str and path in (MAIN.as_posix(), CUSTOM.as_posix()), 'proxy-path-denied')
        return PurePosixPath(path)

    def _metadata(self, info, path):
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                and info.st_nlink == 1 and 0 < info.st_size <= maintenance_store.LIMIT
                and stat.S_IMODE(info.st_mode) == 0o644, 'proxy-unsafe-file')

    @sanitized
    def read(self, path):
        target = self._path(path)
        with self._parent(target) as parent:
            value = self._read_at(parent, target)
            require(value is not None, 'proxy-file-missing')
            self._gate()
            return value

    def trusted_bytes(self, path):
        return self.read(path.as_posix() if isinstance(path, (Path, PurePosixPath)) else path).data

    def write(self, *args, **kwargs):
        raise Rejected('proxy-read-only')

    def delete(self, *args, **kwargs):
        raise Rejected('proxy-read-only')


class ExternalCheck:
    def __init__(self, docker, runtime, api, *, admin_address, default_hostname, loaded_config=None):
        self.docker, self.runtime, self.api = docker, runtime, api
        self.guards = panel_access.access_guards(admin_address, default_hostname)
        # Pin the exact EasyPanel serialization of the approved policy, never the observed file.
        self.guard_sha256 = hashlib.sha256(json.dumps(self.guards).encode('utf8')).hexdigest()
        require(loaded_config is None or callable(loaded_config), 'loaded-reader-invalid')
        self.loaded_config = loaded_config

    def _one(self, kind, identity):
        rows = self.docker.data(kind, 'inspect', identity)
        require(type(rows) is list and len(rows) == 1 and type(rows[0]) is dict,
                'proxy-inspection-shape')
        return rows[0]

    def _panel(self):
        item = self._one('container', PANEL_CONTAINER)
        require(item.get('Id') == PANEL_CONTAINER and item.get('Image') == PANEL_IMAGE
                and item['Config']['Labels'].get('com.docker.swarm.service.name') == 'easypanel'
                and item['State'].get('Running') is True
                and item['State'].get('Restarting') is False, 'panel-identity')
        require(self._one('image', PANEL_IMAGE).get('Id') == PANEL_IMAGE, 'panel-image')
        running(item)
        return stable_container(item)

    def _installed(self):
        before = self._panel()
        raw = self.docker.run('exec', PANEL_CONTAINER, 'cat', '/app/backend.js').stdout
        require(type(raw) is bytes and 0 < len(raw) <= 8 * 1024 * 1024
                and hashlib.sha256(raw).hexdigest() == BACKEND_SHA256, 'backend-pin')
        source = raw.decode('utf-8')
        # Accept only the trivial prefix helper from the pinned source; never eval JS.
        matches = re.findall(r'function Ce\((\w+),(\w+)\)\{return\s*(`[^`]+`|[^{};]+);?\}', source)
        require(len(matches) == 1, 'service-prefix-source')
        first, second, expression = matches[0]
        require(expression in (f'`${{{first}}}_${{{second}}}`',
                               f'{first}+"_"+{second}'), 'service-prefix-source')
        prefix = panel.PROJECT + '_' + panel.SERVICE
        require(prefix == managed_lifecycle.PROJECT and prefix + '_evolution' == ALIAS,
                'service-prefix-identity')
        require(same(before, self._panel()), 'panel-read-drift')
        return prefix

    def _files(self):
        main = self.runtime.trusted_bytes(MAIN)
        custom = self.runtime.trusted_bytes(CUSTOM)
        require(type(custom) is bytes and 0 < len(custom) <= LIMIT
                and hashlib.sha256(custom).hexdigest() == self.guard_sha256, 'access-guard-pin')
        doc = decode(custom)
        expected = self.guards['http']['routers']
        routers = doc['http']['routers']
        require(type(routers) is dict and len(expected) == 4
                and all(same(routers.get(k), v) for k, v in expected.items()), 'access-guard-rules')
        return main, custom

    def _domains(self, domain_id):
        rows = native_routing.Routing._validate_inventory(self.api.call('listDomains', {}))
        expected = panel.create_domain_payload(domain_id, certificate_resolver='letsencrypt')
        require(same(native_routing.Routing._matching(rows, expected), expected), 'domain-binding')
        return rows

    def _routes(self, raw, prefix, rows, domain_id):
        http = decode(raw)['http']
        routers, services, middlewares = (http[k] for k in ('routers', 'services', 'middlewares'))
        require(all(type(v) is dict for v in (routers, services, middlewares)), 'main-shape')
        # Lc filters in storage order; wpr uses that per-service index, NOT domain id.
        domains = [r for r in rows if r.get('destinationType') == 'service'
                   and r.get('serviceDestination', {}).get('projectName') == panel.PROJECT
                   and r.get('serviceDestination', {}).get('serviceName') == panel.SERVICE]
        index = next(i for i, row in enumerate(domains) if row['id'] == domain_id)
        name = prefix + '-' + str(index)
        common = {'rule': f'Host({json.dumps(panel.HOSTNAME)}) && PathPrefix("/")',
                  'service': name, 'priority': 0}
        expected = {
            'http-' + name: {**common, 'entryPoints': ['http'],
                            'middlewares': ['redirect-to-https', 'bad-gateway-error-page']},
            'https-' + name: {**common, 'entryPoints': ['https'],
                             'middlewares': ['bad-gateway-error-page'],
                             'tls': {'certResolver': 'letsencrypt',
                                     'domains': [{'main': panel.HOSTNAME}]}},
        }
        require(all(same(routers.get(k), v) for k, v in expected.items()), 'native-routers')
        # Reject additional host/wildcard routes in main, including unknown rule forms
        # mentioning the host. The normal global error-page/panel routers remain valid.
        for key, row in routers.items():
            require(type(row) is dict and type(row.get('rule')) is str, 'router-shape')
            if key in expected:
                continue
            rule = row['rule']
            require(panel.HOSTNAME not in rule and
                    ('HostRegexp(' not in rule or key in ('http-error-page', 'https-error-page',
                                                        'http-easypanel-ip', 'https-easypanel-ip')),
                    'competing-main-router')
            if 'HostRegexp(' in rule:
                ip = key in ('http-easypanel-ip', 'https-easypanel-ip')
                require(rule == ('HostRegexp(`^[0-9.]+$`)' if ip else 'HostRegexp(`.+`)')
                        and type(row.get('priority')) is int and row['priority'] == (2 if ip else 1)
                        and row.get('service') == 'easypanel', 'global-router-drift')
        backend = {'loadBalancer': {'passHostHeader': True,
                                   'servers': [{'url': f'http://{ALIAS}:8080/'}]}}
        require(same(services.get(name), backend), 'native-backend')
        require(sum(same(row, backend) for row in services.values()) == 1, 'duplicate-backend')
        require(same(middlewares.get('redirect-to-https'),
                     {'redirectScheme': {'permanent': True, 'scheme': 'https'}}), 'native-redirect')
        require(same(middlewares.get('bad-gateway-error-page'), {'errors': {
            'query': '/api/errors/bad-gateway', 'service': 'easypanel', 'status': ['502']}}),
            'native-error-middleware')

    def _network(self, evolution_id):
        network = self._one('network', 'easypanel')
        require(network.get('Name') == 'easypanel' and type(network.get('Id')) is str,
                'native-network')
        attached = network['Containers']
        require(type(attached) is dict and evolution_id in attached and len(attached) <= 10000,
                'evolution-network-attachment')
        owners, proxies = [], []
        items = {}
        for cid, endpoint in attached.items():
            require(type(cid) is str and re.fullmatch('[a-f0-9]{64}', cid), 'network-container-id')
            item = self._one('container', cid)
            require(item.get('Id') == cid, 'network-container-identity')
            link = item['NetworkSettings']['Networks']['easypanel']
            require(link['NetworkID'] == network['Id']
                    and link['EndpointID'] == endpoint['EndpointID']
                    and link['IPAddress'] == endpoint['IPv4Address'].split('/')[0], 'network-endpoint')
            aliases = link.get('Aliases') or []
            dns = link.get('DNSNames') or []
            require(type(aliases) is list and type(dns) is list, 'network-alias-shape')
            if ALIAS in aliases or ALIAS in dns:
                owners.append(cid)
            if item['Config']['Labels'].get('com.docker.swarm.service.name') == 'easypanel-traefik':
                proxies.append(item)
            items[cid] = item
        evo = items[evolution_id]
        require(owners == [evolution_id] and
                (evo['NetworkSettings']['Networks']['easypanel'].get('Aliases') or []).count(ALIAS) == 1,
                'native-alias-owner')
        labels = evo['Config']['Labels']
        require(labels.get('com.docker.compose.project') == managed_lifecycle.PROJECT
                and labels.get('com.docker.compose.service') == 'evolution'
                and evo['State'].get('Running') is True
                and evo['State'].get('Restarting') is False, 'evolution-identity')
        running(evo, health_required=True)
        require(len(proxies) == 1 and proxies[0]['State'].get('Running') is True
                and proxies[0]['State'].get('Restarting') is False, 'proxy-network-attachment')
        self._proxy_valid(proxies[0])
        return copy.deepcopy(network), {cid: stable_container(item) for cid, item in items.items()}

    def _proxy_valid(self, item):
        running(item)
        require(item['Config']['Labels'].get('com.docker.swarm.service.name') == 'easypanel-traefik',
                'proxy-identity')
        require(sum(m.get('Type') == 'bind' and m.get('Source') == '/etc/easypanel/traefik'
                    and m.get('Destination') == '/data' for m in item['Mounts']) == 1,
                'proxy-config-mount')
        require('TRAEFIK_PROVIDERS_FILE_DIRECTORY=/data/config' in item['Config'].get('Env', []),
                'proxy-file-provider')

    def _proxy(self):
        raw = self.docker.run('ps', '--no-trunc', '-q', '--filter',
                              'label=com.docker.swarm.service.name=easypanel-traefik').stdout
        require(type(raw) is bytes and 0 < len(raw) <= 4096, 'proxy-inventory')
        ids = raw.decode('ascii').splitlines()
        require(len(ids) == 1 and re.fullmatch('[a-f0-9]{64}', ids[0]), 'proxy-inventory')
        item = self._one('container', ids[0])
        require(item.get('Id') == ids[0], 'proxy-identity')
        self._proxy_valid(item)
        env = item['Config'].get('Env', [])
        require(all(value in env for value in ('TRAEFIK_API_INSECURE=true',
                    'TRAEFIK_API_DASHBOARD=true', 'TRAEFIK_PROVIDERS_FILE_WATCH=true')),
                'proxy-api-config')
        net = self._one('network', 'easypanel')
        link = item['NetworkSettings']['Networks']['easypanel']
        endpoint = net['Containers'][ids[0]]
        require(net.get('Name') == 'easypanel' and link['NetworkID'] == net['Id']
                and link['EndpointID'] == endpoint['EndpointID']
                and link['IPAddress'] == endpoint['IPv4Address'].split('/')[0], 'proxy-endpoint')
        return stable_container(item)

    def _controller_disabled(self):
        row = panel_preparation.service_record(self.api.call('inspectComposeService', panel.service_payload()))
        require(row.get('type') == 'compose' and row.get('projectName') == panel.PROJECT
                and row.get('name') == panel.SERVICE and row.get('enabled') is False,
                'cleanup-controller-not-disabled')
        return copy.deepcopy(row)

    def _domain_absent(self, domain):
        rows = native_routing.Routing._validate_inventory(self.api.call('listDomains', {}))
        require(native_routing.Routing._matching(rows, domain) is None, 'cleanup-domain-present')
        return rows

    def _absent(self, routers, services, prefix, *, loaded):
        require(type(routers) is dict and type(services) is dict, 'cleanup-config-shape')
        for key, row in routers.items():
            require(type(key) is str and type(row) is dict and type(row.get('rule')) is str,
                    'cleanup-router-shape')
            name = key.split('@')[0]
            service = row.get('service', '')
            require(type(service) is str, 'cleanup-router-shape')
            require(not name.startswith(('http-' + prefix + '-', 'https-' + prefix + '-'))
                    and not service.split('@')[0].startswith(prefix + '-'), 'cleanup-native-router')
            config = self._router_config(row) if loaded else row
            if key in INTERNAL_ROUTERS:
                require(loaded and same(config, INTERNAL_ROUTERS[key]),
                        'cleanup-internal-router-drift')
                continue
            reviewed = self._reviewed_routers()
            if name in reviewed:
                # Exact comparison includes middlewares and unknown fields.
                require(key == (name + '@file' if loaded else name)
                        and (same(config, reviewed[name]) or
                             (loaded and self._qualified(config, reviewed[name]))),
                        'cleanup-reviewed-router-drift')
                continue
            # Only a positive literal Host, optionally narrowed by PathPrefix,
            # proves non-overlap. Never infer safety from a hostname substring:
            # renamed wildcard/negated/OR rules can match this host via direct IP.
            literal = r'(`[^`]+`|"(?:[^"\\]|\\.)*")'
            match = re.fullmatch(r'Host\(' + literal + r'\)(?:\s*&&\s*PathPrefix\('
                                 + literal + r'\))?', row['rule'])
            require(match is not None, 'cleanup-unknown-router-rule')
            token = match.group(1)
            hostname = token[1:-1] if token.startswith('`') else json.loads(token)
            require(type(hostname) is str and '*' not in hostname
                    and hostname.lower().rstrip('.') != panel.HOSTNAME, 'cleanup-host-router')
            require(panel.HOSTNAME not in json.dumps(config, sort_keys=True).lower(),
                    'cleanup-host-router')
        for key, row in services.items():
            require(type(key) is str and type(row) is dict, 'cleanup-service-shape')
            require(not key.split('@')[0].startswith(prefix + '-')
                    and ALIAS.lower() not in json.dumps(row, sort_keys=True).lower(),
                    'cleanup-native-service')

    def _router_config(self, row):
        config = copy.deepcopy(row)
        if 'status' in config:
            require(config.pop('status') == 'enabled', 'loaded-router-status')
        if 'using' in config:
            require(same(config.pop('using'), config.get('entryPoints')), 'loaded-router-using')
        if 'observability' in config:
            value = config.pop('observability')
            require(type(value) is dict and same(value, GUARD_OBSERVABILITY),
                    'loaded-router-observability')
        return config

    def _reviewed_routers(self):
        result = {**native_routing.guards(), **self.guards['http']['routers'],
                  **native_routing.legacy_routers()}
        # Exact global definitions from installed bpr()/Ea(), not a name-only allowlist.
        for entry in ('http', 'https'):
            for kind, rule, priority in (
                    ('error-page', 'HostRegexp(`.+`)', 1),
                    ('easypanel-ip', 'HostRegexp(`^[0-9.]+$`)', 2)):
                row = {'rule': rule, 'priority': priority, 'entryPoints': [entry],
                       'service': 'easypanel',
                       'middlewares': (['redirect-to-https'] if entry == 'http' else [])
                                      + (['not-found-error-page'] if kind == 'error-page' else [])}
                if entry == 'https':
                    row['tls'] = {}
                result[entry + '-' + kind] = row
        return result

    def _maintenance(self, http, owner):
        # Guard files are separate from main.yaml. Never derive ownership from rawdata.
        reserved = ('kan140-evolution-maintenance-', 'kan140-api-maintenance-')
        names = {kind: {key for key in http[kind] if key.startswith(reserved)}
                 for kind in ('routers', 'middlewares')}
        expected = {'routers': set(), 'middlewares': set()}
        if owner is not None:
            guards = [operational_host.evo_guard(owner)]
            # The panel fence can be absent before arming (see operational_exclusion).
            if any(key.startswith(reserved[1]) for keys in names.values() for key in keys):
                guards.append(maintenance_fence.guard_bytes(owner))
            for guard in guards:
                doc = decode(guard)['http']
                for kind in expected:
                    for name, rule in doc[kind].items():
                        key = name + '@file'
                        expected[kind].add(key)
                        row = http[kind].get(key)
                        require(type(row) is dict and row.get('status') == 'enabled',
                                'cleanup-maintenance-missing')
                        if kind == 'routers':
                            require(same_guard_router(self._router_config(row), rule),
                                    'cleanup-maintenance-router')
                        else:
                            config = {k: v for k, v in row.items() if k not in ('status', 'usedBy')}
                            require(same(config, rule), 'cleanup-maintenance-middleware')
        require(names == expected, 'cleanup-foreign-maintenance')
        return expected['routers']

    @staticmethod
    def _qualified(config, expected):
        refs = expected.get('middlewares')
        return bool(refs) and same(config, dict(expected, middlewares=[x+'@file' for x in refs]))

    def _native_rows(self, row, routes):
        # Compare against the two already validated generated routers. Traefik
        # computes default priority from the byte length of the rule.
        keys = set()
        for name, route in routes.items():
            key = name+'@file'
            actual = row['routers'].get(key)
            require(type(actual) is dict and actual.get('status') == 'enabled'
                    and self._qualified(self._router_config(actual),
                        dict(route, priority=len(route['rule'].encode()))), 'loaded-native-router')
            keys.add(key)
        require(not any(k+'@file' in row['routers'] for k in native_routing.SELECTORS),
                'loaded-legacy-selector')
        target = next(iter(routes.values()))['service']+'@file'
        service = row['services'].get(target)
        url = f'http://{ALIAS}:8080/'
        require(type(service) is dict and type(service.get('usedBy')) is list
                and same(dict(service, usedBy=sorted(service['usedBy'])), {
            'status': 'enabled', 'usedBy': sorted(keys), 'serverStatus': {url:'UP'},
            'loadBalancer': {'servers':[{'url':url}], 'strategy':'wrr', 'passHostHeader':True,
                             'responseForwarding':{'flushInterval':'100ms'}}}),
            'loaded-native-service')
        return keys, target

    def _loaded(self, item, prefix, maintenance_owner, routes=None):
        start = time.time_ns()
        row = self.loaded_config(item['Id'], item['Networks']['easypanel']['IPAddress'])
        require(type(row) is dict and set(row) == {'schema', 'observed_at_ns', 'proxy_id',
                    'routers', 'services', 'middlewares'} and type(row['schema']) is int
                and row['schema'] == 1 and row['proxy_id'] == item['Id']
                and type(row['observed_at_ns']) is int
                and start <= row['observed_at_ns'] <= time.time_ns(), 'loaded-read-stale')
        require(len(json.dumps(row, allow_nan=False).encode()) <= LIMIT, 'loaded-read-limit')
        require(type(row['middlewares']) is dict, 'loaded-middlewares-shape')
        require(type(row['routers']) is dict, 'cleanup-config-shape')
        owned = self._maintenance(row, maintenance_owner)
        services = row['services']
        if routes is not None:
            keys, target = self._native_rows(row, routes)
            owned |= keys
            services = {k:v for k,v in services.items() if k != target}
        self._absent({k: v for k, v in row['routers'].items() if k not in owned},
                     services, prefix, loaded=True)
        # Rawdata metadata is allowed, but never ignore routing-affecting fields.
        for name, expected in self.guards['http']['routers'].items():
            guard = row['routers'].get(name + '@file')
            require(type(guard) is dict and guard.get('status') == 'enabled', 'loaded-guard-missing')
            config = self._router_config(guard)
            require(same(config, expected), 'loaded-guard-drift')
        return copy.deepcopy({k: row[k] for k in ('routers', 'services', 'middlewares')})

    @sanitized
    def verify_loaded_native(self, domain_id, owner):
        require(maintenance_fence.hex_pin(owner, 32), 'native-maintenance-owner')
        prefix = self._installed()
        main = self._files()[0]
        domains = self._domains(domain_id)
        self._routes(main, prefix, domains, domain_id)
        routes = {k:v for k,v in decode(main)['http']['routers'].items()
                  if k.startswith(('http-'+prefix+'-', 'https-'+prefix+'-'))}
        require(len(routes) == 2, 'loaded-native-count')
        item = self._proxy()
        self._loaded(item, prefix, owner, routes)
        require(same(item, self._proxy()), 'native-proxy-drift')
        return True

    @sanitized
    def verify_removed(self, domain, *, maintenance_owner=None):
        """Bind maintenance_owner from the trusted manifest during fenced cleanup only."""
        require(maintenance_owner is None or maintenance_fence.hex_pin(maintenance_owner, 32),
                'cleanup-maintenance-owner')
        require(callable(self.loaded_config), 'loaded-reader-required')
        require(type(domain) is dict and same(domain, panel.create_domain_payload(
                    domain.get('id'), certificate_resolver='letsencrypt')), 'cleanup-domain-identity')
        prefix = self._installed()
        controller = self._controller_disabled()
        domains = self._domain_absent(domain)
        files = self._files()
        http = decode(files[0])['http']
        self._maintenance(http, None)
        self._absent(http['routers'], http['services'], prefix, loaded=False)
        item = self._proxy()
        loaded = self._loaded(item, prefix, maintenance_owner)
        require(same(item, self._proxy()) and same(loaded, self._loaded(item, prefix, maintenance_owner))
                and same(domains, self._domain_absent(domain)) and files == self._files()
                and same(controller, self._controller_disabled()), 'cleanup-read-drift')
        self._installed()
        return True

    @sanitized
    def verify_create_domain_pin(self, pin):
        require(type(pin) is str and pin == BACKEND_SHA256, 'unreviewed-create-domain-pin')
        self._installed()
        self._files()
        return {'schema': 1, 'observed_at_ns': time.time_ns(), 'pin': pin, 'workloads_started': 0}

    @sanitized
    def verify_domain_backend(self, host, domain_id, evolution_id):
        require(type(host) is str and host == panel.HOSTNAME and type(domain_id) is str
                and re.fullmatch('[A-Za-z0-9_-]{1,128}', domain_id)
                and type(evolution_id) is str and re.fullmatch('[a-f0-9]{64}', evolution_id),
                'proxy-request-identity')
        prefix = self._installed()
        files = self._files()
        domains = self._domains(domain_id)
        service = panel_preparation.service_record(self.api.call('inspectComposeService', panel.service_payload()))
        require(service.get('type') == 'compose' and service.get('projectName') == panel.PROJECT
                and service.get('name') == panel.SERVICE and service.get('enabled') is True,
                'native-controller-disabled')
        self._routes(files[0], prefix, domains, domain_id)
        network = self._network(evolution_id)
        require(same(network, self._network(evolution_id)) and same(domains, self._domains(domain_id))
                and files == self._files() and same(service, panel_preparation.service_record(
                    self.api.call('inspectComposeService', panel.service_payload()))), 'proxy-read-drift')
        self._installed()
        return {'schema': 1, 'observed_at_ns': time.time_ns(), 'host': host,
                'domain_id': domain_id, 'evolution_id': evolution_id, 'router_count': 2,
                'backend_count': 1, 'alias_count': 1, 'access_guard_count': 4}
