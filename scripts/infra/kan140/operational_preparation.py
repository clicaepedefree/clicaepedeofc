"""Dependency-only KAN162 PREP. No CLI, host I/O, adoption or mutation retry.

All callbacks are mandatory, fresh and externally bounded. journal_write performs
root CAS/file+directory fsync and returns the actual Entry; it may briefly acquire
backup.lock internally, but must release it before returning. No other callback
may leave that lock held. eligibility(original_or_None) authenticates scope,
boot, sources and known work, including foreign root jobs, on every run boundary.
host_capture returns the three HOST_UNITS (unit, ActiveState, SubState) rows.
strict_read is ProductionRead.read; capture_timer is ProductionRead.capture.
The caller serializes this instance and provides an outer callback time limit.
before_effect() durably/externally tracks the attempted maintenance before STOP.
An exception, including an interrupted durable intent, requires manual review.
"""

from dataclasses import asdict, dataclass
import json
import math

import maintenance_fence as m
import operational_host as h


JOURNAL = '/etc/clicaepede/kan140/scheduler-preparation.json'


@dataclass(frozen=True)
class OriginalTimer:
    name: str
    pin: str
    active: bool


@dataclass(frozen=True)
class Prepared:
    owner: str
    pins: m.Pins
    boot_id: str
    original: tuple[OriginalTimer, ...]
    host_original: tuple[tuple[str, str, str], ...]
    journal_revision: str
    journal_sha256: str


def reference(proof):
    """JSONable full proof, with tuple/list differences canonicalized."""
    m.require(type(proof) is Prepared, 'preparation-proof-required')
    return json.loads(m.encode(asdict(proof)))


class Preparation:
    def __init__(self, *, scope, pins, owner, boot_id, host_capture,
                 capture_timer, strict_read, journal_read, journal_write,
                 runner, eligibility, lock, before_effect, clock, sleep,
                 deadline, poll_seconds=0.1, group_stop=False):
        m.require(type(group_stop) is bool and (not group_stop or callable(
            getattr(runner, 'stop_group', None))), 'preparation-group-runner-required')
        self.group_stop = group_stop
        m.require(type(pins) is m.Pins and type(pins.lock_id) is str
                  and 0 < len(pins.lock_id) <= 128
                  and m.hex_pin(pins.policy_sha256)
                  and m.hex_pin(pins.writer_scope_sha256)
                  and type(pins.timer_sha256) is tuple
                  and len(pins.timer_sha256) == len(m.TIMERS)
                  and all(type(p) is tuple and len(p) == 2 and p[0] == n
                          and m.hex_pin(p[1]) for n, p in zip(m.TIMERS, pins.timer_sha256)),
                  'preparation-pins-required')
        m.require(m.hex_pin(owner, 32) and type(boot_id) is str
                  and 0 < len(boot_id) <= 128, 'preparation-identity-required')
        m.require(getattr(scope, 'owner', None) == owner
                  and getattr(scope, 'pins', None) == pins, 'preparation-scope-required')
        self.scope_reference = json.loads(m.encode(asdict(scope)))
        m.require(all(callable(f) for f in (host_capture, capture_timer, strict_read,
                  journal_read, journal_write, runner, eligibility, before_effect,
                  clock, sleep, getattr(lock, 'held', None))), 'preparation-adapters-required')
        m.require(type(deadline) in (int, float) and math.isfinite(deadline)
                  and type(poll_seconds) in (int, float)
                  and math.isfinite(poll_seconds) and 0 < poll_seconds <= 5,
                  'preparation-bounds-required')
        self.scope, self.pins, self.owner, self.boot_id = scope, pins, owner, boot_id
        self.host_capture, self.capture_timer, self.strict_read = host_capture, capture_timer, strict_read
        self.journal_read, self.journal_write = journal_read, journal_write
        self.runner, self.eligibility, self.lock = runner, eligibility, lock
        self.before_effect, self.clock, self.sleep = before_effect, clock, sleep
        self.deadline, self.poll_seconds = deadline, poll_seconds
        self.original = None
        self.host_original = None
        self.failed = self.started = self.attempted = False

    def _attempt(self, operation):
        m.require(not self.failed, 'preparation-manual-reconcile-required')
        try:
            return operation()
        except Exception as exc:
            self.failed = True
            if isinstance(exc, m.Rejected):
                raise
            raise m.Rejected('preparation-adapter-failed-manual-reconcile') from exc
        except BaseException:
            self.failed = True
            raise

    def _outside(self):
        m.require(self.lock.held() is False, 'preparation-backup-lock-held')

    def _time(self):
        now = self.clock()
        m.require(type(now) in (int, float) and math.isfinite(now)
                  and now < self.deadline, 'preparation-deadline')
        return now

    def _gate(self):
        self._outside()
        self._time()
        m.require(self.eligibility(self.original) is True, 'preparation-eligibility-required')
        self._outside()
        self._time()

    @staticmethod
    def _entry(item):
        m.require(type(item) is m.Entry and type(item.data) is bytes
                  and 0 < len(item.data) <= m.LIMIT
                  and type(item.revision) is str and 0 < len(item.revision) <= 128
                  and type(item.uid) is int and item.uid == 0
                  and type(item.gid) is int and item.gid == 0
                  and type(item.mode) is int and item.mode == 0o600,
                  'preparation-journal-unsafe')
        return item

    def _read(self):
        item = self.journal_read()
        return None if item is None else self._entry(item)

    def _original(self, original):
        m.require(type(original) is tuple and len(original) == len(m.TIMERS)
                  and all(type(s) is OriginalTimer and s.name == n and s.pin == pin
                          and type(s.active) is bool
                          for s, (n, pin) in zip(original, self.pins.timer_sha256)),
                  'preparation-original-invalid')

    @staticmethod
    def _host(rows):
        m.require(type(rows) is tuple and len(rows) == len(h.HOST_UNITS),
                  'preparation-host-invalid')
        for row, unit in zip(rows, h.HOST_UNITS):
            m.require(type(row) is tuple and len(row) == 3 and row[0] == unit
                      and all(type(v) is str for v in row)
                      and row[1:] in (('inactive', 'dead'),
                                     ('active', 'waiting' if unit.endswith('.timer') else 'running')),
                      'preparation-host-invalid')
        return rows

    def _snapshot(self, callback):
        result = callback()
        m.require(type(result) is m.TimerSnapshot and type(result.states) is tuple
                  and len(result.states) == len(m.TIMERS)
                  and result.whatsapp_timer_off is True and result.worker_off is True,
                  'preparation-worker-must-be-off')
        for s, (name, pin) in zip(result.states, self.pins.timer_sha256):
            m.require(type(s) is m.TimerState and s.name == name and s.pin == pin
                      and type(s.active) is bool and type(s.idle) is bool,
                      'preparation-timer-drift')
        return result

    def _record(self, original, host, progress, stage):
        return {'schema': 1, 'owner': self.owner, 'pins': asdict(self.pins),
                'boot_id': self.boot_id, 'scope': self.scope_reference,
                'original': [asdict(s) for s in original], 'host_original': host,
                'progress': progress, 'stage': stage}

    def _save(self, entry, progress, stage):
        self._gate()
        m.require(self._read() == entry, 'preparation-journal-drift')
        raw = m.encode(self._record(self.original, self.host_original, progress, stage))
        actual = self._entry(self.journal_write(entry, raw))
        self._outside()
        m.require(actual.data == raw and (entry is None or actual.revision != entry.revision)
                  and self._read() == actual, 'preparation-write-unconfirmed')
        self._gate()
        return actual

    def run(self):
        return self._attempt(self._run)

    def _run(self):
        m.require(not self.started, 'preparation-no-replay')
        self.started = True
        self._gate()
        m.require(self._read() is None, 'preparation-existing-journal')
        initial = self._snapshot(self.capture_timer)
        self.original = tuple(OriginalTimer(s.name, s.pin, s.active) for s in initial.states)
        self.host_original = self._host(self.host_capture())
        self._gate()
        progress = ['pending' if s.active else 'original-inactive' for s in self.original]
        entry = self._save(None, progress, 'captured')
        active = tuple(i for i, timer in enumerate(self.original) if timer.active)
        groups = (active,) if self.group_stop and active else tuple((i,) for i in active)
        for group in groups:
            self._gate()
            for i in group:
                progress[i] = 'stop-intent'
            entry = self._save(entry, progress, 'stopping')
            self._gate()
            m.require(self._read() == entry, 'preparation-journal-drift')
            # Never repeat an ambiguous STOP, even after a process interruption.
            if not self.attempted:
                self.attempted = True
                self.before_effect()
            self._gate()
            m.require(self._read() == entry, 'preparation-journal-drift')
            self._outside()
            if self.group_stop:
                self.runner.stop_group(tuple(self.original[i].name for i in group))
            else:
                self.runner('stop', self.original[group[0]].name)
            self._gate()
            current = self._snapshot(self.capture_timer)
            # A multi-unit command is not atomic. Never infer success from its exit code.
            m.require(all(not current.states[i].active for i in group), 'preparation-stop-unconfirmed')
            self._gate()
            for i in group:
                progress[i] = 'stop-confirmed'
            entry = self._save(entry, progress, 'stopping')
        # Only known, classified work may drain. No STOP or other mutation retries.
        while True:
            self._gate()
            m.require(self._read() == entry, 'preparation-journal-drift')
            current = self._snapshot(self.capture_timer)
            m.require(all(s.active is False for s in current.states),
                      'preparation-timer-reactivated')
            self._gate()
            if all(s.idle is True for s in current.states):
                break
            self.sleep(min(self.poll_seconds, self.deadline - self._time()))
        current = self._snapshot(self.strict_read)
        m.require(all(s.active is False and s.idle is True for s in current.states),
                  'preparation-not-quiet')
        self._gate()
        m.require(self._host(self.host_capture()) == self.host_original,
                  'preparation-host-drift')
        entry = self._save(entry, progress, 'prepared')
        proof = Prepared(self.owner, self.pins, self.boot_id, self.original,
                         self.host_original, entry.revision, m.sha(entry.data))
        return self.authenticate(proof)

    def _verify_reference(self, proof):
        m.require(type(proof) is Prepared and type(proof.pins) is m.Pins
                  and proof.owner == self.owner and proof.pins == self.pins
                  and proof.boot_id == self.boot_id, 'preparation-proof-identity')
        self._original(proof.original)
        self._host(proof.host_original)
        progress = ['stop-confirmed' if s.active else 'original-inactive' for s in proof.original]
        raw = m.encode(self._record(proof.original, proof.host_original, progress, 'prepared'))
        entry = self._read()
        m.require(entry is not None and entry.data == raw
                  and entry.revision == proof.journal_revision
                  and m.hex_pin(proof.journal_sha256)
                  and m.sha(entry.data) == proof.journal_sha256,
                  'preparation-reference-not-authenticated')
        return proof

    def verify_reference(self, proof):
        """Authenticate durable provenance only; restoration may already be active."""
        return self._attempt(lambda: self._verify_reference(proof))

    def authenticate(self, proof, require_paused=True):
        def operation():
            m.require(type(require_paused) is bool, 'preparation-paused-flag-invalid')
            self._verify_reference(proof)
            if require_paused:
                current = self._snapshot(self.strict_read)
                m.require(all(s.active is False and s.idle is True for s in current.states),
                          'preparation-not-quiet')
                self._verify_reference(proof)
            return proof
        return self._attempt(operation)
