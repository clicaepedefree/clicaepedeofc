"""Private read-only exclusion composition; MAIN must review all live bindings.

No discovery grants authority. Approved completeness/human window are operator
contracts, NOT observations. Readers below are trusted, fresh, bounded adapters;
dataclasses do not authenticate an adapter. Host/root/OS daemon compromise is
outside this scoped contract. Caller enforces the deadline with OUTER process
supervision: checking a clock cannot interrupt a blocked filesystem or callback.
No mutations, recovery, RequiredGates, native/public proof or implicit arming.

Import with the reviewed MERGED189 kan140 directory first on sys.path. Do not
install the obsolete private operational_proxy.py beside this helper. MAIN owns
that loader/install decision; this module never rewrites sys.path or sys.modules.
"""
import copy
from dataclasses import asdict, dataclass
import functools
import json
import os
from pathlib import PurePosixPath
import threading
import time

import maintenance_fence as m
from maintenance_timers import TrustedFile
import operational_host as h
import operational_proxy as p
import panel_client as panel
import panel_preparation as prep


@dataclass(frozen=True)
class BinaryIdentity:
    target: str
    sha256: str
    uid: int
    gid: int
    mode: int


@dataclass(frozen=True)
class FlockIdentity:
    # Adapter authenticates exact approved lock inode and THIS process's flock.
    lock_id: str
    pid: int
    held: bool


@dataclass(frozen=True)
class HelperIdentity:
    # source_identity must identify loaded code, not today's on-disk script.
    boot_id: str
    pid: int
    start: str
    argv: tuple
    exe: str
    exe_fd_sha256: str
    source_identity: str


TRUSTED_LISTENER = 'TRUSTED_EXISTING_OS_SHUTDOWN_LISTENER'
EXERCISE_SCOPE = 'MAINTENANCE_EXERCISE_NO_DATA_CUT'
RETURN_SCOPE = 'QA_ROUNDTRIP_GENERATION_3'


def reviewed_scope(manifest, scope):
    if manifest.get('exercise_scope') != scope:
        return False
    if scope == EXERCISE_SCOPE:
        return manifest.get('panel_source_kind') == 'fixture'
    helper = manifest.get('shutdown_helper')
    if type(helper) is not dict:
        return False
    listener = (helper.get('mode') == TRUSTED_LISTENER
                and manifest.get('approved_listener_scope') == RETURN_SCOPE
                and manifest.get('no_signal_human_window') is True
                and manifest.get('no_shutdown_human_window') is True
                and helper.get('actor_trust_assumption') == ACTOR_ASSUMPTION
                and helper.get('loaded_script_bytes') == helper.get('loaded_script_integrity') == 'UNPROVEN')
    return (scope == RETURN_SCOPE and manifest.get('panel_source_kind') == 'roundtrip'
            and manifest.get('exclusive_window') is True
            and (helper.get('mode') == 'LOADED_IDENTITY' or listener)
            and all(m.hex_pin(manifest.get(k)) for k in
                    ('returned_panel_sha256', 'legacy_route_sha256', 'instance_ids_sha256')))


REHEARSAL_SECONDS = 1800
REHEARSAL_DEADLINE = REHEARSAL_SECONDS - 20


def deadline_limit(manifest):
    if reviewed_scope(manifest, RETURN_SCOPE):
        return REHEARSAL_DEADLINE
    if (manifest.get('exercise_scope') == EXERCISE_SCOPE
            and manifest.get('panel_source_kind') == 'fixture'
            and manifest.get('exclusive_window') is True):
        return REHEARSAL_DEADLINE
    return 900
ACTOR_ASSUMPTION = 'TRUST_EXISTING_OS_LISTENER_EXCLUDING_ROOT_OS_DAEMON_COMPROMISE'


@dataclass(frozen=True)
class ExistingOSShutdownListener:
    """Actor identity ONLY. Loaded script bytes/integrity remain UNPROVEN."""
    boot_id: str
    pid: int
    start: str
    argv: tuple
    exe: str
    exe_fd_sha256: str
    cgroup: str
    main_pid: int


@dataclass(frozen=True)
class IdleBoundary:
    """Fresh bounded trusted-reader frame, NOT a self-authenticating claim.

    MAIN's reader must inspect actual /proc/locks (including blocked waiters),
    securely resolve each approved APT lock path to its kernel device/inode, and
    return apt_locks=((absolute_path, (holder_pid,...)),...) in approved order.
    Missing lock files must be distinguished from unobservable/unsafe paths.
    unit_jobs=((unit, systemctl_show_Job),...) covers the approved fixed list;
    systemd_jobs=((job_id,unit),...) is the exhaustive current systemd job queue.
    queued_shutdown and unclassified_updates are exhaustive process/queue actor
    identities, never filtered away before returning. scheduled_shutdown is None
    ONLY after independently observing /run/systemd/shutdown/scheduled absent.
    Failed, partial, cached or unreadable observations must raise, not mean empty.
    Record observed_at_ns after the actual reads, inside this invocation.
    """
    boot_id: str
    observed_at_ns: int
    apt_locks: tuple
    unit_jobs: tuple
    systemd_jobs: tuple
    queued_shutdown: tuple
    scheduled_shutdown: object
    unclassified_updates: tuple


def sanitized(fn):
    @functools.wraps(fn)
    def call(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except m.Rejected:
            raise
        except Exception:
            raise m.Rejected('exclusion-observation-failed') from None
    return call


def path_ok(path):
    return (type(path) is str and PurePosixPath(path).is_absolute()
            and str(PurePosixPath(path)) == path and '..' not in PurePosixPath(path).parts)


class Exclusion:
    PREPARATION_PROTOCOL = 2
    @sanitized
    def __init__(self, manifest, approved_sha256, *, pins, host_pins,
                 source_reader, directory_reader, binary_reader, lock,
                 independent_flock, host_inventory, process_contract,
                 helper_identity, proxy, api, timer_reader, worker_inventory,
                 guard_store, evo_store, release_journal, completion_check,
                 deadline, supervision_check, clock=time.monotonic,
                 idle_boundary_reader=None, preparation=None, preparation_check=None):
        m.require(type(manifest) is dict and m.hex_pin(approved_sha256)
                  and m.sha(m.encode(manifest)) == approved_sha256,
                  'exclusion-unapproved-manifest')
        self.manifest = copy.deepcopy(manifest)
        self.sha = approved_sha256
        self.pins, self.host_pins = pins, host_pins
        self.owner = manifest['owner']
        m.require(type(pins) is m.Pins and type(host_pins) is h.HostPins
                  and m.hex_pin(self.owner, 32) and pins.policy_sha256 == approved_sha256
                  and host_pins.policy_sha256 == approved_sha256
                  and manifest['exclusive_window'] is True
                  and manifest['complete_known_sources'] is True
                  and pins.lock_id == manifest['lock_id']
                  and pins.writer_scope_sha256 == manifest['writer_scope_sha256']
                  and m.hex_pin(pins.writer_scope_sha256)
                  and p.same(pins.timer_sha256, manifest['timer_pins'])
                  and tuple(n for n, _ in pins.timer_sha256) == m.TIMERS
                  and all(m.hex_pin(v) for _, v in pins.timer_sha256)
                  and p.same(host_pins.units, manifest['host_unit_pins'])
                  and tuple(n for n, _ in host_pins.units) == h.HOST_UNITS + h.HOST_JOBS
                  and p.same(host_pins.sources, manifest['host_source_pins']),
                  'exclusion-manifest-scope')
        for name in ('files', 'directory_entries', 'binaries'):
            rows = manifest[name]
            m.require(type(rows) is dict and 0 < len(rows) <= 256
                      and all(path_ok(k) for k in rows), 'exclusion-fixed-scope')
        m.require(type(manifest['cron_sources']) is list and manifest['cron_sources']
                  and len(set(manifest['cron_sources'])) == len(manifest['cron_sources'])
                  and all(k in manifest['files'] for k in manifest['cron_sources'])
                  and all(k in manifest['files'] for k, _ in host_pins.sources)
                  and m.hex_pin(manifest['panel_source_sha256'])
                  and type(manifest['worker_units']) is list and manifest['worker_units']
                  and len(set(manifest['worker_units'])) == len(manifest['worker_units'])
                  and all(type(u) is str and u.endswith('.service') for u in manifest['worker_units']),
                  'exclusion-incomplete-scope')
        callbacks = (source_reader, directory_reader, binary_reader, independent_flock,
                     host_inventory, process_contract, helper_identity, timer_reader,
                     worker_inventory, completion_check, supervision_check, clock)
        m.require(all(callable(c) for c in callbacks), 'exclusion-bindings-required')
        helper = manifest.get('shutdown_helper', {})
        m.require(type(helper) is dict, 'exclusion-helper-approval')
        mode = helper.get('mode', 'LOADED_IDENTITY')
        m.require(mode in ('LOADED_IDENTITY', TRUSTED_LISTENER), 'exclusion-helper-mode')
        self.listener_mode = mode == TRUSTED_LISTENER
        if self.listener_mode:
            m.require(set(helper) == {'mode', 'identity', 'loaded_script_bytes',
                      'loaded_script_integrity', 'actor_trust_assumption'}
                      and helper['loaded_script_bytes'] == 'UNPROVEN'
                      and helper['loaded_script_integrity'] == 'UNPROVEN'
                      and helper['actor_trust_assumption'] == ACTOR_ASSUMPTION
                      and reviewed_scope(manifest, manifest.get('exercise_scope'))
                      and manifest.get('no_signal_human_window') is True
                      and manifest.get('no_shutdown_human_window') is True
                      and callable(idle_boundary_reader), 'exclusion-actor-scope-required')
            approved_actor = helper['identity']
            m.require(type(approved_actor) is dict
                      and set(approved_actor) == set(ExistingOSShutdownListener.__dataclass_fields__),
                      'exclusion-actor-identity-required')
            boundary = manifest.get('idle_boundary')
            m.require(type(boundary) is dict and set(boundary) == {'apt_lock_paths', 'job_units'},
                      'exclusion-idle-scope-required')
            paths, units = boundary['apt_lock_paths'], boundary['job_units']
            m.require(type(paths) is list and 0 < len(paths) <= 16
                      and len(set(paths)) == len(paths) and all(path_ok(v) for v in paths)
                      and type(units) is list and 0 < len(units) <= 32
                      and len(set(units)) == len(units)
                      and all(type(u) is str and u.endswith(('.service', '.timer', '.target')) for u in units)
                      and set(h.HOST_UNITS + h.HOST_JOBS) <= set(units),
                      'exclusion-idle-scope-required')
        self.idle_boundary = idle_boundary_reader
        m.require(type(deadline) in (int, float) and clock() < deadline <= clock() + deadline_limit(manifest),
                  'exclusion-deadline-required')
        m.require(type(proxy) is p.ExternalCheck and type(proxy.loaded_config) is p.DockerLoadedConfig
                  and proxy.api is api, 'exclusion-proxy-binding')
        self.source, self.directories, self.binary = source_reader, directory_reader, binary_reader
        self.lock, self.flock = lock, independent_flock
        self.inventory, self.process_contract = host_inventory, process_contract
        self.helper, self.proxy, self.api = helper_identity, proxy, api
        self.timers, self.workers = timer_reader, worker_inventory
        self.guards, self.evo, self.release = guard_store, evo_store, release_journal
        self.complete, self.clock, self.end = completion_check, clock, deadline
        self.supervised, self.thread = supervision_check, threading.current_thread()
        self.armed, self.proof = None, None
        self.admin_seen = False
        self.entries = {}
        self.before, self.fence_journal = None, None
        m.require((preparation is None and preparation_check is None) or
                  (preparation is not None and callable(preparation_check)),
                  'exclusion-preparation-binding')
        self.preparation, self.preparation_check = preparation, preparation_check

    def _preparation(self):
        if self.preparation is None:
            return None
        from operational_preparation import Prepared, reference
        proof = self.preparation
        m.require(type(proof) is Prepared and proof.owner == self.owner and proof.pins == self.pins
                  and self.preparation_check(proof) == proof, 'exclusion-preparation-unproven')
        return reference(proof)

    def _boundary(self):
        m.require(threading.current_thread() is self.thread and self.clock() < self.end
                  and self.supervised() is True, 'exclusion-deadline-or-supervision')
        actual = self.flock()
        m.require(type(actual) is FlockIdentity and actual.lock_id == self.pins.lock_id
                  and type(actual.pid) is int and actual.pid == os.getpid()
                  and actual.held is True and self.lock.held() is True,
                  'exclusion-real-flock-required')

    def _sources(self):
        for path, pin in self.manifest['files'].items():
            m.require(type(pin) is dict and set(pin) == {'sha256', 'modes'}
                      and m.hex_pin(pin['sha256']) and type(pin['modes']) is list
                      and pin['modes'] and all(type(v) is int and v in (0o600, 0o644, 0o700, 0o755)
                                              for v in pin['modes']), 'exclusion-source-pin')
            item = self.source(path, 65536)
            m.require(type(item) is TrustedFile and type(item.data) is bytes
                      and 0 < len(item.data) <= 65536 and type(item.uid) is int
                      and type(item.gid) is int and item.uid == item.gid == 0
                      and type(item.mode) is int and item.mode in pin['modes']
                      and m.sha(item.data) == pin['sha256'], 'exclusion-source-drift')
        for path, names in self.manifest['directory_entries'].items():
            m.require(type(names) is list and names == sorted(set(names))
                      and all(type(n) is str and n not in ('.', '..') and '/' not in n for n in names)
                      and self.directories(path) == tuple(names), 'exclusion-source-list-drift')
        for path, pin in self.manifest['binaries'].items():
            item = self.binary(path)
            m.require(type(item) is BinaryIdentity and p.same(asdict(item), pin)
                      and path_ok(item.target) and m.hex_pin(item.sha256)
                      and type(item.uid) is int and type(item.gid) is int
                      and item.uid == item.gid == 0 and type(item.mode) is int
                      and item.mode in (0o700, 0o755), 'exclusion-binary-drift')
        config_path = '/etc/clicaepede/kan135/config.json'
        m.require(config_path in self.manifest['files'], 'exclusion-worker-config-pin')
        config = self.source(config_path, 65536)
        m.require(type(config) is TrustedFile
                  and m.sha(config.data) == self.manifest['files'][config_path]['sha256'],
                  'exclusion-source-drift')
        cfg = p.decode(config.data)
        m.require(cfg.get('billing_enabled') is False and cfg.get('whatsapp_enabled') is False,
                  'exclusion-workers-enabled')

    def _host(self):
        evidence = self.inventory()
        m.require(type(evidence) is dict and evidence['units'] == self.host_pins.units
                  and evidence['sources'] == self.host_pins.sources, 'exclusion-host-pin-drift')
        rows, procs = evidence['states'], evidence['processes']
        m.require(type(rows) is dict and set(rows) == set(h.HOST_UNITS + h.HOST_JOBS)
                  and type(procs) is tuple and len(procs) <= 8192,
                  'exclusion-host-shape')
        helpers = []
        for proc in procs:
            m.require(type(proc) is h.Process and type(proc.pid) is int and proc.pid > 0
                      and type(proc.start) is str and proc.start.isdigit()
                      and type(proc.argv) is tuple and all(type(v) is str for v in proc.argv)
                      and type(proc.exe) is str and type(proc.cgroup) is str, 'exclusion-process-shape')
            text = (' '.join(proc.argv) + ' ' + proc.exe).lower()
            m.require(not ('prune' in text and any(v in text for v in ('docker', 'containerd')))
                      and not any(v in text for v in ('/apt-get', '/apt ', '/dpkg', 'apt.systemd.daily')),
                      'exclusion-queued-writer')
            if 'unattended-upgrade' in text:
                helpers.append(proc)
        m.require(not self.listener_mode or len(helpers) == 1,
                  'exclusion-existing-listener-missing')
        for unit, row in rows.items():
            m.require(type(row) is dict and row.get('Job') in ('', '0')
                      and row.get('NeedDaemonReload') == 'no',
                      'exclusion-host-job')
            state = (row.get('ActiveState'), row.get('SubState'))
            helper_running = unit == 'unattended-upgrades.service' and state == ('active', 'running')
            m.require(state == ('inactive', 'dead') or helper_running, 'exclusion-host-not-paused')
            if unit in h.HOST_JOBS:
                m.require(row.get('Result') == 'success' and row.get('ExecMainStatus') == '0',
                          'exclusion-host-failed')
            if unit.endswith('.service') and not helper_running:
                m.require(row.get('MainPID') == '0', 'exclusion-host-process-active')
            if helper_running:
                m.require(len(helpers) == 1 and str(helpers[0].pid) == row.get('MainPID'),
                          'exclusion-helper-process')
        for proc in helpers:
            identity = self.helper(proc)
            approved = self.manifest.get('shutdown_helper')
            if self.listener_mode:
                self._existing_listener(proc, identity, rows)
                continue
            if approved.get('mode') == 'LOADED_IDENTITY':
                approved = {k: v for k, v in approved.items() if k != 'mode'}
            m.require(type(identity) is HelperIdentity and type(approved) is dict
                      and p.same(asdict(identity), approved)
                      and identity.pid == proc.pid and identity.start == proc.start
                      and identity.argv == proc.argv and identity.exe == proc.exe
                      and m.hex_pin(identity.exe_fd_sha256)
                      and type(identity.boot_id) is str and identity.boot_id
                      and type(identity.source_identity) is str and identity.source_identity
                      and '/unattended-upgrades.service' in proc.cgroup
                      and rows['unattended-upgrades.service'].get('MainPID') == str(proc.pid),
                      'exclusion-helper-unproven')
        m.require(self.process_contract(procs, copy.deepcopy(rows), self.host_pins) is True,
                  'exclusion-process-contract')

    def _existing_listener(self, proc, identity, rows):
        approved = self.manifest['shutdown_helper']['identity']
        m.require(type(identity) is ExistingOSShutdownListener
                  and p.same(asdict(identity), approved)
                  and type(identity.pid) is int and identity.pid == proc.pid
                  and type(identity.main_pid) is int and identity.main_pid == proc.pid
                  and type(identity.boot_id) is str and identity.boot_id
                  and identity.start == proc.start and identity.argv == proc.argv
                  and identity.exe == proc.exe and identity.cgroup == proc.cgroup
                  and m.hex_pin(identity.exe_fd_sha256)
                  and '/unattended-upgrades.service' in identity.cgroup
                  and rows['unattended-upgrades.service'].get('MainPID') == str(proc.pid)
                  and rows['unattended-upgrades.service'].get('ActiveState') == 'active'
                  and rows['unattended-upgrades.service'].get('SubState') == 'running',
                  'exclusion-existing-listener-identity')
        started = time.time_ns()
        frame = self.idle_boundary()
        scope = self.manifest['idle_boundary']
        m.require(type(frame) is IdleBoundary and frame.boot_id == identity.boot_id
                  and type(frame.observed_at_ns) is int
                  and started <= frame.observed_at_ns <= time.time_ns()
                  and type(frame.apt_locks) is tuple
                  and frame.apt_locks == tuple((path, ()) for path in scope['apt_lock_paths'])
                  and type(frame.unit_jobs) is tuple
                  and len(frame.unit_jobs) == len(scope['job_units'])
                  and all(type(row) is tuple and len(row) == 2 and row[0] == unit
                          and type(row[1]) is str and row[1] in ('', '0')
                          for row, unit in zip(frame.unit_jobs, scope['job_units']))
                  and type(frame.systemd_jobs) is tuple and frame.systemd_jobs == ()
                  and type(frame.queued_shutdown) is tuple and frame.queued_shutdown == ()
                  and frame.scheduled_shutdown is None
                  and type(frame.unclassified_updates) is tuple and frame.unclassified_updates == (),
                  'exclusion-existing-listener-idle-boundary')
        # Re-read boot/start/argv/exe FD/cgroup/MainPID after the boundary frame.
        m.require(self.helper(proc) == identity, 'exclusion-existing-listener-reused')

    def _workers_and_timers(self, release=None):
        rows = self.workers(tuple(self.manifest['worker_units']))
        m.require(type(rows) is dict and set(rows) == set(self.manifest['worker_units']),
                  'exclusion-worker-scope')
        for row in rows.values():
            m.require(type(row) is dict and row.get('ActiveState') == 'inactive'
                      and row.get('SubState') == 'dead' and row.get('MainPID') == '0'
                      and row.get('Job') in ('', '0') and row.get('Result') == 'success'
                      and row.get('ExecMainStatus') == '0' and row.get('NeedDaemonReload') == 'no',
                      'exclusion-worker-active')
        snap = self.timers()
        m.require(type(snap) is m.TimerSnapshot and type(snap.states) is tuple
                  and len(snap.states) == len(m.TIMERS) and snap.whatsapp_timer_off is True
                  and snap.worker_off is True, 'exclusion-timer-snapshot')
        for state, (name, pin) in zip(snap.states, self.pins.timer_sha256):
            allowed = (False, True) if self.armed is None and self.preparation is None else (False,)
            if release is not None:
                if name in release['started']:
                    allowed = (True,)
                elif name == release['start_intent']:
                    allowed = (False, True)
            m.require(type(state) is m.TimerState and state.name == name and state.pin == pin
                      and type(state.active) is bool and state.idle is True
                      and state.active in allowed, 'exclusion-timer-drift')

    def _deleted(self):
        value = self.release.read()
        if value is None:
            return None
        m.require(self.armed is not None and self.proof is not None and type(value) is dict
                  and value.get('schema') == (2 if self.preparation is not None else 1)
                  and value.get('owner') == self.owner
                  and p.same(value.get('pins'), asdict(self.pins))
                  and p.same(value.get('proof'), asdict(self.proof))
                  and value.get('evo_path') == h.EVO_GUARD
                  and value.get('stage') in ('guard-delete-intent',
                      'maintenance-committed-timer-restore-pending', 'timer-start-intent',
                      'timer-start-confirmed', 'released')
                  and value.get('deleted') in ([], ['evo'], ['evo', 'admin'])
                  and self.complete(self.proof) is True, 'exclusion-release-unproven')
        if self.preparation is not None:
            m.require(p.same(value.get('preparation'), self._preparation()),
                      'exclusion-release-preparation-drift')
        for label in ('admin', 'evo'):
            item = self.entries.get(label)
            m.require(item is not None and p.same(value.get(label), dict(
                data_hex=item.data.hex(), revision=item.revision, uid=0, gid=0, mode=0o644)),
                'exclusion-release-owner-entry')
        m.require(self.fence_journal is not None and self.before is not None
                  and p.same(value.get('fence_journal'), dict(
                      data_hex=self.fence_journal.data.hex(), revision=self.fence_journal.revision))
                  and p.same(value.get('original'), [asdict(s) for s in self.before]),
                  'exclusion-release-original-drift')
        active = [s.name for s in self.before if s.active]
        started, intent, stage = value.get('started'), value.get('start_intent'), value['stage']
        m.require(type(started) is list and len(started) <= len(active)
                  and started == active[:len(started)], 'exclusion-release-progress')
        if stage in ('guard-delete-intent', 'maintenance-committed-timer-restore-pending'):
            m.require(started == [] and intent is None, 'exclusion-release-progress')
            m.require(stage == 'guard-delete-intent' or value['deleted'] == ['evo', 'admin'],
                      'exclusion-release-progress')
        else:
            m.require(value['deleted'] == ['evo', 'admin'], 'exclusion-release-progress')
            if stage == 'timer-start-intent':
                m.require(len(started) < len(active) and intent == active[len(started)],
                          'exclusion-release-progress')
            else:
                m.require(intent is None and (bool(started) if stage == 'timer-start-confirmed'
                                             else started == active), 'exclusion-release-progress')
        return value

    def _guard(self, store, path, expected, label, deleted, loaded):
        item = store.read(path)
        absent_ok = label in deleted or (label == 'admin' and self.armed is None and not self.admin_seen)
        if item is None:
            m.require(absent_ok, 'exclusion-owned-guard-missing')
            doc = json.loads(expected)['http']
            m.require(not any(k + '@file' in loaded['routers'] for k in doc['routers'])
                      and not any(k + '@file' in loaded['middlewares'] for k in doc['middlewares']),
                      'exclusion-absent-guard-loaded')
            return
        m.require(label not in deleted and type(item) is m.Entry and item.data == expected
                  and type(item.uid) is int and type(item.gid) is int and item.uid == item.gid == 0
                  and type(item.mode) is int and item.mode == 0o644
                  and type(item.revision) is str and 0 < len(item.revision) <= 128,
                  'exclusion-foreign-guard')
        if label in self.entries:
            m.require(item == self.entries[label], 'exclusion-owned-guard-drift')
        self.entries[label] = item
        if label == 'admin':
            self.admin_seen = True
        doc = json.loads(expected)['http']
        for name, rule in doc['routers'].items():
            row = loaded['routers'].get(name + '@file')
            m.require(type(row) is dict and row.get('status') == 'enabled'
                      and p.same_guard_router(self.proxy._router_config(row), rule), 'exclusion-loaded-owner-router')
        for name, rule in doc['middlewares'].items():
            row = copy.deepcopy(loaded['middlewares'].get(name + '@file'))
            m.require(type(row) is dict and row.pop('status', None) == 'enabled',
                      'exclusion-loaded-owner-middleware')
            row.pop('usedBy', None)  # rawdata reverse-reference metadata only
            m.require(p.same(row, rule), 'exclusion-loaded-owner-middleware')

    def _panel_proxy(self, deleted):
        m.require(prep.actions_terminal(self.api.call('listActions', panel.actions_payload())) is True,
                  'exclusion-panel-active-actions')
        service = prep.service_record(self.api.call('inspectComposeService', panel.service_payload()))
        spec = service.get('source')
        pin = self.manifest['panel_source_sha256']
        if self.manifest.get('exercise_scope') == RETURN_SCOPE and self.complete.returned:
            pin = self.manifest['returned_panel_sha256']
        m.require(service.get('type') == 'compose' and service.get('projectName') == panel.PROJECT
                  and service.get('name') == panel.SERVICE and type(spec) is dict
                  and service.get('enabled') is False
                  and spec.get('type') == 'inline' and type(spec.get('content')) is str
                  and m.sha(spec['content'].encode('utf8')) == pin,
                  'exclusion-panel-source-drift')
        self.proxy._installed()
        files = self.proxy._files()
        item = self.proxy._proxy()
        started = time.time_ns()
        loaded = self.proxy.loaded_config(item['Id'], item['Networks']['easypanel']['IPAddress'])
        m.require(type(loaded) is dict and loaded.get('schema') == 1
                  and loaded.get('proxy_id') == item['Id']
                  and type(loaded.get('observed_at_ns')) is int
                  and started <= loaded['observed_at_ns'] <= time.time_ns()
                  and all(type(loaded.get(k)) is dict for k in ('routers', 'services', 'middlewares'))
                  and len(m.encode(loaded)) <= p.LIMIT, 'exclusion-loaded-stale')
        m.require(len(self.proxy.guards['http']['routers']) == 4, 'exclusion-static-guard-count')
        for name, rule in self.proxy.guards['http']['routers'].items():
            row = loaded['routers'].get(name + '@file')
            m.require(type(row) is dict and row.get('status') == 'enabled'
                      and p.same(self.proxy._router_config(row), rule), 'exclusion-static-guard-drift')
        self._guard(self.evo, h.EVO_GUARD, h.evo_guard(self.owner), 'evo', deleted, loaded)
        self._guard(self.guards, m.GUARD, m.guard_bytes(self.owner), 'admin', deleted, loaded)
        m.require(p.same(item, self.proxy._proxy()) and files == self.proxy._files(),
                  'exclusion-proxy-drift')

    @sanitized
    def check(self, owner, pins):
        self._preparation()
        m.require(owner == self.owner and type(pins) is m.Pins and pins == self.pins,
                  'exclusion-pins-drift')
        self._boundary()
        self._sources()
        self._host()
        release = self._deleted()
        self._workers_and_timers(release)
        self._panel_proxy(() if release is None else tuple(release['deleted']))
        self._boundary()
        m.require(p.same(self.release.read(), release), 'exclusion-release-journal-drift')
        return m.FenceEvidence(owner, pins, True, True, True)

    @sanitized
    def mark_armed(self, verification):
        """Caller passes f.arm()/fresh f.verify result, including NativeProbe.

        This validates identity, NOT origin of a forged Verification. Never
        substitute this method for the caller's actual FenceNativeProbe/f.verify.
        """
        m.require(self.armed is None and type(verification) is m.Verification
                  and verification.owner == self.owner
                  and verification.guard_sha256 == m.sha(m.guard_bytes(self.owner))
                  and verification.writer_scope_sha256 == self.pins.writer_scope_sha256
                  and type(verification.journal_revision) is str and verification.journal_revision,
                  'exclusion-armed-verification')
        journal = self.guards.read(m.JOURNAL)
        guard = self.guards.read(m.GUARD)
        m.require(type(journal) is m.Entry and journal.uid == journal.gid == 0
                  and journal.mode == 0o600 and journal.revision == verification.journal_revision
                  and type(guard) is m.Entry and guard.data == m.guard_bytes(self.owner),
                  'exclusion-armed-journal')
        record = p.decode(journal.data)
        before = record.get('before')
        m.require(type(before) is list and len(before) == len(m.TIMERS)
                  and all(type(v) is bool for v in before), 'exclusion-armed-journal')
        expected = dict(schema=1, owner=self.owner, pins=dict(lock_id=self.pins.lock_id,
            policy=self.pins.policy_sha256, scope=self.pins.writer_scope_sha256,
            timers=self.pins.timer_sha256), guard_sha256=m.sha(guard.data),
            guard_revision=guard.revision, before=before, stage='armed')
        if self.preparation is not None:
            expected.update(schema=2, preparation=self._preparation())
            m.require(before == [s.active for s in self.preparation.original],
                      'exclusion-preparation-original-drift')
        m.require(journal.data == m.encode(expected), 'exclusion-armed-journal')
        self.fence_journal = journal
        self.before = tuple(m.TimerState(name, pin, active, True)
                            for (name, pin), active in zip(self.pins.timer_sha256, before))
        self.armed = verification
        self.check(self.owner, self.pins)

    @sanitized
    def authorize_release(self, proof):
        m.require(self.armed is not None and type(proof) is m.SuccessProof
                  and proof.verification == self.armed and type(proof.completion_id) is str
                  and 0 < len(proof.completion_id) <= 128, 'exclusion-release-proof')
        self.check(self.owner, self.pins)
        m.require(self.complete(proof) is True, 'exclusion-independent-completion')
        self.proof = proof
        return m.ReleaseAuthorization(proof)
