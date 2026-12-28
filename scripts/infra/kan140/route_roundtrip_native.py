"""KAN-140 synthetic routing only. GitHub-hosted ubuntu-24.04, local Docker.

Preload the two digest-pinned images below in CI (no pulls in this test).
From repository root:
KAN140_ROUTE_ROUNDTRIP_NATIVE=true python3 -B -m unittest discover -s scripts/infra/kan140 -p route_roundtrip_native_test.py -v

No real panel, public TLS, authentication, writer or data proof. Both dummy
servers are stateless; the transaction's gates represent local observations.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import native_routing as nr
import panel_access


OPT_IN = 'KAN140_ROUTE_ROUNDTRIP_NATIVE'
TRAEFIK = 'docker.io/library/traefik:3.7.13@sha256:3429c14149401de2ac82fc72ddc6a92642332b90deb3012301ff211b9d2d0f18'
PYTHON = 'docker.io/library/python:3.13-alpine3.22@sha256:7f7ee17311e0273954ffe76a7b84a2d8c8ecf16f9992e780e4d46c86175df431'
ACCESS = nr.encode(panel_access.access_guards('192.0.2.7', 'panel.invalid'))
BEFORE = nr.encode({'http': {
    'routers': {**nr.guards(), **nr.legacy_routers()},
    'services': {nr.LEGACY_SERVICE: nr.legacy_service()},
    'middlewares': {'kan131-https': {
        'redirectScheme': {'scheme': 'https', 'permanent': True}}},
}})


def enabled():
    return (sys.platform == 'linux' and os.getenv(OPT_IN) == 'true'
            and os.getenv('GITHUB_ACTIONS') == 'true'
            and os.getenv('RUNNER_OS') == 'Linux'
            and os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted'
            and os.getenv('ImageOS', '').startswith('ubuntu'))


def publish(path, raw):
    temporary = path.with_suffix('.tmp')
    temporary.write_bytes(raw)
    temporary.replace(path)


class Store:
    def __init__(self, root):
        self.route = root / 'route.json'
        self.record = root / 'journal.json'
        self.config = root / 'dynamic'
        self.config.mkdir()
        (self.config / 'access.yaml').write_bytes(ACCESS)
        self.cas_route(None, BEFORE)

    def read_route(self):
        return self.route.read_bytes()

    def read_record(self):
        return self.record.read_bytes() if self.record.exists() else None

    def fenced(self):
        # Private temp directory, single writer, read-only container mount.
        return (self.config / 'access.yaml').read_bytes() == ACCESS

    def cas(self, path, expected, raw):
        current = nr.digest(path.read_bytes()) if path.exists() else None
        nr.require(self.fenced() and current == expected, 'fixture-cas')
        publish(path, raw)

    def cas_record(self, expected, raw):
        self.cas(self.record, expected, raw)

    def cas_route(self, expected, raw):
        doc = nr.decode(raw)
        routers = nr.validate_route(doc, nr.guards(), legacy=False)
        self.cas(self.route, expected, raw)
        # Use Traefik's generated default certificate; never configure ACME.
        if nr.SELECTORS[1] in routers:
            routers[nr.SELECTORS[1]]['tls'] = {}
        publish(self.config / 'legacy.yaml', nr.encode(doc))


class Panel:
    def __init__(self, config):
        self.file = config / 'managed.yaml'
        self.domains = []
        self.calls = []

    def call(self, operation, payload, *, domain_evidence=None):
        self.calls.append(operation)
        if operation == 'createDomain':
            nr.require(not self.domains and payload['host'] == nr.HOST, 'fixture-create')
            rule = 'Host(`' + payload['host'] + '`)'
            secure = {'entryPoints': ['https'], 'service': 'managed', 'tls': {}}
            # Separate host proves the managed service is live even while
            # priority 100 still shadows both generated selectors.
            publish(self.file, nr.encode({'http': {
                'routers': {
                    'managed-http': {'entryPoints': ['http'], 'rule': rule,
                                     'middlewares': ['kan131-https'], 'service': 'managed'},
                    'managed-https': {**secure, 'rule': rule},
                    'preproof': {**secure, 'rule': 'Host(`preproof.invalid`)'},
                },
                'services': {'managed': {'loadBalancer': {'servers': [
                    {'url': 'http://127.0.0.1:8081'}]}}},
            }}))
            self.domains.append({**payload, 'id': 'fixture-server-id'})
        else:
            nr.require(operation == 'destroyDomain' and self.domains == [domain_evidence]
                       and payload == {'id': 'fixture-server-id'}, 'fixture-delete')
            self.file.unlink()
            self.domains.clear()


SERVERS = """
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'old' if self.server.server_port == 8080 else b'managed')

old = HTTPServer(('127.0.0.1', 8080), Handler)
Thread(target=old.serve_forever, daemon=True).start()
HTTPServer(('127.0.0.1', 8081), Handler).serve_forever()
"""

# Run inside the isolated namespace. Never resolve the Host header, use
# environment proxies, or follow a redirect. Retry asynchronous file reloads.
PROBE = """
import http.client as http
import ssl, sys, time

host, target, shadow = sys.argv[1:]
def get(name, tls):
    conn = (http.HTTPSConnection('127.0.0.1', 8443, timeout=1,
            context=ssl._create_unverified_context()) if tls else
            http.HTTPConnection('127.0.0.1', 8000, timeout=1))
    try:
        conn.request('GET', '/check', headers={'Host': name})
        response = conn.getresponse()
        return response.status, response.read(), response.getheader('Location')
    finally:
        conn.close()

def matches(name, expected):
    status, body, _ = get(name, True)
    if expected == 'blocked':
        return status == 418
    return status == 200 and body == expected.encode()

deadline = time.monotonic() + 15
while time.monotonic() < deadline:
    try:
        status, _, location = get(host, False)
        redirect = (status in (301, 308) and location == 'https://' + host + '/check')
        if ((status == 418 if target == 'blocked' else redirect)
                and matches(host, target) and matches('preproof.invalid', shadow)
                and all(get(name, tls)[0] == 418 for tls in (False, True)
                        for name in ('unknown.invalid', 'panel.invalid', 'painel.clicaepede.com.br'))):
            sys.exit(0)
    except (OSError, http.HTTPException):
        pass
    time.sleep(.2)
sys.exit('fixture route mismatch: ' + target + '/' + shadow)
"""


def exercise(store, probe):
    panel = Panel(store.config)
    phases = []

    def observe(target, shadow='blocked'):
        nr.require(store.fenced(), 'access-drift')
        probe(target, shadow)
        phases.append((target, shadow))
        return True

    def cleanup(domain):
        nr.require(domain['id'] == 'fixture-server-id' and not panel.domains
                   and not panel.file.exists(), 'managed-still-present')
        return observe('blocked')

    routing = nr.Routing(panel, store, lambda: panel.domains, domain_id='fixture-request',
                         fence=store.fenced, proxy_cleanup=cleanup)
    routing.begin(nr.digest(BEFORE))
    routing.registerNative(lambda: observe('old'))
    routing.cutLegacy(lambda: observe('old', 'managed'))
    routing.verifyNative(lambda: observe('managed', 'managed'))
    routing.rollbackRoutes(lambda: observe('managed', 'managed'))
    observe('old')
    row = nr.decode(store.read_record())
    nr.require(store.read_route() == BEFORE and row['restored'] and row['delete_verified']
               and not row['external_verified'] and panel.calls == ['createDomain', 'destroyDomain']
               and not panel.domains, 'roundtrip-incomplete')
    return phases


def run():
    nr.require(enabled(), 'github-ubuntu-opt-in-required')
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='kan140-') as tmp, ExitStack() as stack:
        root = Path(tmp)
        store = Store(root)

        def docker(*args):
            return subprocess.run(
                ['/usr/bin/docker', '--host=unix:///var/run/docker.sock',
                 '--config', str(root / 'empty-docker-config'), *args],
                env={'PATH': '/usr/bin:/bin', 'HOME': tmp}, check=True,
                stdout=subprocess.PIPE, text=True, timeout=30).stdout.strip()

        def start(*args):
            cid = docker('create', '--pull=never', '--read-only', '--cap-drop=ALL',
                         '--security-opt=no-new-privileges', *args)
            stack.callback(docker, 'rm', '-fv', cid)
            docker('start', cid)
            return cid

        proxy = start('--network=none', '--add-host=clica-evolution-qa_evolution:127.0.0.1',
                      '--mount', f'type=bind,src={store.config},dst=/dynamic,readonly',
                      TRAEFIK, '--entrypoints.http.address=127.0.0.1:8000',
                      '--entrypoints.https.address=127.0.0.1:8443',
                      '--providers.file.directory=/dynamic', '--providers.file.watch=true',
                      '--global.checknewversion=false', '--global.sendanonymoususage=false')
        backend = start('--network=container:' + proxy, PYTHON, 'python', '-B', '-c', SERVERS)

        def probe(target, shadow):
            docker('exec', backend, 'python', '-B', '-c', PROBE, nr.HOST, target, shadow)

        return exercise(store, probe)
