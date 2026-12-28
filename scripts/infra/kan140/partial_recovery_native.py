"""Native partial recovery integration on disposable GitHub CI ONLY.

NOT a VPS command, production acceptance, live panel/UI proof, or GO-live gate.
No production name/policy constants are changed. Fixed names are safe ONLY on
an exclusively owned disposable runner; all nine fixed volumes must be absent.
The real Coordinator.reconcile_partial, Engine/UnixEngineAPI, Files, backup
lock/atomic writer, runtime publication/loader and both rollback collectors run.

Honest boundary: LocalPanel is an in-process disabled fixture controller, NOT
Easypanel. FixtureCoordinator replaces ONLY production preflight, with explicit
CI isolation checks; it never claims REQUIRED_GATES or production approval.
Only backup/runtime ROOT/MANIFEST/SENTINEL bindings move to a private CI root,
as in the native fixtures. No service/volume/transport policy is patched.

Run only from a reviewed checkout (base root:root 0700):
  GITHUB_ACTIONS=true KAN140_PARTIAL183_NATIVE=true python3 -B this-file.py \
    --repo /checkout --base /var/lib/kan140-partial183 \
    --image <preloaded-busybox-digest-reference> --exclusive-disposable-daemon \
    --reviewed-full-spec-transport

Suggested image (user-resolved digest; explicit pull belongs to CI setup):
  busybox:1.37.0-musl@sha256:5624bb6777cf469b1fb50ae3f981b15d2715ee2fffaf20b9998cfb7843726835
Image MUST be preloaded, digest-pinned, Linux, have /bin/sh, sleep and test,
and declare no VOLUMES. No pulls/builds, credentials, app entrypoints, SSH,
WAN access, published ports, application routes, cutover or prune. A private
internal overlay carries synthetic sleepers only. The evolution ROLE is a
sleep process, NOT an Evolution/WhatsApp/bot process. Bot stays OFF.

Run budget: 130s work + <=40s cleanup, outer alarm 175s. SIGKILL cannot execute
finally: durable exact ownership intent and pins remain for manual recovery;
there is deliberately no automatic replay/cleanup command. Cleanup mismatch
or timeout is fatal and retains the journal, never broadens removal scope.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
import traceback
import uuid


ENV = {'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
       'LANG': 'C', 'LC_ALL': 'C', 'PYTHONDONTWRITEBYTECODE': '1'}
LABEL = 'clicaepede.kan140.partial183-native'
BASE = Path('/var/lib/kan140-partial183')
SAFE_PHASE = 'ci-guards'


def require(value, code):
    if not value:
        raise RuntimeError(code)


def trusted(path):
    require(path.is_absolute() and path.resolve() == path, 'noncanonical-path')
    for parent in (*reversed(path.parents), path):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                and not info.st_mode & 0o022, 'untrusted-directory')


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Docker:
    def __init__(self, root, end):
        self.root, self.end = root, end

    def execute(self, args, deadline):
        left = min(self.end, deadline) - time.monotonic()
        require(left > 0, 'docker-deadline')
        result = subprocess.run(
            ['docker', '--host', 'unix:///var/run/docker.sock', '--config', str(self.root), *args],
            env=ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=min(5, left), check=False)
        require(result.returncode == 0, 'docker-command-failed')
        require(len(result.stdout) <= 2 * 1024 ** 2, 'docker-response-limit')
        return result.stdout

    def run(self, *args):
        return self.execute(args, self.end)

    def inspect(self, kind, identity):
        rows = json.loads(self.run(kind, 'inspect', identity))
        require(type(rows) is list and len(rows) == 1, 'inspect-shape')
        return rows[0]

    def names(self, kind):
        args = [kind, 'ls']
        if kind == 'container':
            args.append('--all')
        field = 'Names' if kind == 'container' else 'Name'
        return self.run(*args, '--format', '{{.' + field + '}}').decode().splitlines()


class LocalPanel:
    """Durable local controller with no deploy/start operation or network client.

    The one 'done' action is committed only after actual Engine inspection has
    proved the synthetic services stopped; this is not a live panel receipt.
    """
    def __init__(self, files, panel):
        self.files, self.panel = files, panel

    def call(self, operation, payload, **kwargs):
        if operation == 'inspectComposeService':
            return self.files.read('fixture-controller.json')
        if operation == 'listActions':
            return self.files.read('fixture-controller-actions.json')['actions']
        raise RuntimeError('fixture-panel-mutation-denied')


def cleanup_resource(docker, row, identity, save):
    """Absence after a timed-out create is not proof that it cannot arrive late."""
    kind, name = row['kind'], row['name']
    if name in docker.names(kind):
        identity(row)
        docker.run(kind, 'rm', row['pin']['id'] if kind in ('service', 'network') else name)
    elif row.get('create_ack') is not True and 'pin' not in row:
        row['cleanup_ambiguous'] = True
        save()
        raise RuntimeError('create-outcome-unresolved')
    require(name not in docker.names(kind), 'owned-resource-remains')
    row['removed'] = True
    save()


def pending_owned_tasks(docker, service_ids, owner):
    pending = []
    for cid in docker.run('container', 'ls', '--all', '--quiet', '--no-trunc').decode().split():
        try:
            item = docker.inspect('container', cid)
        except RuntimeError as exc:
            # Swarm can remove a task between listing and inspecting it.
            if str(exc) != 'docker-command-failed':
                raise
            current = docker.run('container', 'ls', '--all', '--quiet', '--no-trunc').decode().split()
            require(cid not in current, 'task-inspect-failed-container-still-present')
            continue
        labels = item['Config']['Labels'] or {}
        if labels.get('com.docker.swarm.service.id') in service_ids:
            require(labels.get(LABEL) == owner, 'foreign-task-during-cleanup')
            pending.append(cid)
    return pending


def run(args):
    global SAFE_PHASE
    require(sys.platform == 'linux' and os.geteuid() == 0, 'linux-root-required')
    require(os.environ.get('GITHUB_ACTIONS') == 'true'
            and os.environ.get('KAN140_PARTIAL183_NATIVE') == 'true'
            and args.exclusive_disposable_daemon and args.reviewed_full_spec_transport,
            'disposable-ci-explicit-review-required')
    require(re.fullmatch(r'[^\s@$]+@sha256:[a-f0-9]{64}', args.image), 'pinned-image-required')
    require(args.base == BASE, 'private-ci-base-required')
    trusted(BASE)
    require(stat.S_IMODE(BASE.stat().st_mode) == 0o700, 'private-ci-base-mode')
    here = args.repo.resolve() / 'scripts/infra/kan140'
    require(here.is_dir(), 'checkout-required')
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(here))
    import managed_cutover as managed
    import managed_lifecycle as lifecycle
    import panel_client as panel
    import rollback_freshness as freshness
    import engine_transport
    import volume_transfer

    token = uuid.uuid4().hex
    root = BASE / token
    root.mkdir(mode=0o700)
    trusted(root)
    runtime = load('_partial183_runtime', here.parent / 'kan133/runtime.py')
    # Explicit root binding only; preserve EVERY original service/volume policy.
    runtime.ROOT, runtime.MANIFEST, runtime.SENTINEL = root, root / 'ownership.json', root / 'managed'
    sys.modules['runtime'] = runtime
    backup = load('_partial183_backup', here.parent / 'kan133/backup.py')
    backup.ROOT = root
    files = lifecycle.Files(backup, runtime)
    work_end = time.monotonic() + 130
    docker = Docker(root, work_end)
    resources, failures, evidence = [], [], []
    network = 'kan140-partial183-' + token
    journal = {'schema': 1, 'fixture': 'partial183-native-v1', 'owner': token,
               'resources': resources, 'production_acceptance': False,
               'panel_ui_proven': False, 'bot_enabled': False}

    def save():
        backup.atomic_json(root / 'fixture-intent.json', journal)

    def intend(kind, name, labels):
        global SAFE_PHASE
        require(name not in docker.names(kind), 'pre-create-name-collision')
        row = {'kind': kind, 'name': name, 'labels': labels, 'absent_before_create': True,
               'create_ack': False}
        resources.append(row)
        SAFE_PHASE = 'create-' + kind + '-intent'
        journal['phase'] = SAFE_PHASE
        save()  # File AND directory fsync before Docker mutation, including timeouts.
        return row

    def identity(row):
        current = docker.inspect(row['kind'], row['name'])
        kind, name = row['kind'], row['name']
        labels = current['Spec']['Labels'] if kind == 'service' else current['Labels']
        require(labels == row['labels'], 'cleanup-or-inspection-foreign-owner')
        if kind == 'volume':
            path = docker_root / 'volumes' / name / '_data'
            require(current['Name'] == name and current['Driver'] == 'local'
                    and current['Scope'] == 'local' and current.get('Options') in (None, {})
                    and current['Mountpoint'] == str(path), 'volume-policy')
            trusted(path.parent)
            with freshness._absolute(str(path.parent), docker.end, trusted=True) as parent:
                with freshness._target_data(parent, docker.end) as (_, birth):
                    pin = {'metadata': {k: current[k] for k in
                           ('Name', 'Driver', 'Scope', 'Options', 'Mountpoint', 'CreatedAt', 'Labels')},
                           'birth': birth}
        else:
            require((current['Spec']['Name'] if kind == 'service' else current['Name']) == name,
                    'object-name-drift')
            pin = {'id': current['ID'] if kind == 'service' else current['Id']}
        if 'pin' in row:
            require(row['pin'] == pin, 'owned-object-replaced')
        else:
            # An ambiguous create can be adopted ONLY by the recorded exact
            # absent name + fresh unguessable owner. Persist its birth before use.
            row['pin'] = pin
            save()
        return current

    def label_args(labels):
        return [part for k, v in labels.items() for part in ('--label', k + '=' + v)]

    def source_path(name):
        row = next(r for r in resources if r['kind'] == 'volume' and r['name'] == name)
        identity(row)
        return docker_root / 'volumes' / name / '_data'

    def marker(path, data):
        fd = os.open(path / 'synthetic-only', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        backup.sync_dir(path)

    def isolation():
        require(time.monotonic() < work_end, 'work-deadline')
        info = json.loads(docker.run('info', '--format', '{{json .}}'))
        require(info['OSType'] == 'linux' and info['Swarm']['ControlAvailable'] is True
                and info['Swarm']['LocalNodeState'] == 'active', 'single-manager-swarm-required')
        nodes = json.loads(docker.run('node', 'ls', '--format', '{{json .ID}}').decode().strip())
        require(nodes == info['Swarm']['NodeID'], 'single-node-daemon-required')
        owned_services = [r for r in resources if r['kind'] == 'service']
        require(set(docker.names('service')) == {r['name'] for r in owned_services}, 'foreign-service')
        ids = set()
        for row in owned_services:
            service = identity(row)
            ids.add(service['ID'])
            spec = service['Spec']
            task = spec['TaskTemplate']['ContainerSpec']
            require(task['Image'] == args.image and task.get('Command') == ['/bin/sh']
                    and task.get('Args') == ['-ec', 'exec sleep 300']
                    and not task.get('Secrets') and not task.get('Configs')
                    and not spec.get('EndpointSpec', {}).get('Ports'), 'non-synthetic-service')
            netrow = next(r for r in resources if r['kind'] == 'network')
            require([n['Target'] for n in spec['TaskTemplate']['Networks']] == [netrow['pin']['id']],
                    'service-network-drift')
        for item in docker.run('container', 'ls', '--all', '--quiet', '--no-trunc').decode().split():
            container = docker.inspect('container', item)
            require(container['Config']['Labels'].get('com.docker.swarm.service.id') in ids
                    and container['Config']['Labels'].get(LABEL) == token
                    and container['Config']['Image'] == args.image
                    and not container['HostConfig'].get('PortBindings'), 'foreign-container')
        if any(r['kind'] == 'network' for r in resources):
            net = identity(next(r for r in resources if r['kind'] == 'network'))
            require(net['Internal'] is True and net['Driver'] == 'overlay'
                    and not net.get('Ingress') and not net.get('Attachable'), 'network-not-isolated')

    class FixtureCoordinator(lifecycle.Coordinator):
        # No fake REQUIRED_GATES callback: production preflight is explicitly
        # outside this native integration's claim. Core reconciliation unchanged.
        def preflight(self):
            isolation()
            self.engine.ready()
            require(callable(self.source_freshness), 'real-collector-required')
            self.rollback_targets_ready()
            require(not any((root / n).exists() for n in ('maintenance.json', 'restore_lease.json')),
                    'fixture-maintenance-pending')

    class FaultCoordinator(FixtureCoordinator):
        fault_phase = None

        def mutate(self, phase, operation):
            global SAFE_PHASE
            SAFE_PHASE = phase
            def interrupted_operation():
                if phase == self.fault_phase == 'publish-swarm':
                    # Controlled IN-PROCESS fault injection, not SIGKILL evidence.
                    # The original runtime.publish body is unchanged. Only the
                    # real syscall boundary is wrapped; real replace and directory
                    # fsync finish before interrupting, BEFORE manifest replace.
                    real_replace = os.replace
                    def replace_then_interrupt(source, destination):
                        result = real_replace(source, destination)
                        if Path(destination) == runtime.SENTINEL:
                            backup.sync_dir(root)
                            raise lifecycle.Interrupted()
                        return result
                    os.replace = replace_then_interrupt
                    try:
                        return operation()
                    finally:
                        os.replace = real_replace
                result = operation()  # REAL Engine CAS before its done checkpoint.
                if phase == self.fault_phase:
                    raise lifecycle.Interrupted()
                return result
            return super().mutate(phase, interrupted_operation)

    def coordinator(fault=None):
        global SAFE_PHASE
        SAFE_PHASE = 'fresh-coordinator-' + (fault or 'resume')
        # Discard prior transport after EVERY interruption; no replay snapshot.
        transport = engine_transport.UnixEngineAPI(request_timeout=5,
                     overall_timeout=max(1, work_end - time.monotonic()))
        transport.version()
        engine = lifecycle.Engine(transport, full_spec_reviewed=args.reviewed_full_spec_transport)
        c = (FaultCoordinator if fault else FixtureCoordinator)(
            api=LocalPanel(files, panel), engine=engine, backup=backup, runtime=runtime,
            stage=forbidden, transfer=forbidden, fixture=None, gates=None, files=files,
            # Isolated synthetic workload has no provider or messaging credentials.
            quiet_check=lambda cid: True,
            rollback_freshness=freshness.RollbackFreshness(docker, runtime, timeout=20),
            rollback_targets=freshness.RollbackTargets(docker, runtime, timeout=20),
            seconds=max(1, min(60, work_end - time.monotonic())))
        if fault:
            c.fault_phase = fault
        return c

    def forbidden(*args, **kwargs):
        raise RuntimeError('reconcile-must-not-stage-copy-or-deploy')

    def snapshots():
        return {r['name']: docker.inspect('service', r['name'])
                for r in resources if r['kind'] == 'service'}

    try:
        SAFE_PHASE = 'empty-daemon-and-fixed-name-guards'
        require(not docker.names('container') and not docker.names('service'), 'nonempty-daemon')
        all_names = set(managed.OLD_VOLUMES.values()) | set(runtime.VOLUMES.values()) | set(runtime.SWARM_VOLUMES.values())
        require(len(all_names) == 9 and not all_names.intersection(docker.names('volume')),
                'fixed-original-managed-or-rollback-volume-exists')
        info = json.loads(docker.run('info', '--format', '{{json .}}'))
        docker_root = Path(info['DockerRootDir'])
        trusted(docker_root / 'volumes')
        isolation()
        image = docker.inspect('image', args.image)
        require(image['Os'] == 'linux' and not image['Config'].get('Volumes'), 'preloaded-no-volumes-image-required')
        journal['sources'] = {str(p.relative_to(args.repo.resolve())): hashlib.sha256(p.read_bytes()).hexdigest()
                              for p in [*here.glob('*.py'), here.parent / 'kan133/runtime.py',
                                        here.parent / 'kan133/backup.py'] if not p.name.endswith('_test.py')}
        save()
        for name in sorted(all_names):
            phase = 'rollback' if name in runtime.SWARM_VOLUMES.values() else 'synthetic'
            labels = {volume_transfer.OWNER_LABEL: token, volume_transfer.PHASE_LABEL: phase}
            row = intend('volume', name, labels)
            docker.run('volume', 'create', '--driver', 'local', *label_args(labels), name)
            row['create_ack'] = True
            save()
            identity(row)
            require(not list(source_path(name).iterdir()), 'new-volume-not-empty')
        old, copied = [], []
        SAFE_PHASE = 'synthetic-copy-and-native-manifests'
        for role in lifecycle.ROLES:
            original = source_path(managed.OLD_VOLUMES[role])
            source = source_path(runtime.VOLUMES[role])
            target = source_path(runtime.SWARM_VOLUMES[role])
            marker(original, b'SYNTHETIC-original-' + role.encode())
            marker(source, b'SYNTHETIC-current-after-managed-write-' + role.encode())
            # Real native copy of newly created fixture-only data. Both endpoints
            # are checked owned local volumes; receipts come from native scans.
            marker(target, (source / 'synthetic-only').read_bytes())
            scan_end = min(work_end, time.monotonic() + 20)
            old.append(freshness.filesystem_manifest(original, scan_end))
            copied.append(freshness.filesystem_manifest(source, scan_end))
            require(freshness.filesystem_manifest(target, scan_end) == copied[-1], 'copy-not-equal')
        require(old != copied, 'fixture-needs-newer-managed-data')
        collector = freshness.RollbackFreshness(docker, runtime, timeout=20)
        targets = freshness.RollbackTargets(docker, runtime, timeout=20)
        SAFE_PHASE = 'native-freshness-and-statx-capture'
        with backup.locked(root):
            require(collector(copied, deadline=work_end) == tuple(copied), 'source-freshness')
            pins = targets.capture(copied, deadline=work_end)
            require(targets.verify(pins, deadline=work_end) is True, 'native-birth-proof')
            files.write('fixture-copy.json', {'cutover': old, 'rollback': copied, 'targets': pins})
        netrow = intend('network', network, {LABEL: token})
        docker.run('network', 'create', '--driver', 'overlay', '--internal',
                   '--label', LABEL + '=' + token, network)
        netrow['create_ack'] = True
        save()
        net = identity(netrow)
        records = {}
        for role in lifecycle.ROLES:
            name = runtime.SWARM_PROJECT + '_' + role
            labels = {'com.docker.stack.namespace': runtime.SWARM_PROJECT, LABEL: token}
            row = intend('service', name, labels)
            docker.run('service', 'create', '--detach', '--no-resolve-image', '--name', name,
                *label_args(labels), '--container-label', LABEL + '=' + token,
                '--container-label', 'com.docker.stack.namespace=' + runtime.SWARM_PROJECT,
                '--network', network, '--replicas', '0', '--restart-condition', 'none',
                '--read-only', '--limit-cpu', '0.10', '--limit-memory', '32m',
                '--log-driver', 'none', '--stop-grace-period', '1s',
                '--mount', 'type=volume,source=' + managed.OLD_VOLUMES[role] + ',target=' + managed.DESTINATIONS[role],
                '--health-cmd', 'test -f ' + managed.DESTINATIONS[role] + '/synthetic-only',
                '--health-interval', '1s', '--health-timeout', '1s', '--health-retries', '2',
                '--entrypoint', '/bin/sh', args.image, '-ec', 'exec sleep 300')
            row['create_ack'] = True
            save()
            records[role] = {'service': identity(row)}
        isolation()
        require(not docker.names('container'), 'fixture-services-not-stopped')
        SAFE_PHASE = 'durable-partial-recovery-fixture-state'
        compose = {'services': {r: {'image': args.image, 'secrets': [], 'configs': []}
                                for r in lifecycle.ROLES}, 'configs': {}, 'secrets': {}}
        stage = {'generation': 2, 'compose': compose, 'source_sha256': lifecycle.digest(compose),
                 'records': records, 'mount_hashes': {}}
        with backup.locked(root):
            files.write('compose.json', compose)
            files.write('fixture-controller.json', {'enabled': False,
                        'source': {'type': 'inline', 'content': json.dumps(compose)}})
            files.write('fixture-controller-actions.json', {'actions': [
                {'projectName': panel.PROJECT, 'serviceName': panel.SERVICE, 'status': 'done'}]})
            files.write('managed', {'schema': 1, 'generation': 2})
            files.write('ownership.json', {'schema': 1, 'state': 'recovering', 'generation': 3})
            files.write('lifecycle.json', {'schema': 1, 'project': lifecycle.PROJECT,
                'phase': 'fixture-complete-copy', 'rollback_started': True,
                'data_authority': 'managed-may-have-written', 'stage': stage,
                'cutover_copy': old, 'rollback_copy': copied, 'rollback_targets': pins})
        for fault in ('reconcile-rebind-postgres', 'publish-swarm'):
            try:
                coordinator(fault).reconcile_partial()
            except lifecycle.Interrupted:
                require(files.read('lifecycle.json')['phase'] == fault + '-intent', 'fault-not-at-intent')
                evidence.append(fault + (': real-sentinel-replaced-manifest-not-written'
                                if fault == 'publish-swarm' else ': real-rebind-before-checkpoint'))
            else:
                raise RuntimeError('fault-not-reached')
            if fault == 'reconcile-rebind-postgres':
                actual = snapshots()
                for role in lifecycle.ROLES:
                    spec = actual[runtime.SWARM_PROJECT + '_' + role]['Spec']
                    require(spec['Mode']['Replicated']['Replicas'] == 0, 'premature-resume')
                    expected = runtime.SWARM_VOLUMES[role] if role == 'postgres' else managed.OLD_VOLUMES[role]
                    require(spec['TaskTemplate']['ContainerSpec']['Mounts'][0]['Source'] == expected,
                            'partial-rebind-oracle')
            else:
                require(files.read('managed') == {'schema': 1, 'generation': 3}, 'sentinel-not-replaced')
                require(files.read('ownership.json') == {'schema': 1, 'state': 'recovering', 'generation': 3},
                        'manifest-published-before-injected-interruption')
        before = snapshots()
        result = coordinator().reconcile_partial()
        require(result == {'runtime': 'swarm', 'generation': 3, 'routing_included': False}, 'result-oracle')
        require(snapshots() == before, 'resume-reissued-service-update')
        owner = runtime.load()
        require(owner == files.read('lifecycle.json')['rollback_publication'], 'missing-manifest-not-completed')
        require(owner['volumes'] == runtime.SWARM_VOLUMES, 'wrong-published-volumes')
        before = snapshots()
        scoped = coordinator()
        with scoped.operation_scope():
            require(runtime._lock_depth == 1, 'scope-lock-depth-before')
            require(scoped.reconcile_partial() == result, 'idempotent-result')
            require(runtime._lock_depth == 1, 'scope-lock-depth-after')
        require(runtime._lock_depth == 0, 'scope-lock-not-released')
        evidence.append('shared-lock-scope: depth-one-across-reconciliation')
        require(snapshots() == before and runtime.load() == owner, 'idempotent-runtime-drift')
        with backup.locked(root):
            require(collector(copied, deadline=work_end) == tuple(copied), 'managed-source-drift')
            require(targets.verify(pins, deadline=work_end) is True, 'target-birth-drift')
        evidence.append('fresh-coordinator-idempotent: no-service-version-or-spec-change')
        journal['result'] = {'status': 'native-fixture-pass', 'evidence': evidence,
                             'production_acceptance': False, 'panel_ui_proven': False}
        save()
    finally:
        failed_phase = SAFE_PHASE
        SAFE_PHASE = 'own-only-cleanup'
        journal['last_work_phase'] = failed_phase
        docker.end = time.monotonic() + 40
        # Cleanup only exact durable intents, not resources discovered by prefix.
        # Pin drift is fatal. Services first, then wait for their exact tasks to go.
        for kind in ('service', 'container', 'network', 'volume'):
            if kind == 'container':
                try:
                    while True:
                        sids = {r['pin']['id'] for r in resources if r['kind'] == 'service' and 'pin' in r}
                        pending = pending_owned_tasks(docker, sids, token)
                        if not pending:
                            break
                        require(time.monotonic() < docker.end - 5, 'task-cleanup-timeout')
                        time.sleep(0.2)
                except Exception:
                    failures.append('exact-owned-service-tasks-not-removed')
                continue
            for row in reversed(resources):
                if row['kind'] != kind:
                    continue
                try:
                    cleanup_resource(docker, row, identity, save)
                except Exception:
                    failures.append(kind + ':' + row['name'])
        journal['cleanup'] = {'verified': not failures, 'failed_exact_resources': failures}
        save()
        require(not failures, 'own-only-cleanup-incomplete-journal-retained')
        SAFE_PHASE = failed_phase
    return {'status': journal['result']['status'], 'evidence': evidence, 'cleanup_verified': True,
            'journal': str(root / 'fixture-intent.json'), 'production_acceptance': False,
            'panel_ui_proven': False, 'bot_enabled': False, 'cutover': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, required=True)
    parser.add_argument('--base', type=Path, default=BASE)
    parser.add_argument('--image', required=True)
    parser.add_argument('--exclusive-disposable-daemon', action='store_true')
    parser.add_argument('--reviewed-full-spec-transport', action='store_true')
    args = parser.parse_args()
    require(sys.platform == 'linux', 'linux-only-no-docker-access')
    os.umask(0o077)

    def interrupted(signum, frame):
        raise RuntimeError('fixture-signal-or-total-deadline')

    for sig in (signal.SIGALRM, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupted)
    signal.setitimer(signal.ITIMER_REAL, 175)
    try:
        print(json.dumps(run(args), sort_keys=True))
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


if __name__ == '__main__':
    try:
        main()
    except BaseException as error:
        # Do not print private Engine responses, exception payloads or tracebacks.
        print(json.dumps({'status': 'fail', 'production_acceptance': False,
                          'panel_ui_proven': False, 'bot_enabled': False,
                          'phase': SAFE_PHASE,
                          'code': 'native-fixture-failed-see-private-intent',
                          'error_type': type(error).__name__,
                          'frames': [{'file': Path(frame.filename).name, 'line': frame.lineno}
                                     for frame in traceback.extract_tb(error.__traceback__)[-6:]]}))
        raise SystemExit(1)
