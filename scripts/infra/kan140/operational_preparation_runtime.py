"""Linux bindings for scheduler preparation, never migration authorization.

Only the private preparation journal is written under backup.lock. Timer stops
and job drainage belong to the controller and run outside that lock. Existing
application work is attributed here without fabricating a completion proof.
"""
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import stat
import threading

import maintenance_fence as m
import maintenance_store as store
import maintenance_timers as timers
import operational_exclusion as x
import operational_host as h
import operational_preparation as prep


class PreparationFiles(store.Files):
    def _path(self, path):
        m.require(path == str(prep.JOURNAL), 'preparation-journal-path')
        return PurePosixPath(path)

    @contextmanager
    def _parent(self, path):
        with super()._parent(path) as fd:
            import os
            m.require(stat.S_IMODE(os.fstat(fd).st_mode) == 0o700,
                      'preparation-private-parent')
            yield fd

    def _metadata(self, info, path):
        m.require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                  and info.st_nlink == 1 and 0 < info.st_size <= m.LIMIT
                  and stat.S_IMODE(info.st_mode) == 0o600, 'preparation-private-journal')

    def write(self, path, expected, data):
        # This second private journal is always 0600, unlike public guard files.
        self._expected(expected, missing=True)
        store._json(data)
        import os
        import secrets
        target = self._path(path)
        with self._parent(target) as parent:
            m.require(self._read_at(parent, target) == expected, 'store-cas-conflict')
            name = '.kan162-preparation-' + secrets.token_hex(16) + '.tmp'
            self._gate()
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
            owned = True
            try:
                try:
                    self._gate()
                    os.fchown(fd, 0, 0)
                    os.fchmod(fd, 0o600)
                    offset = 0
                    while offset < len(data):
                        self._gate()
                        count = os.write(fd, data[offset:])
                        m.require(count > 0, 'store-short-write')
                        offset += count
                    os.fsync(fd)
                    store._birth(fd)
                finally:
                    os.close(fd)
                self._gate()
                m.require(self._read_at(parent, target) == expected, 'store-cas-conflict')
                self._gate()
                if expected is None:
                    os.link(name, target.name, src_dir_fd=parent,
                            dst_dir_fd=parent, follow_symlinks=False)
                else:
                    os.replace(name, target.name, src_dir_fd=parent, dst_dir_fd=parent)
                    owned = False
            finally:
                if owned:
                    os.unlink(name, dir_fd=parent)
                os.fsync(parent)


class RootJournal:
    def __init__(self, runtime, original):
        self.runtime, self.original = runtime, original
        self._writing, self._current_gate = False, None

    def _read_gate(self):
        return self.runtime.env.boundary()

    def _write_gate(self):
        m.require(self.runtime.env.lock.held() is True, 'preparation-journal-lock')
        m.require(self._current_gate is not None, 'preparation-journal-cas-unbound')
        return self._current_gate()

    def read(self):
        return PreparationFiles(self._read_gate).read(str(prep.JOURNAL))

    def write(self, expected, raw):
        env = self.runtime.env
        lock = env.lock
        m.require(not self._writing, 'preparation-journal-reentrant')
        m.require(lock.held() is False, 'preparation-journal-outside-entry')
        self._writing = True
        try:
            self.runtime.eligibility(self.original())
            with lock.acquire(timeout=1):
                self.runtime.eligibility(self.original())
                owner, pins, digest = env.scope.owner, env.scope.pins, m.sha(m.encode(env.manifest))
                thread, epoch, clock = threading.current_thread(), lock.acquisition_id, env.clock
                target = str(prep.JOURNAL)
                end = min(env.end, clock()+5)
                active = True

                def gate():
                    # Authority is local to this one fixed-path CAS, not a lease
                    # for stopping timers, claiming exclusion or data cutover.
                    m.require(active and self._writing and self._current_gate is gate
                              and self.runtime.env is env and env.lock is lock
                              and threading.current_thread() is thread and env.clock is clock
                              and env.scope.owner == owner and env.scope.pins == pins
                              and m.sha(m.encode(env.manifest)) == digest
                              and str(prep.JOURNAL) == target and lock.acquisition_id == epoch
                              and clock() < end, 'preparation-journal-cas-authority')
                    m.require(lock.held() is True and env.boundary() is True,
                              'preparation-journal-lock')
                    m.require(clock() < end, 'preparation-journal-cas-expired')
                    return True

                self._current_gate = gate
                try:
                    files = PreparationFiles(gate)
                    files.write(target, expected, raw)
                    gate()
                    actual = files.read(target)
                    gate()
                    m.require(type(actual) is m.Entry and actual.data == raw
                              and (expected is None or actual.revision != expected.revision),
                              'preparation-journal-write-unconfirmed')
                    return actual
                finally:
                    active = False
                    self._current_gate = None
        finally:
            self._writing = False


class Runtime:
    def __init__(self, env):
        self.env = env
        self.manifest, self.pins = env.manifest, env.scope.pins
        self.source, self.directories, self.binary = (
            env.readers.source, env.readers.directory, env.readers.binary)
        self.production = timers.ProductionRead(timers.FixedSystemctlRunner(), self.source)
        self.host_before = tuple((unit, *env.scheduling.check.original[unit]) for unit in h.HOST_UNITS)
        self.boot_id = self.manifest['shutdown_helper']['identity']['boot_id']

    def capture(self):
        return self.production.capture()

    def strict_read(self):
        return self.production.read()

    def host_capture(self):
        observed = self.env.scheduling.inventory()
        m.require(observed['units'] == self.env.scope.host_pins.units
                  and observed['sources'] == self.env.scope.host_pins.sources,
                  'preparation-host-pins')
        current = tuple((unit, observed['states'][unit]['ActiveState'],
                         observed['states'][unit]['SubState']) for unit in h.HOST_UNITS)
        m.require(current == self.host_before, 'preparation-host-original-drift')
        return current

    def eligibility(self, original):
        env = self.env
        env.boundary()
        for path in (m.GUARD, m.JOURNAL, h.EVO_GUARD, h.HOST_JOURNAL, h.RELEASE_JOURNAL,
                     env.runtime.ROOT/'managed', env.runtime.ROOT/'ownership.json',
                     env.runtime.ROOT/'lifecycle.json'):
            import os
            m.require(not os.path.lexists(path), 'preparation-other-transaction')
        x.Exclusion._sources(self)
        env.static_panel()
        current = self.capture()
        m.require(tuple((s.name, s.pin) for s in current.states) == self.pins.timer_sha256
                  and current.whatsapp_timer_off is True and current.worker_off is True,
                  'preparation-current-pins')
        if original is None:
            allowed = tuple(s.name for s in current.states if s.active)
        else:
            m.require(type(original) is tuple and len(original) == len(m.TIMERS)
                      and all(type(s) is prep.OriginalTimer and type(s.active) is bool
                              and (s.name, s.pin) == pin
                              for s, pin in zip(original, self.pins.timer_sha256)),
                      'preparation-original-pins')
            m.require(all(before.active or not after.active for before, after in zip(original, current.states)),
                      'preparation-original-inactive-reactivated')
            allowed = tuple(s.name for s in original if s.active)
        host = env.scheduling.inventory()
        m.require(host['units'] == env.scope.host_pins.units
                  and host['sources'] == env.scope.host_pins.sources,
                  'preparation-host-pins')
        rows = host['states']
        m.require(tuple((unit, rows[unit]['ActiveState'], rows[unit]['SubState'])
                        for unit in h.HOST_UNITS) == self.host_before,
                  'preparation-host-original-drift')
        for unit in h.HOST_JOBS:
            row = rows[unit]
            m.require(row['Job'] in ('', '0') and row['NeedDaemonReload'] == 'no',
                      'preparation-os-job')
            if unit != 'unattended-upgrades.service':
                m.require((row['ActiveState'], row['SubState']) == ('inactive', 'dead')
                          and row['Result'] == 'success' and row['ExecMainStatus'] == '0',
                          'preparation-os-writer')
        frame = env.readers.idle()
        m.require(frame.boot_id == self.boot_id and frame.queued_shutdown == ()
                  and frame.scheduled_shutdown is None and frame.unclassified_updates == ()
                  and all(pids == () for _, pids in frame.apt_locks),
                  'preparation-os-boundary')
        activities = env.scheduling.classifier.process_contract_preparation(
            host['processes'], rows, env.scope.host_pins, allowed, frame)
        busy = {unit for unit, _ in activities.unit_pairs}
        m.require(all(state.idle or state.name[:-6]+'.service' in busy for state in current.states),
                  'preparation-unattributed-work')
        jobs = dict(frame.unit_jobs)
        m.require(tuple(jobs) == tuple(self.manifest['idle_boundary']['job_units'])
                  and len(jobs) == len(frame.unit_jobs)
                  and all(job in ('', '0') or unit in busy for unit, job in frame.unit_jobs)
                  and set(frame.systemd_jobs) == {(job, unit) for unit, job in frame.unit_jobs
                                                if job not in ('', '0')},
                  'preparation-unattributed-queue')
        env.boundary()
        return True
