"""Fixed, read-only Linux adapters. Import never performs I/O.

These observations are not a complete exclusion policy or permission to pause
anything. An independently supervised operator owns the human/writer contract.
All errors are static; process arguments and credential-bearing data stay local.
"""
from dataclasses import asdict
try:
    import grp
    import pwd
except ImportError:
    grp = None
    pwd = None
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

import maintenance_fence as m
import operational_exclusion as x
import operational_host as h
import maintenance_unit_files as unit_files
from maintenance_timers import TrustedFile

STATE_PROPERTIES = 'Id,LoadState,FragmentPath,DropInPaths,NeedDaemonReload,ActiveState,SubState,MainPID,ControlPID,Job'
APP_COMPLETION_PROPERTIES = (STATE_PROPERTIES + ',Type,Result,ExecMainStatus,ExecMainPID,'
    'ExecMainStartTimestampMonotonic,ExecMainExitTimestampMonotonic,InvocationID,TriggeredBy')
RECOVER_UNIT = 'kan133-recover.service'
RECOVER_POST_PROPERTIES = APP_COMPLETION_PROPERTIES + ',ExecStartPost,InactiveEnterTimestampMonotonic'
POST_TIME = (r'\[(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun) [0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01]) '
             r'(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9] -03\]')
RECOVER_POST = re.compile(
    r'\{ path=/usr/bin/python3 ; argv\[\]=/usr/bin/python3 /opt/clicaepede/kan133/restore-recover\.py ; '
    rf'ignore_errors=no ; start_time={POST_TIME} ; stop_time={POST_TIME} ; '
    r'pid=([1-9][0-9]{0,9}) ; code=exited ; status=0 \}')
APP_UNITS = tuple(timer[:-6]+'.service' for timer in m.TIMERS)
RESTORE_UNITS = APP_UNITS + ('apt-daily.service','apt-daily-upgrade.service')

def signature(info):
    return tuple(getattr(info, name) for name in ('st_dev', 'st_ino', 'st_mode',
        'st_uid', 'st_gid', 'st_nlink', 'st_size', 'st_mtime_ns', 'st_ctime_ns'))


def read_bounded(path, limit):
    with open(path, 'rb', buffering=0) as stream:
        data = stream.read(limit + 1)
    m.require(len(data) <= limit, 'reader-size-limit')
    return data


def lock_rows(raw):
    """Preserve blocked waiters too; malformed kernel observations reject."""
    m.require(type(raw) is bytes and len(raw) <= 2 * 1024 * 1024, 'locks-size')
    result = []
    for line in raw.decode('ascii').splitlines():
        cells = line.split()
        m.require(len(cells) in (8, 9) and cells[0].endswith(':'), 'locks-shape')
        blocked = cells[1] == '->'
        if blocked:
            cells.pop(1)
        m.require(len(cells) == 8 and cells[1] in ('FLOCK', 'POSIX', 'OFDLCK', 'LEASE')
                  and cells[2] in ('ADVISORY', 'MANDATORY', 'ACTIVE', 'BREAKING', 'BREAKER')
                  and cells[3] in ('READ', 'WRITE', 'UNLCK'), 'locks-shape')
        device = cells[5].split(':')
        m.require(len(device) == 3 and cells[4].lstrip('-').isdigit()
                  and device[2].isdigit(), 'locks-identity')
        identity = '%x:%x:%d' % (int(device[0], 16), int(device[1], 16), int(device[2]))
        result.append(dict(kind=cells[1], pid=int(cells[4]), identity=identity,
                           blocked=blocked, mode=cells[3], start=cells[6], end=cells[7]))
    return tuple(result)


class Readers:
    PREPARATION_PROTOCOL = 2
    def __init__(self, manifest, *, deadline, clock=time.monotonic):
        m.require(type(manifest) is dict and type(deadline) in (int, float)
                  and clock() < deadline <= clock() + x.deadline_limit(manifest), 'readers-scope')
        self.manifest = json.loads(m.encode(manifest))
        self.end, self.clock = deadline, clock

    def boundary(self):
        m.require(os.name == 'posix' and os.geteuid() == 0 and self.clock() < self.end,
                  'reader-boundary')
        if 'apt_sandbox_uid' in self.manifest:
            account = pwd.getpwnam('_apt')
            m.require(type(self.manifest['apt_sandbox_uid']) is int and account.pw_uid > 0
                      and account.pw_uid == self.manifest['apt_sandbox_uid']
                      and account.pw_shell in ('/bin/false','/usr/sbin/nologin','/sbin/nologin'),
                      'reader-apt-sandbox-identity')
        return True

    def source(self, path, limit):
        self.boundary()
        m.require(path in self.manifest['files'] and type(limit) is int and 0 < limit <= 65536,
                  'reader-source-scope')
        pin = self.manifest['files'][path]
        m.require(type(pin) is dict and set(pin) == {'sha256','modes'} and m.hex_pin(pin['sha256'])
                  and type(pin['modes']) is list and pin['modes'], 'reader-source-pin')
        deadline = min(self.end,time.monotonic()+5)
        first = unit_files._observe(path,tuple(pin['modes']),limit,deadline)
        second = unit_files._observe(path,tuple(pin['modes']),limit,deadline)
        m.require(first == second and m.sha(first[0]) == pin['sha256'], 'reader-source-drift')
        self.boundary()
        return TrustedFile(first[0],0,0,first[3])

    def directory(self, path):
        self.boundary()
        m.require(path in self.manifest['directory_entries']
                  and path in self.manifest['directory_metadata'], 'directory-unapproved')
        target = Path(path)
        for parent in (target, *target.parents):
            info = parent.lstat()
            m.require(stat.S_ISDIR(info.st_mode) and parent.resolve(strict=True) == parent,
                      'directory-parent')
            if parent == target:
                m.require(dict(uid=info.st_uid, gid=info.st_gid, mode=stat.S_IMODE(info.st_mode))
                          == self.manifest['directory_metadata'][path], 'directory-metadata')
                if path == '/var/spool/cron/crontabs':
                    group = grp.getgrgid(997)
                    m.require(info.st_uid == 0 and info.st_gid == 997
                              and stat.S_IMODE(info.st_mode) == 0o1730
                              and group.gr_name == 'crontab' and group.gr_mem == [], 'crontab-policy')
                else:
                    m.require(info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022,
                              'directory-owner')
            else:
                m.require(info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022,
                          'directory-parent-owner')
        before = target.lstat()
        names = tuple(sorted(os.listdir(target)))
        m.require(len(names) <= 256 and names == tuple(sorted(os.listdir(target)))
                  and signature(before) == signature(target.lstat()), 'directory-drift')
        m.require(names == tuple(self.manifest['directory_entries'][path]), 'directory-list-drift')
        self.boundary()
        return names

    def binary(self, path):
        self.boundary()
        m.require(path in self.manifest['binaries'], 'binary-unapproved')
        approved = self.manifest['binaries'][path]
        invocation = Path(path)
        target = invocation.resolve(strict=True)
        m.require(str(target) == approved['target'], 'binary-target')
        for parent in target.parents:
            info = parent.lstat()
            m.require(stat.S_ISDIR(info.st_mode) and parent.resolve(strict=True) == parent
                      and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022,
                      'binary-parent')
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            before = os.fstat(fd)
            m.require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                      and 0 < before.st_size <= 100 * 1024 * 1024, 'binary-file')
            with os.fdopen(os.dup(fd), 'rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            result = x.BinaryIdentity(str(target), digest, before.st_uid, before.st_gid,
                                      stat.S_IMODE(before.st_mode))
            m.require(asdict(result) == approved
                      and signature(before) == signature(os.fstat(fd)) == signature(target.lstat())
                      and invocation.resolve(strict=True) == target, 'binary-drift')
            self.boundary()
            return result
        finally:
            os.close(fd)

    def flock(self):
        self.boundary()
        path = Path('/var/lib/clicaepede/kan133/backup.lock')
        for parent in path.parents:
            info = parent.lstat()
            m.require(stat.S_ISDIR(info.st_mode) and parent.resolve(strict=True) == parent
                      and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022,
                      'lock-parent')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            info = os.fstat(fd)
            m.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                      and info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o600,
                      'lock-file')
            identity = '%x:%x:%d' % (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
            m.require(identity == self.manifest['lock_id']
                      and signature(info) == signature(path.lstat()), 'lock-id-drift')
            rows = lock_rows(read_bounded('/proc/locks', 2 * 1024 * 1024))
            held = [row for row in rows if row['identity'] == identity and row['pid'] == os.getpid()
                    and not row['blocked'] and row['kind'] == 'FLOCK' and row['mode'] == 'WRITE'
                    and row['start'] == '0' and row['end'] == 'EOF']
            m.require(len(held) <= 1, 'lock-observation-ambiguous')
            return x.FlockIdentity(identity, os.getpid(), len(held) == 1)
        finally:
            os.close(fd)

    def helper(self, process):
        self.boundary()
        expected = self.manifest['shutdown_helper']['identity']
        m.require(type(process) is h.Process and process.pid == expected['pid'], 'listener-pid')
        root = Path('/proc') / str(process.pid)
        def frame():
            return (read_bounded('/proc/sys/kernel/random/boot_id', 128).decode().strip(),
                    read_bounded(root/'stat', 65536).rsplit(b')', 1)[1].split()[19].decode(),
                    tuple(v.decode() for v in read_bounded(root/'cmdline', 65536).split(b'\0') if v),
                    os.readlink(root/'exe'), read_bounded(root/'cgroup', 65536).decode())
        before = frame()
        with open(root/'exe', 'rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        pid_raw = subprocess.check_output(['/usr/bin/systemctl', '--system', '--no-pager',
            '--no-ask-password', 'show', 'unattended-upgrades.service', '-p', 'MainPID', '--value'],
            timeout=5, stderr=subprocess.DEVNULL)
        m.require(len(pid_raw) <= 128 and pid_raw.strip().isdigit(), 'listener-unit-pid')
        result = x.ExistingOSShutdownListener(before[0], process.pid, before[1], before[2],
            before[3], digest, before[4], int(pid_raw.strip()))
        m.require(frame() == before and x.p.same(asdict(result), expected)
                  and (process.start, process.argv, process.exe, process.cgroup) == before[1:],
                  'listener-identity-drift')
        self.boundary()
        return result

    def _show(self, unit, properties):
        allowed = set(self.manifest['idle_boundary']['job_units']) | set(self.manifest['worker_units']) | set(RESTORE_UNITS)
        completion = (properties == APP_COMPLETION_PROPERTIES and unit in APP_UNITS
                      or properties == RECOVER_POST_PROPERTIES and unit == RECOVER_UNIT)
        m.require(unit in allowed and (completion or properties in ('Job',
            'ActiveState,SubState,MainPID,Job,Result,ExecMainStatus,NeedDaemonReload', STATE_PROPERTIES)), 'show-scope')
        raw = subprocess.check_output(['/usr/bin/systemctl', '--system', '--no-pager',
            '--no-ask-password', 'show', unit, '--property=' + properties,
            *(['--all'] if completion else [])],
            timeout=5, stderr=subprocess.DEVNULL)
        m.require(len(raw) <= 16384, 'show-size')
        result = {}
        for row in raw.decode('ascii').splitlines():
            key, separator, value = row.partition('=')
            m.require(separator == '=' and key in properties.split(',') and key not in result,
                      'show-shape')
            result[key] = value
        m.require(set(result) == set(properties.split(',')), 'show-incomplete')
        return result

    def state(self, unit):
        self.boundary()
        m.require(unit in RESTORE_UNITS, 'restore-state-unit-denied')
        result = self._show(unit, STATE_PROPERTIES)
        self.boundary()
        return result

    def image(self, process):
        from operational_restore import ProcessImage
        self.boundary()
        m.require(type(process) is h.Process, 'process-image-input')
        root = Path('/proc')/str(process.pid)
        def frame():
            values = read_bounded(root/'stat',65536).rsplit(b')',1)[1].split()
            status = read_bounded(root/'status',65536).decode('ascii')
            uid_rows = [line.split()[1:] for line in status.splitlines() if line.startswith('Uid:')]
            m.require(len(uid_rows) == 1 and len(uid_rows[0]) == 4
                      and all(value.isdigit() for value in uid_rows[0]), 'process-image-uid')
            uid = int(uid_rows[0][1])
            return (values[19].decode(),int(values[1]),
                    tuple(value.decode() for value in read_bounded(root/'cmdline',65536).split(b'\0') if value),
                    os.readlink(root/'exe'),uid,
                    read_bounded(root/'cgroup',65536).decode())
        before = frame()
        m.require((process.start,process.argv,process.exe,process.cgroup)
                  == (before[0],before[2],before[3],before[5]), 'process-image-reused')
        with open(root/'exe','rb') as stream:
            info = os.fstat(stream.fileno())
            m.require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= 100*1024*1024,
                      'process-image-size')
            digest = hashlib.file_digest(stream,'sha256').hexdigest()
            m.require(signature(info) == signature(os.fstat(stream.fileno())), 'process-image-drift')
        m.require(frame() == before, 'process-image-exec-changed')
        self.boundary()
        return ProcessImage(process.pid,before[0],before[1],before[2],before[3],digest,before[4],before[5])

    def workers(self, units):
        self.boundary()
        m.require(type(units) is tuple and units == tuple(self.manifest['worker_units']), 'worker-scope')
        result = {unit: self._show(unit,
                  'ActiveState,SubState,MainPID,Job,Result,ExecMainStatus,NeedDaemonReload') for unit in units}
        self.boundary()
        return result

    def _unit_jobs(self):
        # One fresh systemctl invocation per frame. Bind each block to its
        # explicit Id; never infer identity from output position alone.
        units = tuple(self.manifest['idle_boundary']['job_units'])
        m.require(0 < len(units) <= 32 and all(type(u) is str and
                  re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_.@:-]*\.(service|timer|target)', u)
                  for u in units) and len(set(units)) == len(units), 'job-unit-scope')
        raw = subprocess.check_output(['/usr/bin/systemctl', '--system', '--no-pager',
            '--no-ask-password', 'show', *units, '--property=Id,Job'],
            timeout=5, stderr=subprocess.DEVNULL)
        m.require(len(raw) <= 65536, 'job-unit-size')
        blocks = raw.decode('ascii').removesuffix('\n').split('\n\n')
        m.require(len(blocks) == len(units), 'job-unit-count')
        jobs = []
        for unit, block in zip(units, blocks):
            lines = block.split('\n')
            m.require(len(lines) == 2 and lines[0] == 'Id=' + unit and
                      re.fullmatch(r'Job=[0-9]*', lines[1]), 'job-unit-shape')
            jobs.append((unit, lines[1][4:]))
        return tuple(jobs)

    def check_calendar(self):
        """Avoid known calendar collisions before PREP, never authorize a job."""
        self.boundary()
        timers = ('motd-news.timer', 'fwupd-refresh.timer', 'sysstat-summary.timer', 'logrotate.timer')
        raw = subprocess.check_output(['/usr/bin/systemctl', '--system', '--no-pager',
            '--no-ask-password', 'list-timers', '--output=json', *timers],
            timeout=5, stderr=subprocess.DEVNULL)
        m.require(len(raw) <= 16384, 'calendar-size')
        rows = json.loads(raw)
        m.require(type(rows) is list and len(rows) == len(timers)
                  and all(type(row) is dict and row.get('unit') in timers
                          and row.get('activates') == row['unit'][:-6]+'.service'
                          and type(row.get('next')) is int for row in rows)
                  and {row['unit'] for row in rows} == set(timers), 'calendar-invalid')
        # systemd JSON timestamps are Unix microseconds, not monotonic.
        cutoff = time.time_ns() // 1000 + x.REHEARSAL_SECONDS * 1_000_000
        m.require(all(row['next'] > cutoff for row in rows), 'calendar-window-conflict')
        self.boundary()
        return True

    def idle(self):
        started_us = time.monotonic_ns() // 1000
        first = self._idle_frame()
        # sysstat runs every ten minutes. Never mask a queue entry: only
        # re-observe once after proving a single collection has finished.
        if (x.deadline_limit(self.manifest) != x.REHEARSAL_DEADLINE
                or len(first.systemd_jobs) != 1 or first.systemd_jobs[0][1] != 'sysstat-collect.service'
                or not self._otherwise_idle(first)):
            return first
        ended = self._collection_finished(started_us)
        self._collection_job(first.systemd_jobs[0][0], first.boot_id, ended)
        fresh = self._idle_frame()
        m.require(fresh.boot_id == first.boot_id and fresh.systemd_jobs == ()
                  and self._otherwise_idle(fresh), 'idle-collection-drift')
        return fresh

    @staticmethod
    def _otherwise_idle(frame):
        return (not frame.queued_shutdown and frame.scheduled_shutdown is None
                and not frame.unclassified_updates
                and all(not owners for _, owners in frame.apt_locks)
                and all(job in ('', '0') for _, job in frame.unit_jobs))

    def _collection_finished(self, started_us):
        self.boundary()
        expected = dict(Id='sysstat-collect.service', Type='oneshot', LoadState='loaded',
            ActiveState='inactive', SubState='dead', Result='success', Job='',
            MainPID='0', ControlPID='0', ExecMainStatus='0', DropInPaths='',
            NeedDaemonReload='no', TriggeredBy='sysstat-collect.timer',
            FragmentPath='/usr/lib/systemd/system/sysstat-collect.service')
        fields = ','.join(expected) + ',ExecMainExitTimestampMonotonic'
        raw = subprocess.check_output(['/usr/bin/systemctl', '--system', '--no-pager',
            '--no-ask-password', 'show', 'sysstat-collect.service', '--property='+fields],
            timeout=5, stderr=subprocess.DEVNULL)
        m.require(len(raw) <= 4096, 'idle-collection-size')
        rows = raw.decode('ascii').splitlines()
        result = dict(row.split('=', 1) for row in rows)
        ended = result.pop('ExecMainExitTimestampMonotonic', '')
        m.require(len(rows) == len(expected)+1 and result == expected and ended.isdigit()
                  and started_us <= int(ended) <= time.monotonic_ns()//1000,
                  'idle-collection-unproven')
        self.boundary()
        return int(ended)

    def _collection_job(self, job, boot, ended):
        self._completed_job('sysstat-collect.service', 'sysstat-collect.timer', job, boot, ended)

    def completed_app(self, unit, job, pid, boot, started_us, post_pid=None):
        """Prove a just-exited oneshot, never authorize a live process."""
        self.boundary()
        m.require(type(unit) is str and unit in APP_UNITS and type(job) is str
                  and re.fullmatch('[1-9][0-9]{0,9}', job)
                  and (pid is None or type(pid) is int and pid > 1)
                  and (post_pid is None or unit == RECOVER_UNIT and type(post_pid) is int
                       and 1 < post_pid <= 4194304)
                  and type(boot) is str and re.fullmatch('[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', boot)
                  and type(started_us) is int and started_us > 0, 'app-completion-scope')
        timer = unit[:-8] + '.timer'
        properties = APP_COMPLETION_PROPERTIES if post_pid is None else RECOVER_POST_PROPERTIES
        row = self._show(unit, properties)
        expected = dict(Id=unit, Type='oneshot', LoadState='loaded', ActiveState='inactive',
            SubState='dead', Result='success', MainPID='0', ControlPID='0',
            ExecMainStatus='0', DropInPaths='', NeedDaemonReload='no', TriggeredBy=timer,
            FragmentPath='/etc/systemd/system/'+unit)
        m.require(type(row) is dict and set(row) == set(properties.split(','))
                  and all(row.get(k) == v for k, v in expected.items()) and row['Job'] in ('', '0')
                  and type(row['ExecMainPID']) is str and re.fullmatch('[1-9][0-9]{0,9}', row['ExecMainPID'])
                  and 1 < int(row['ExecMainPID']) <= 4194304
                  and (pid is None or row['ExecMainPID'] == str(pid))
                  and all(type(row[k]) is str and re.fullmatch('[1-9][0-9]{0,19}', row[k])
                          for k in ('ExecMainStartTimestampMonotonic','ExecMainExitTimestampMonotonic'))
                  and type(row['InvocationID']) is str and re.fullmatch('[0-9a-f]{32}', row['InvocationID'])
                  and row['InvocationID'] != '0'*32, 'app-completion-state')
        began = int(row['ExecMainStartTimestampMonotonic'])
        ended = int(row['ExecMainExitTimestampMonotonic'])
        # During start-post the main process may already have exited.
        inactive = None
        if post_pid is not None:
            post = row['ExecStartPost']
            match = RECOVER_POST.fullmatch(post) if type(post) is str else None
            stamp = row['InactiveEnterTimestampMonotonic']
            m.require(match and match[1] == str(post_pid) and match[1] != row['ExecMainPID']
                      and type(stamp) is str and re.fullmatch('[1-9][0-9]{0,19}', stamp),
                      'app-completion-post')
            inactive = int(stamp)
            m.require(ended < inactive, 'app-completion-post-window')
        finished = ended if inactive is None else inactive
        m.require(0 < began <= ended and started_us <= finished <= time.monotonic_ns()//1000,
                  'app-completion-window')
        try:
            self._completed_job(unit, timer, job, boot, ended, row['InvocationID'], inactive)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise m.Rejected('app-completion-malformed') from None
        m.require(self._show(unit, properties) == row, 'app-completion-drift')
        self.boundary()
        return True

    def _completed_job(self, unit, timer, job, boot, ended, expected_invocation=None, inactive=None):
        # Query the latest pair, not a filtered historical match: a different
        # invocation between list-jobs and proof must invalidate the sample.
        raw = subprocess.check_output(['/usr/bin/journalctl', '-b', '_PID=1',
            'UNIT='+unit, 'JOB_TYPE=start', '-n', '2', '-o', 'json',
            '--output-fields=JOB_ID,MESSAGE_ID,JOB_RESULT,INVOCATION_ID,_BOOT_ID',
            '--no-pager'], timeout=5, stderr=subprocess.DEVNULL)
        m.require(len(raw) <= 8192 and len(raw.splitlines()) == 2, 'idle-collection-journal')
        start, done = (json.loads(line) for line in raw.splitlines())
        invocation = start.get('INVOCATION_ID')
        if expected_invocation is not None:
            m.require(invocation == expected_invocation
                      and 0 < int(start['__MONOTONIC_TIMESTAMP']) <= ended
                      and (inactive is None or inactive < int(done['__MONOTONIC_TIMESTAMP']))
                      and int(done['__MONOTONIC_TIMESTAMP']) <= time.monotonic_ns()//1000,
                      'app-completion-invocation')
        m.require(type(invocation) is str and re.fullmatch('[0-9a-f]{32}', invocation)
                  and all(row.get('JOB_ID') == job and row.get('INVOCATION_ID') == invocation
                          and row.get('_BOOT_ID') == boot.replace('-', '') for row in (start,done))
                  and start.get('MESSAGE_ID') == '7d4958e842da4a758f6c1cdc7b36dcc5'
                  and done.get('MESSAGE_ID') == '39f53479d3a045ac8e11786248231fbf'
                  and done.get('JOB_RESULT') == 'done'
                  and int(start['__MONOTONIC_TIMESTAMP']) <= ended <= int(done['__MONOTONIC_TIMESTAMP']),
                  'idle-collection-job-mismatch')
        self.boundary()
        raw = subprocess.check_output(['/usr/bin/systemctl', '--system', '--no-pager',
            '--no-ask-password', 'list-timers', '--output=json', timer],
            timeout=5, stderr=subprocess.DEVNULL)
        m.require(len(raw) <= 4096, 'idle-collection-timer-size')
        timers = json.loads(raw)
        m.require(type(timers) is list and len(timers) == 1
                  and timers[0].get('unit') == timer
                  and timers[0].get('activates') == unit
                  and type(timers[0].get('last')) is int
                  and 0 <= int(start['__REALTIME_TIMESTAMP']) - timers[0]['last'] <= 1_000_000,
                  'idle-collection-trigger')
        self.boundary()

    @staticmethod
    def _queue(raw):
        m.require(len(raw) <= 65536, 'job-queue-size')
        queue = []
        for row in raw.decode('ascii').splitlines():
            cells = row.split()
            m.require(len(cells) == 4 and cells[0].isdigit(), 'job-queue-shape')
            if cells[1] in APP_UNITS:
                m.require(cells[2] == 'start' and cells[3] in ('waiting', 'running')
                          and not cells[0].startswith('0'), 'idle-application-job')
            if cells[1] == 'sysstat-collect.service':
                m.require(cells[2:] == ['start','running'] and int(cells[0]) > 0,
                          'idle-collection-job')
            queue.append((cells[0], cells[1]))
        m.require(not any(unit == 'motd-news.service' for _, unit in queue),
                  'idle-motd-news-job')
        return tuple(queue)

    def _idle_frame(self):
        self.boundary()
        boot = read_bounded('/proc/sys/kernel/random/boot_id', 128).decode().strip()
        approved = self.manifest['shutdown_helper']['identity']
        m.require(boot == approved['boot_id'], 'idle-boot-drift')
        locks = lock_rows(read_bounded('/proc/locks', 2 * 1024 * 1024))
        paths = self.manifest['idle_boundary']['apt_lock_paths']
        apt = []
        for name in paths:
            path = Path(name)
            for parent in path.parents:
                info = parent.lstat()
                m.require(stat.S_ISDIR(info.st_mode) and parent.resolve(strict=True) == parent
                          and info.st_uid == info.st_gid == 0 and not info.st_mode & 0o022,
                          'apt-lock-parent')
            try:
                info = path.lstat()
            except FileNotFoundError:
                m.require(not os.path.lexists(path), 'apt-lock-reappeared')
                apt.append((name, ()))
                continue
            m.require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                      and info.st_nlink == 1 and not info.st_mode & 0o022, 'apt-lock-metadata')
            identity = '%x:%x:%d' % (os.major(info.st_dev), os.minor(info.st_dev), info.st_ino)
            holders = tuple(sorted({row['pid'] for row in locks if row['identity'] == identity}))
            m.require(signature(info) == signature(path.lstat()), 'apt-lock-drift')
            apt.append((name, holders))
        jobs = self._unit_jobs()
        raw = subprocess.check_output(['/usr/bin/systemctl', '--system', '--no-pager',
            '--no-ask-password', 'list-jobs', '--no-legend', '--plain'], timeout=5,
            stderr=subprocess.DEVNULL)
        queue = self._queue(raw)
        processes = h.read_processes()
        helpers = [proc for proc in processes if proc.pid == approved['pid']]
        m.require(len(helpers) == 1, 'idle-listener-missing')
        self.helper(helpers[0])
        updates, shutdown = [], []
        for proc in processes:
            if proc.pid == approved['pid']:
                continue
            text = (' '.join(proc.argv) + ' ' + proc.exe).lower()
            if any(token in text for token in ('/apt-get', '/apt ', '/dpkg', 'apt.systemd.daily',
                                               'unattended-upgrade')):
                updates.append((proc.pid, proc.start))
            if any(token in text for token in ('/shutdown', '/reboot', '/poweroff', '/halt',
                'systemctl reboot', 'systemctl poweroff', 'systemctl halt')):
                shutdown.append((proc.pid, proc.start))
        scheduled_path = Path('/run/systemd/shutdown/scheduled')
        scheduled = 'PRESENT' if os.path.lexists(scheduled_path) else None
        m.require(read_bounded('/proc/sys/kernel/random/boot_id', 128).decode().strip() == boot,
                  'idle-boot-drift')
        self.boundary()
        return x.IdleBoundary(boot, time.time_ns(), tuple(apt), jobs, tuple(queue),
                              tuple(shutdown), scheduled, tuple(updates))

    def supervisor(self, seconds):
        self.boundary()
        m.require(type(seconds) is int and (seconds in (90, 900) or
                  (seconds == x.REHEARSAL_SECONDS and x.deadline_limit(self.manifest) == x.REHEARSAL_DEADLINE)),
                  'supervisor-duration')
        pid = os.getppid()
        root = Path('/proc') / str(pid)
        before = read_bounded(root/'stat', 65536).rsplit(b')', 1)[1].split()[19]
        argv = tuple(v.decode() for v in read_bounded(root/'cmdline', 65536).split(b'\0') if v)
        m.require(argv[:5] == ('/usr/bin/timeout', '--signal=TERM', '--kill-after=5s',
                              str(seconds)+'s', 'python3') and argv[5:7] in (('-B', '-'), ('-B', '-c')),
                  'outer-supervisor-required')
        m.require(root.stat().st_uid == 0 and os.readlink(root/'exe') == '/usr/bin/timeout',
                  'supervisor-identity')
        with open(root/'exe', 'rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        m.require(digest == self.manifest['binaries']['/usr/bin/timeout']['sha256']
                  and os.getppid() == pid
                  and before == read_bounded(root/'stat', 65536).rsplit(b')', 1)[1].split()[19],
                  'supervisor-drift')
        self.boundary()
        return True

    def quiet_processes(self, processes, states, pins):
        """Quiet-window observation only; NOT a postcommit restore classifier."""
        return self.actors(processes,states,pins,admitted=())

    def actors(self, processes, states, pins, *, admitted=()):
        """Check every actor; admitted identities must come from Classifier.

        This low-level observation is not self-authenticating authorization.
        The composition supplies only freshly source-attributed activities.
        """
        self.boundary()
        m.require(type(pins) is h.HostPins
                  and x.p.same(pins.units, self.manifest['host_unit_pins'])
                  and x.p.same(pins.sources, self.manifest['host_source_pins'])
                  and type(processes) is tuple and len(processes) <= 8192
                  and type(states) is dict and set(states) == set(h.HOST_UNITS+h.HOST_JOBS),
                  'actor-input-scope')
        m.require(type(admitted) is tuple and all(type(proc) is h.Process and proc in processes
                  for proc in admitted) and len({proc.pid for proc in admitted}) == len(admitted),
                  'actor-admission-shape')
        helper_pid = self.manifest['shutdown_helper']['identity']['pid']
        listener = [proc for proc in processes if proc.pid == helper_pid]
        m.require(len(listener) == 1, 'actor-listener-missing')
        self.helper(listener[0])
        cron_pid = states['cron.service'].get('MainPID')
        application_scripts = ('/opt/clicaepede/kan133/backup.py',
            'restore-recover.py',
            '/opt/clicaepede/kan133/monitor.py', '/opt/clicaepede/kan133/retention.py',
            '/opt/clicaepede/kan135/scheduler.py')
        for proc in processes:
            m.require(type(proc) is h.Process, 'actor-process-type')
            text = (' '.join(proc.argv) + ' ' + proc.exe).lower()
            m.require(proc in admitted or not any(path in text for path in application_scripts),
                      'actor-unclassified-application-writer')
            m.require(not ('prune' in text and any(token in text for token in ('docker', 'containerd'))),
                      'actor-queued-prune')
            if proc.pid != helper_pid:
                m.require(proc in admitted or not any(token in text for token in ('/apt-get', '/apt ', '/dpkg',
                          'apt.systemd.daily', 'unattended-upgrade')), 'actor-updater-active')
            if '/cron.service' in proc.cgroup:
                m.require(str(proc.pid) == cron_pid and Path(proc.exe).name == 'cron',
                          'actor-admitted-cron-job')
            command = Path(proc.argv[0]).name if proc.argv else ''
            if command in ('docker', 'docker-compose', 'ctr', 'nerdctl', 'crontab') and proc not in admitted:
                # Only a subprocess of this exact supervised observer is allowed.
                pid, start, visited = proc.pid, proc.start, set()
                while pid != os.getpid():
                    m.require(pid > 1 and pid not in visited and len(visited) < 64,
                              'actor-foreign-client')
                    visited.add(pid)
                    raw = read_bounded(Path('/proc')/str(pid)/'stat', 65536)
                    fields = raw.rsplit(b')', 1)[1].split()
                    if pid == proc.pid:
                        m.require(fields[19].decode() == start, 'actor-client-reused')
                    pid = int(fields[1])
        self.boundary()
        return True
