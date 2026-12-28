"""Private fixed-path maintenance helpers; not an exclusion authorization.

The independently reviewed operator must supply a continuously checked policy.
No actions run on import. No retries after unknown command outcomes.
"""
from contextlib import contextmanager
import copy
import hashlib
import math
import os
from pathlib import Path, PurePosixPath
import subprocess
import selectors
import stat
import sys
import time
from dataclasses import dataclass

import maintenance_fence as m
import maintenance_store as store
import maintenance_timers as timers

EVO_GUARD = '/etc/easypanel/traefik/config/kan140-evolution-maintenance.yaml'
HOST_JOURNAL = Path('/etc/clicaepede/kan140/host-maintenance.json')
RELEASE_JOURNAL = Path('/etc/clicaepede/kan140/maintenance-release.json')
HOST_UNITS = ('cron.service', 'apt-daily.timer', 'apt-daily-upgrade.timer')
CHECKPOINT_SECONDS = 120
HOST_COMMAND_SECONDS = 5
REHEARSAL_RESTORE_SECONDS = 300
HOST_JOBS = ('apt-daily.service', 'apt-daily-upgrade.service',
             'unattended-upgrades.service')
READS = ('/', '/instance/fetchInstances',
         '/instance/connectionState/clica-store-9-wa-1',
         '/webhook/find/clica-store-9-wa-1',
         '/settings/find/clica-store-9-wa-1')


def evo_guard(owner):
    m.require(m.hex_pin(owner, 32), 'invalid-owner')
    allowed = ' || '.join('Path(`'+p+'`)' for p in READS)
    rule = 'Host(`evolution-staging.clicaepede.com.br`) && !(Method(`GET`) && ('+allowed+'))'
    middleware = 'kan140-evolution-maintenance-owner'
    routers = {}
    for entry in ('http', 'https'):
        row = dict(entryPoints=[entry], rule=rule, priority=m.PRIORITY,
                   service='noop@internal', middlewares=[middleware])
        if entry == 'https':
            row['tls'] = {}
        routers['kan140-evolution-maintenance-'+entry] = row
    return m.encode(dict(http=dict(routers=routers, middlewares={middleware:dict(
        headers=dict(customResponseHeaders={m.HEADER:owner}))})))


class EvolutionGuardStore(store.Files):
    def _path(self, path):
        m.require(type(path) is str and path == EVO_GUARD, 'store-path-denied')
        return PurePosixPath(path)

    @store._safe_errors
    def delete(self, path, expected):
        target = self._path(path)
        self._expected(expected, missing=False)
        with self._parent(target) as parent:
            self._gate()
            m.require(self._read_at(parent,target)==expected,'store-cas-conflict')
            self._gate()
            os.unlink(target.name,dir_fd=parent)
            os.fsync(parent)


class _JournalFiles(store.Files):
    def _path(self, path):
        m.require(path in tuple(p.as_posix() for p in (HOST_JOURNAL, RELEASE_JOURNAL)),
                  'journal-path-denied')
        return PurePosixPath(path)

    @contextmanager
    def _parent(self, path):
        with super()._parent(path) as fd:
            m.require(stat.S_IMODE(os.fstat(fd).st_mode) == 0o700,
                      'journal-private-parent-required')
            yield fd

    def _metadata(self, info, path):
        m.require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                  and info.st_nlink == 1 and 0 < info.st_size <= m.LIMIT
                  and stat.S_IMODE(info.st_mode) == 0o600, 'journal-unsafe-entry')


class JsonJournal:
    """Private root journal; fresh exclusion covers parents and backup writer.

    read must precede write on this instance. Entry revisions detect ABA, while
    the external directory-writer exclusion closes the check/publication gap.
    No reconstruction, overwrite adoption, journal deletion or write retry.
    """
    def __init__(self, backup, runtime, path, *, policy_check, lock):
        m.require(path in (HOST_JOURNAL, RELEASE_JOURNAL), 'journal-path-denied')
        self.backup,self.runtime,self.path = backup,runtime,path
        self.check,self.lock = policy_check,lock
        self.files = _JournalFiles(self._gate)
        self.entry = None
        self.observed = False
        self.failed = False

    def _gate(self):
        m.require(self.check() is True, 'journal-policy-required')
        return True

    def read(self):
        entry = self.files.read(self.path.as_posix())
        self.entry,self.observed = entry,True
        return None if entry is None else self.runtime.json_object(entry.data)

    def write(self, before, value):
        m.require(not self.failed and self.observed, 'journal-manual-reconcile-required')
        self.failed = True
        m.require(self.lock.held() is True,'journal-lock-required')
        expected = self.entry
        m.require(self.files.read(self.path.as_posix()) == expected and
                  (None if expected is None else self.runtime.json_object(expected.data)) == before,
                  'journal-concurrent-change')
        m.require(type(value) is dict and 0 < len(m.encode(value)) <= m.LIMIT,
                  'journal-value-invalid')
        with self.files._parent(PurePosixPath(self.path.as_posix())):
            self._gate()
            self.backup.atomic_json(self.path,copy.deepcopy(value))
            m.require(self.read()==value,'journal-write-unproven')
        self.failed = False


class SharedLock:
    """The injected ownership check authenticates this caller's real flock.

    runtime depth alone is not ownership evidence. backup.locked is the reviewed
    fail-fast LOCK_NB implementation, never a blocking/retrying lock wrapper.
    """
    PREPARATION_PROTOCOL = 2
    def __init__(self, backup, runtime, *, ownership_check):
        m.require(str(backup.ROOT).replace('\\', '/') == '/var/lib/clicaepede/kan133'
                  and callable(ownership_check), 'lock-binding-required')
        self.backup,self.runtime = backup,runtime
        self.ownership_check = ownership_check
        self._generation = 0

    @property
    def acquisition_id(self):
        return getattr(self, '_generation', 0)

    def held(self):
        depth = self.runtime._lock_depth
        m.require(type(depth) is int and depth in (0,1), 'lock-depth-invalid')
        actual = self.ownership_check()
        m.require(type(actual) is bool and actual == (depth == 1), 'lock-ownership-unproven')
        return actual

    @contextmanager
    def acquire(self,timeout=1):
        m.require(type(timeout) is int and timeout==1 and not self.held(), 'lock-policy')
        with self.backup.locked(self.backup.ROOT):
            m.require(self.held(), 'lock-ownership-unproven')
            self._generation = self.acquisition_id + 1
            yield


@dataclass(frozen=True)
class HostPins:
    # Independently approved input; inventory() never produces authorization.
    policy_sha256: str
    units: tuple  # (unit, SHA256 of enabled state + ordered trusted fragments)
    sources: tuple  # (absolute source/config/executable path, SHA256)


@dataclass(frozen=True)
class Process:
    pid: int
    start: str
    argv: tuple
    exe: str
    cgroup: str
    monitor_child: tuple | None = None
    recovery_sha256: str | None = None


class FixedHostRunner:
    """Root/Linux, fixed systemctl verbs/units, bounded streaming transport.

    Killing/reaping a timed-out CLIENT does not cancel a daemon job. Any error
    after invocation is unknown outcome, never justification for retry.
    """
    PROPERTIES = timers.PROPERTIES + ('MainPID',)

    def __call__(self, action, unit):
        m.require(sys.platform == 'linux' and os.geteuid() == 0, 'host-linux-root-required')
        m.require(type(action) is str and type(unit) is str and
                  ((action == 'show' and unit in HOST_UNITS + HOST_JOBS) or
                   (action in ('stop','start') and unit in HOST_UNITS)), 'host-command-denied')
        argv = ['/usr/bin/systemctl','--system','--no-pager','--no-ask-password',action]
        if action == 'show':
            argv.append('--property='+','.join(self.PROPERTIES))
        argv.append(unit)
        p = None
        try:
            p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, shell=False, cwd='/', close_fds=True,
                                 env={'PATH':'/usr/bin:/bin','LC_ALL':'C',
                                      'SYSTEMD_PAGER':'cat','SYSTEMD_COLORS':'0'})
            deadline,total,output = time.monotonic()+HOST_COMMAND_SECONDS,0,bytearray()
            with selectors.DefaultSelector() as selector:
                for stream in (p.stdout,p.stderr):
                    os.set_blocking(stream.fileno(),False)
                    selector.register(stream,selectors.EVENT_READ)
                while selector.get_map():
                    remaining = deadline-time.monotonic()
                    m.require(remaining > 0, 'host-command-timeout')
                    for key,_ in selector.select(remaining):
                        chunk = os.read(key.fileobj.fileno(),4096)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        total += len(chunk)
                        m.require(total <= 16384, 'host-command-output-limit')
                        if key.fileobj is p.stdout:
                            output.extend(chunk)
                remaining = deadline-time.monotonic()
                m.require(remaining > 0 and p.wait(timeout=remaining) == 0,
                          'host-command-failed')
            if action != 'show':
                return None
            rows = {}
            for line in output.decode('ascii').splitlines():
                key,sep,value = line.partition('=')
                m.require(sep == '=' and key in self.PROPERTIES and key not in rows,
                          'host-show-shape')
                rows[key] = value
            required = set(self.PROPERTIES) - (set(('Result','ExecMainStatus','MainPID'))
                                               if unit.endswith('.timer') else set())
            m.require(required <= rows.keys(), 'host-show-missing')
            return rows
        except BaseException:
            raise m.Rejected('host-command-unknown-outcome') from None
        finally:
            if p is not None:
                try:
                    if p.poll() is None:
                        p.kill()
                        p.wait(timeout=1)
                except Exception:
                    raise m.Rejected('host-client-cleanup-unknown-outcome') from None
                finally:
                    p.stdout.close()
                    p.stderr.close()


def read_processes():
    """Read-only bounded /proc inventory, including sleeping queued shells.

    Never skip a PID or merge two scans. Only a confirmed vanished PID
    directory permits a fresh inventory. This snapshot is
    not exclusion: policy must continuously exclude new/manual/queued writers.
    Caller supervises callback deadlines, including a potentially stalled FS.
    """
    m.require(sys.platform == 'linux' and os.geteuid() == 0, 'host-linux-root-required')
    deadline = time.monotonic() + 5
    # Short-lived processes can exit on consecutive scans. Bound both work
    # and elapsed time; never retry the enclosing maintenance operation.
    for _ in range(8):
        snapshot = _read_process_snapshot(deadline)
        m.require(time.monotonic() < deadline, 'host-process-timeout')
        if snapshot is not None:
            return snapshot
    raise m.Rejected('host-process-unstable')


def _monitor_child(path, read, before, argv, group, *, systemd_root=False):
    # Keep the executable open across the second identity read. Docker can
    # finish before the classifier gets to this PID (or even during hashing).
    with (path / 'exe').open('rb') as image:
        info = os.fstat(image.fileno())
        m.require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 100*1024*1024
                  and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022,
                  'monitor-child-executable')
        uids = [line.split()[1:] for line in read('status').splitlines() if line.startswith(b'Uid:')]
        m.require(uids == [[b'0'] * 4], 'monitor-child-uid')
        m.require(read('cmdline') == b'\0'.join(a.encode() for a in argv) + b'\0'
                  and read('cgroup').decode('ascii') == group
                  and os.path.samestat(info, (path / 'exe').stat()), 'monitor-child-drift')
        after = read('stat')
        parent = lambda raw: int(raw.rsplit(b')', 1)[1].split()[1])
        m.require(parent(before) == parent(after)
                  and (parent(after) == 1 if systemd_root else parent(after) > 1),
                  'monitor-child-parent')
        digest = hashlib.file_digest(image, 'sha256').hexdigest()
        end = os.fstat(image.fileno())
        m.require((info.st_size, info.st_ctime_ns) == (end.st_size, end.st_ctime_ns),
                  'monitor-child-binary-drift')
        return after, (parent(after), digest)


def _read_process_snapshot(deadline):
    result = []
    with os.scandir('/proc') as entries:
        for entry in entries:
            m.require(time.monotonic() < deadline, 'host-process-timeout')
            if not entry.name.isdigit():
                continue
            m.require(len(result) < 8192, 'host-process-limit')
            path = Path('/proc') / entry.name
            def read(name):
                with (path / name).open('rb') as source:
                    data = source.read(65537)
                m.require(len(data) <= 65536, 'host-process-size')
                return data
            try:
                before = read('stat')
                argv = tuple(p.decode('utf8', 'strict') for p in read('cmdline').split(b'\0') if p)
                group = read('cgroup').decode('ascii')
                exe = os.readlink(path / 'exe') if argv else ''
                child = None
                recovery = None
                if exe == '/usr/bin/docker' and group.splitlines() == ['0::/system.slice/kan133-monitor.service']:
                    after, child = _monitor_child(path, read, before, argv, group)
                elif (group.splitlines() == ['0::/system.slice/kan133-recover.service']
                      and argv in (('/usr/bin/python3', '/opt/clicaepede/kan133/backup.py', 'recover'),
                                   ('/usr/bin/python3', '/opt/clicaepede/kan133/restore-recover.py'))):
                    after, (_, recovery) = _monitor_child(path, read, before, argv, group, systemd_root=True)
                else:
                    after = read('stat')
            except (FileNotFoundError, ProcessLookupError):
                # A missing exe alone does not establish exit. A live or
                # recycled PID at this path makes the failure ambiguous.
                try:
                    path.lstat()
                except FileNotFoundError:
                    return None
                raise
            identity = lambda raw: raw.rsplit(b')', 1)[1].split()[19]
            m.require(identity(before) == identity(after), 'host-process-reused')
            result.append(Process(int(entry.name), identity(before).decode('ascii'), argv, exe, group,
                                  child, recovery))
    return tuple(result)


class HostInventory:
    """Evidence only. No pin approval, process exemption or policy authority.

    inspect('show', unit) returns authoritative properties. trusted_file_reader
    has maintenance_timers.TrustedFile's secure parent/file reader contract.
    source_paths are supplied from independent review, never discovered TOFU.
    Unit source pins cover enabled state, fragments and ordered drop-ins, not
    volatile MainPID/active state. Executables/configs/cron queues are sources.
    """
    def __init__(self, inspect, trusted_file_reader, source_paths, *, processes=read_processes):
        self.inspect,self.files,self.sources,self.processes = inspect,trusted_file_reader,source_paths,processes

    def _file(self, path):
        p = PurePosixPath(path)
        m.require(type(path) is str and p.is_absolute() and str(p) == path
                  and '..' not in p.parts, 'host-source-path')
        f = self.files(path, 65536)
        m.require(type(f) is timers.TrustedFile and type(f.data) is bytes
                  and 0 < len(f.data) <= 65536 and f.uid == f.gid == 0
                  and type(f.mode) is int and not f.mode & 0o022, 'host-source-unsafe')
        return [path, m.sha(f.data), f.uid, f.gid, f.mode]

    def __call__(self):
        rows,pins = {},[]
        for unit in HOST_UNITS + HOST_JOBS:
            row = self.inspect('show', unit)
            m.require(type(row) is dict and row.get('Id') == row.get('Names') == unit
                      and row.get('LoadState') == 'loaded' and row.get('NeedDaemonReload') == 'no'
                      and row.get('UnitFileState') in ('enabled','disabled','static'),
                      'host-unit-unsafe')
            fragment = row['FragmentPath']
            m.require(fragment in tuple(root + unit for root in
                      ('/etc/systemd/system/','/usr/lib/systemd/system/','/lib/systemd/system/')),
                      'host-fragment-path')
            drops = row['DropInPaths'].split() if row['DropInPaths'] else []
            m.require(len(drops) <= 8 and drops == sorted(set(drops)) and all(
                p.startswith('/etc/systemd/system/'+unit+'.d/') and p.endswith('.conf')
                and PurePosixPath(p).parent == PurePosixPath('/etc/systemd/system/'+unit+'.d')
                for p in drops), 'host-dropin-path')
            pins.append((unit, m.sha(m.encode([unit, row['UnitFileState'],
                         [self._file(p) for p in [fragment] + drops]]))))
            rows[unit] = copy.deepcopy(row)
        m.require(type(self.sources) is tuple and 0 < len(self.sources) <= 128,
                  'host-sources-required')
        sources = tuple((p, self._file(p)[1]) for p in self.sources)
        return dict(units=tuple(pins), sources=sources, states=rows, processes=self.processes())


class HostScheduling:
    """Single-use, no recovery API. All callbacks bounded, fresh, trusted.

    policy_check(approved_pins) must independently validate approval AND fresh
    policy/unit/source digests, plus continuous writer/queue and parent-directory
    exclusion, before EVERY effect. Full source-list completeness is main-owned.
    process_contract(processes, states, approved_pins) must independently prove
    no unclassified in-flight/queued writer. Literal True only, never a cached
    acknowledgement. In particular an active unattended shutdown helper needs
    process/executable/source evidence; active/running alone is NOT idle.
    completion_check(proof, pins) independently proves owner/routes committed;
    call commit under backup.lock, then restore after releasing it, same object.
    Host command transport is explicitly injected: fixed verbs/units, <=5s,
    <=16KiB streaming output, no shell/retries (including timeout ambiguity).
    No host command implementation is silently selected by this library.
    """
    def __init__(self, journal, policy_check, *, approved_pins, inventory, runner,
                 lock, process_contract, completion_check, clock=time.monotonic,
                 sleep=time.sleep, rehearsal_deadline=None):
        m.require(rehearsal_deadline is None or
                  (type(rehearsal_deadline) in (int, float) and math.isfinite(rehearsal_deadline)
                   and rehearsal_deadline > clock()), 'host-rehearsal-deadline')
        self.rehearsal_deadline = rehearsal_deadline
        m.require(type(approved_pins) is HostPins and m.hex_pin(approved_pins.policy_sha256)
                  and type(approved_pins.units) is tuple
                  and all(type(p) is tuple and len(p) == 2 and m.hex_pin(p[1])
                          for p in approved_pins.units)
                  and tuple(p[0] for p in approved_pins.units) == HOST_UNITS + HOST_JOBS
                  and type(approved_pins.sources) is tuple and 0 < len(approved_pins.sources) <= 128
                  and all(type(p) is tuple and len(p) == 2 and type(p[0]) is str
                          and PurePosixPath(p[0]).is_absolute() and m.hex_pin(p[1])
                          for p in approved_pins.sources), 'host-approved-pins-required')
        m.require(len({p[0] for p in approved_pins.sources}) == len(approved_pins.sources)
                  and all(str(PurePosixPath(p)) == p and '..' not in PurePosixPath(p).parts
                          for p,_ in approved_pins.sources), 'host-source-path')
        self.journal,self.check,self.pins = journal,policy_check,approved_pins
        self.inventory,self.runner,self.lock = inventory,runner,lock
        self.restore_observation = None
        self.process_contract,self.complete = process_contract,completion_check
        self.clock,self.sleep = clock,sleep
        self.used,self.failed,self.ready = False,False,False
        self.restoring = False
        self.value,self.expected = None,None

    def _gate(self):
        m.require(not self.failed and self.check(self.pins) is True, 'host-policy-required')

    def _held(self, state):
        m.require(self.lock.held() is state, 'host-lock-state')

    def _observe(self):
        self._gate()
        # Native restoration runs this same contract inside the full frame;
        # a torn read replaces rows and processes together.
        checked = self.restoring and self.restore_observation is not None
        evidence = self.restore_observation(self.process_contract) if checked else self.inventory()
        m.require(type(evidence) is dict and evidence['units'] == self.pins.units
                  and evidence['sources'] == self.pins.sources, 'host-pin-drift')
        rows,processes = evidence['states'],evidence['processes']
        m.require(type(rows) is dict and set(rows) == set(HOST_UNITS + HOST_JOBS)
                  and type(processes) is tuple and len(processes) <= 8192
                  and all(type(p) is Process and type(p.pid) is int and p.pid > 0
                          and type(p.start) is str and p.start.isdigit()
                          and type(p.argv) is tuple and all(type(a) is str for a in p.argv)
                          and type(p.exe) is str and type(p.cgroup) is str for p in processes),
                  'host-inventory-invalid')
        # Check full argv, including shell -c text after sleep; never kill jobs.
        update_busy = False
        for p in processes:
            text = (' '.join(p.argv) + ' ' + p.exe).lower()
            m.require(not ('prune' in text and ('docker' in text or 'containerd' in text)),
                      'host-writer-process-active')
            if any(x in text for x in ('/apt-get', '/apt ', '/dpkg', 'apt.systemd.daily')):
                # Only the same committed instance may wait for an independently
                # classified updater, and never while holding backup.lock.
                m.require(self.restoring and not self.lock.held(),
                          'host-writer-process-active')
                update_busy = True
        m.require(checked or self.process_contract(processes, copy.deepcopy(rows), self.pins) is True,
                  'host-process-contract-required')
        for unit,row in rows.items():
            job = row.get('Job')
            m.require(type(job) is str and (job == '' or job.isascii() and job.isdigit())
                      and row.get('NeedDaemonReload') == 'no', 'host-unit-unsafe')
            m.require(job in ('','0'), 'host-job-pending')
            state = (row.get('ActiveState'), row.get('SubState'))
            allowed = [('inactive','dead')]
            if unit in HOST_UNITS or unit == 'unattended-upgrades.service':
                allowed.append(('active','waiting' if unit.endswith('.timer') else 'running'))
            if state not in allowed:
                m.require(unit in HOST_JOBS and state in
                          (('active','running'),('activating','start'),('activating','start-pre'),
                           ('activating','start-post'),('deactivating','stop'),('deactivating','stop-post')),
                          'host-unit-unsafe')
                raise m.Rejected('host-unit-busy')
            if unit in HOST_JOBS:
                m.require(row.get('Result') == 'success' and row.get('ExecMainStatus') == '0',
                          'host-job-failed')
        self._gate()
        if update_busy:
            raise m.Rejected('host-unit-busy')
        return copy.deepcopy(rows)

    @staticmethod
    def _state(rows):
        return {u: (rows[u]['ActiveState'], rows[u]['SubState']) for u in HOST_UNITS}

    def _save(self, stage, **progress):
        self._held(True)
        self._gate()
        m.require(self.journal.read() == self.value, 'host-journal-drift')
        value = copy.deepcopy(self.value or {})
        value.update(stage=stage, **progress)
        self.journal.write(copy.deepcopy(self.value), value)
        m.require(self.journal.read() == value, 'host-journal-unconfirmed')
        self.value = value

    def _attempt(self, fn):
        m.require(not self.failed, 'host-manual-reconcile-required')
        try:
            return fn()
        except BaseException:
            self.failed,self.ready = True,False
            raise m.Rejected('host-interrupted-manual-reconcile') from None

    def pause(self):
        def operation():
            m.require(not self.used, 'host-manual-reconcile-required')
            self.used = True
            self._held(True)
            m.require(self.journal.read() is None, 'host-manual-reconcile-required')
            before = self._observe()
            self.expected = self._state(before)
            self._save('pause-planned', schema=2, before=before,
                       pins=dict(policy_sha256=self.pins.policy_sha256,
                                 units=[list(p) for p in self.pins.units],
                                 sources=[list(p) for p in self.pins.sources]),
                       stopped=[], started=[], stop_intent=None, start_intent=None)
            for unit in HOST_UNITS:
                m.require(self._state(self._observe()) == self.expected, 'host-state-drift')
                if self.expected[unit][0] == 'active':
                    self._save('stop-intent', stop_intent=unit)
                    m.require(self._state(self._observe()) == self.expected, 'host-state-drift')
                    self._held(True)
                    self._gate()
                    self.runner('stop', unit)
                self.expected[unit] = ('inactive','dead')
                m.require(self._state(self._observe()) == self.expected, 'host-stop-unproven')
                self._save('pausing', stop_intent=None, stopped=self.value['stopped']+[unit])
            self._save('paused')
            return True
        return self._attempt(operation)

    def verify_paused(self):
        def operation():
            self._held(True)
            m.require(self.used and self.value is not None and self.value['stage'] == 'paused'
                      and self.journal.read() == self.value, 'host-pause-unproven')
            m.require(self._state(self._observe()) == self.expected, 'host-state-drift')
            return True
        return self._attempt(operation)

    def commit(self, proof):
        def operation():
            self.verify_paused()
            m.require(type(proof) is m.SuccessProof and self.complete(proof, self.pins) is True,
                      'host-independent-completion-required')
            self.proof = proof
            self._save('owner-routes-committed', completion_id=proof.completion_id)
            self.ready = True
        return self._attempt(operation)

    def _checkpoint(self, deadline, stage, **progress):
        # Busy jobs are pollable; transport/pin/policy/process ambiguity is not.
        while self.clock() < deadline:
            self._held(False)
            try:
                rows = self._observe()
            except m.Rejected as exc:
                if str(exc) not in ('host-job-pending','host-unit-busy'):
                    raise
            else:
                m.require(self._state(rows) == self.expected, 'host-state-drift')
                with self.lock.acquire(timeout=1):
                    m.require(self.clock() < deadline, 'host-idle-timeout')
                    m.require(self.complete(self.proof, self.pins) is True,
                              'host-independent-completion-required')
                    # No job polling or waiting while holding backup.lock.
                    m.require(self.clock() < deadline, 'host-idle-timeout')
                    self._save(stage, **progress)
                    m.require(self.clock() < deadline, 'host-idle-timeout')
                return
            self._held(False)
            self.sleep(min(0.1, max(0, deadline-self.clock())))
        raise m.Rejected('host-idle-timeout')

    def restore(self):
        def operation():
            m.require(self.ready, 'host-manual-reconcile-required')
            self.ready = False
            self._held(False)
            self.restoring = True
            # Only the supervised no-cut exercise supplies an outer deadline.
            # Never renew it on progress, polling or journal writes.
            now = self.clock()
            end = (now + CHECKPOINT_SECONDS if self.rehearsal_deadline is None else
                   min(self.rehearsal_deadline, now + REHEARSAL_RESTORE_SECONDS))

            def checkpoint_end():
                return min(end, self.clock() + CHECKPOINT_SECONDS)

            for unit in HOST_UNITS:
                if self.value['before'][unit]['ActiveState'] != 'active':
                    continue
                deadline = checkpoint_end()
                self._checkpoint(deadline, 'start-intent', start_intent=unit)
                self._held(False)
                m.require(self._state(self._observe()) == self.expected, 'host-state-drift')
                m.require(self.clock() < deadline, 'host-idle-timeout')
                self._gate()
                m.require(self.complete(self.proof, self.pins) is True,
                          'host-independent-completion-required')
                m.require(deadline - self.clock() > HOST_COMMAND_SECONDS, 'host-idle-timeout')
                self.runner('start', unit)
                self.expected[unit] = ('active','waiting' if unit.endswith('.timer') else 'running')
                self._checkpoint(checkpoint_end(), 'start-confirmed', start_intent=None,
                                 started=self.value['started']+[unit])
            self._checkpoint(checkpoint_end(), 'restored')
        return self._attempt(operation)
