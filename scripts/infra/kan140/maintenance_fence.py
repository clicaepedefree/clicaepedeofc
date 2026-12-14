"""Bounded, dependency-only KAN140 API maintenance transaction; no CLI or I/O.

API: Fence(store, timers, external, probe, pins, owner).arm(); verify() returns
a Verification; release(SuccessProof) requires separate external authorization.
arm_prepared(Prepared, validator) authenticates durable PREP and writes schema 2;
its legacy release is disabled. The caller uses the separate TwoPhaseRelease.
owner is a fresh, non-secret 32-hex nonce, never reused for another transaction.
Keep the caller's real backup.lock continuously held, including release.

Production adapters remain an operator/review prerequisite, NOT supplied here:
* Store read/write/delete use the fixed paths below, exact Entry CAS (including
  revision/metadata), no symlinks, root ownership, atomic writes and durable
  directory/file fsync BEFORE returning. Missing is None, never an unreadable
  file. Journal is private 0600; guard is 0644. Revisions prevent ABA. CAS
  rejection never mutates; any other exception may mean the mutation happened.
* External.check freshly verifies lock ownership and the pinned policy manifest
  and writer-scope contract on EVERY call, with continuous exclusion between
  calls. Manifest covers existing admin host/IP/alternate deny guards, actual
  http/https entrypoints, routing precedence (including redirects), no alternate
  public API bypass, and the loopback-only authorized PanelClient 127.0.0.1:3000.
  Scope covers panel/config/Docker writers and all non-timer mutators, including
  billing/retention/manual jobs and queued work. No-other-mutator is an explicit
  operator contract, not something a lock/file or this library can discover.
* Timers.snapshot/verify are authoritative, exhaustive for TIMERS, include unit/config
  pins and in-flight service idleness. quiesce/resume are exact-state CAS, never
  enable units or change their configuration; quiesce drains running work.
  verify(expected) returns fresh state, not an acknowledgement boolean. Keep
  resumed timers' jobs excluded until release finishes (e.g. their shared lock);
  if Persistent timers cannot safely resume under that contract, release blocks.
  WhatsApp timer AND worker must already be off and stay off. Never restore them.
* probe performs fresh external HTTP AND trusted-TLS HTTPS /api requests without
  following redirects/caches, with bounded timeouts and the challenge in a fresh
  request, attributing 418 to the exact owner header. A bare
  denial, file presence or typed object alone is NOT host evidence.
* authorize_release independently validates completion and operator permission;
  SuccessProof is a request, not self-authenticating authorization.

No expiry, retry, adoption or automatic rollback. Any interrupted intent requires
manual reconciliation; even a fresh Fence cannot replay it. Retain the journal
after release. Errors contain static codes only. verify is a bounded observation
under the external contract, NOT absolute exclusion of all mutators. Adversarial
root, compromised adapters/daemon and unenumerated writers are explicitly outside
the guarantee. If these contracts cannot be proved, do not arm in production.
"""

from dataclasses import dataclass, replace
import hashlib
import json
import re
import secrets
from typing import Protocol


GUARD = '/etc/easypanel/traefik/config/kan140-api-maintenance.yaml'
JOURNAL = '/etc/clicaepede/kan140/api-maintenance/transaction.json'
HOST = 'painel.clicaepede.com.br'
HEADER = 'X-KAN140-Maintenance-Owner'
PRIORITY = 1000000
TIMERS = ('kan133-backup.timer', 'kan133-monitor.timer', 'kan133-recover.timer',
          'kan133-retention.timer', 'kan135-monitor.timer', 'kan135-retry.timer')
LIMIT = 32768


class Rejected(RuntimeError):
    """No remote output or potentially sensitive adapter exception details."""


def require(condition, code):
    if not condition:
        raise Rejected(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=True, allow_nan=False).encode('ascii')


def hex_pin(value, size=64):
    return type(value) is str and re.fullmatch('[0-9a-f]{%d}' % size, value) is not None


@dataclass(frozen=True)
class Entry:
    data: bytes
    revision: str
    uid: int
    gid: int
    mode: int


@dataclass(frozen=True)
class Pins:
    lock_id: str
    policy_sha256: str
    writer_scope_sha256: str
    timer_sha256: tuple  # ((name, unit/config SHA256), ...) in TIMERS order


@dataclass(frozen=True)
class FenceEvidence:
    owner: str
    pins: Pins
    backup_lock_held: bool
    external_host_policies_verified: bool
    no_other_mutators: bool


@dataclass(frozen=True)
class TimerState:
    name: str
    pin: str
    active: bool
    idle: bool


@dataclass(frozen=True)
class TimerSnapshot:
    states: tuple
    whatsapp_timer_off: bool
    worker_off: bool


@dataclass(frozen=True)
class ProbeRequest:
    owner: str
    guard_sha256: str
    challenge: str
    host: str = HOST
    path: str = '/api'


@dataclass(frozen=True)
class Denial:
    entrypoint: str
    status: int
    owner_header: str
    redirected: bool


@dataclass(frozen=True)
class ProbeProof:
    request: ProbeRequest
    responses: tuple


@dataclass(frozen=True)
class Verification:
    owner: str
    guard_sha256: str
    journal_revision: str
    writer_scope_sha256: str


@dataclass(frozen=True)
class SuccessProof:
    verification: Verification
    completion_id: str  # non-secret reference to independently checked evidence


@dataclass(frozen=True)
class ReleaseAuthorization:
    proof: SuccessProof


class Store(Protocol):
    def read(self, path: str) -> Entry | None: ...
    def write(self, path: str, expected: Entry | None, data: bytes) -> None: ...
    def delete(self, path: str, expected: Entry) -> None: ...


class TimerControl(Protocol):
    def snapshot(self) -> TimerSnapshot: ...
    def quiesce(self, expected: TimerState) -> None: ...
    def verify(self, expected: tuple) -> TimerSnapshot: ...
    def resume(self, expected: TimerState) -> None: ...


class ExternalFence(Protocol):
    def check(self, owner: str, pins: Pins) -> FenceEvidence: ...
    def authorize_release(self, proof: SuccessProof) -> ReleaseAuthorization: ...


def guard_bytes(owner):
    """JSON is YAML; isolated DENY-ONLY config, never merges canonical routes."""
    require(hex_pin(owner, 32), 'invalid-owner')
    middleware = 'kan140-api-maintenance-owner'
    routers = {}
    for entry in ('http', 'https'):
        row = {'entryPoints': [entry], 'priority': PRIORITY,
               'rule': 'Host(`' + HOST + '`) && PathPrefix(`/api`)',
               'service': 'noop@internal', 'middlewares': [middleware]}
        if entry == 'https':
            row['tls'] = {}
        routers['kan140-api-maintenance-' + entry] = row
    return encode({'http': {'routers': routers, 'middlewares': {
        middleware: {'headers': {'customResponseHeaders': {HEADER: owner}}}}}})


class Fence:
    PREPARATION_PROTOCOL = 2
    def __init__(self, store: Store, timers: TimerControl, external: ExternalFence,
                 probe, pins: Pins, owner: str):
        require(type(pins) is Pins and type(pins.lock_id) is str
                and 0 < len(pins.lock_id) <= 128, 'invalid-pins')
        require(hex_pin(pins.policy_sha256) and hex_pin(pins.writer_scope_sha256),
                'invalid-pins')
        require(type(pins.timer_sha256) is tuple and len(pins.timer_sha256) == len(TIMERS)
                and all(type(p) is tuple and len(p) == 2 and p[0] == name
                        and hex_pin(p[1]) for name, p in zip(TIMERS, pins.timer_sha256)),
                'invalid-timer-pins')
        self.store, self.timers, self.external, self.probe = store, timers, external, probe
        self.pins, self.owner = pins, owner
        self.guard = guard_bytes(owner)
        self.failed = False
        self.preparation = self.preparation_validator = None
        self._preparation_reference = None
        self._prepared_attempted = False

    def _prepared_reference(self):
        # Lazy import: preparation itself depends on the fence's value types.
        import operational_preparation as preparation

        proof = self.preparation
        require(type(proof) is preparation.Prepared and callable(self.preparation_validator),
                'authenticated-preparation-required')
        require(proof.owner == self.owner and type(proof.pins) is Pins
                and proof.pins == self.pins, 'preparation-scope-mismatch')
        require(type(proof.boot_id) is str and 0 < len(proof.boot_id) <= 128
                and proof.boot_id.isascii() and not any(c.isspace() for c in proof.boot_id)
                and type(proof.journal_revision) is str
                and 0 < len(proof.journal_revision) <= 128
                and hex_pin(proof.journal_sha256), 'invalid-preparation-reference')
        require(type(proof.original) is tuple and len(proof.original) == len(TIMERS),
                'invalid-preparation-original')
        for state, (name, pin) in zip(proof.original, self.pins.timer_sha256):
            require(type(state) is preparation.OriginalTimer and state.name == name
                    and state.pin == pin and type(state.active) is bool,
                    'invalid-preparation-original')
        host_units = ('cron.service', 'apt-daily.timer', 'apt-daily-upgrade.timer')
        require(type(proof.host_original) is tuple and len(proof.host_original) == 3,
                'invalid-preparation-host-original')
        for row, unit in zip(proof.host_original, host_units):
            require(type(row) is tuple and len(row) == 3 and row[0] == unit
                    and all(type(v) is str for v in row)
                    and row[1:] in (('inactive', 'dead'),
                                   ('active', 'running' if unit == 'cron.service' else 'waiting')),
                    'invalid-preparation-host-original')
        reference = preparation.reference(proof)
        raw = encode(reference)
        require(self._preparation_reference is None or raw == self._preparation_reference,
                'preparation-reference-drift')
        authenticated = self._call(self.preparation_validator, proof)
        require(type(authenticated) is preparation.Prepared and authenticated == proof,
                'authenticated-preparation-required')
        return reference

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except Exception:
            self.failed = True
            raise Rejected('adapter-failed-manual-reconcile') from None

    def _gate(self):
        require(not self.failed, 'manual-reconcile-required')
        if self._prepared_attempted:
            self._prepared_reference()
        proof = self._call(self.external.check, self.owner, self.pins)
        require(type(proof) is FenceEvidence and type(proof.pins) is Pins
                and proof.owner == self.owner and proof.pins == self.pins
                and proof.backup_lock_held is True
                and proof.external_host_policies_verified is True
                and proof.no_other_mutators is True, 'external-fence-required')

    def _read(self, path):
        item = self._call(self.store.read, path)
        if item is not None:
            require(type(item) is Entry and type(item.data) is bytes
                    and 0 < len(item.data) <= LIMIT
                    and type(item.revision) is str and 0 < len(item.revision) <= 128
                    and type(item.uid) is int and item.uid == 0
                    and type(item.gid) is int and item.gid == 0
                    and type(item.mode) is int
                    and item.mode == (0o644 if path == GUARD else 0o600), 'unsafe-entry')
        return item

    def _timers(self, expected=None):
        result = (self._call(self.timers.snapshot) if expected is None else
                  self._call(self.timers.verify, expected))
        require(type(result) is TimerSnapshot and type(result.states) is tuple
                and len(result.states) == len(TIMERS)
                and result.whatsapp_timer_off is True and result.worker_off is True,
                'worker-must-already-be-off')
        for state, (name, pin) in zip(result.states, self.pins.timer_sha256):
            require(type(state) is TimerState and state.name == name and state.pin == pin
                    and type(state.active) is bool and type(state.idle) is bool,
                    'timer-pin-mismatch')
        require(expected is None or result.states == expected, 'timer-state-mismatch')
        return result.states

    def _record(self, stage, before, guard_entry=None):
        reference = self._prepared_reference() if self._prepared_attempted else None
        if self._prepared_attempted:
            require(before == tuple(TimerState(s.name, s.pin, s.active, True)
                                    for s in self.preparation.original),
                    'preparation-original-mismatch')
        record = {'schema': 2 if self._prepared_attempted else 1,
            'owner': self.owner, 'pins': {
            'lock_id': self.pins.lock_id, 'policy': self.pins.policy_sha256,
            'scope': self.pins.writer_scope_sha256, 'timers': self.pins.timer_sha256},
            'guard_sha256': sha(self.guard), 'guard_revision':
            guard_entry.revision if guard_entry else None,
            'before': [s.active for s in before], 'stage': stage}
        if self._prepared_attempted:
            record['preparation'] = reference
        return record

    def _write(self, path, expected, raw):
        self._gate()
        self._call(self.store.write, path, expected, raw)
        actual = self._read(path)
        require(actual is not None and actual.data == raw
                and (expected is None or actual.revision != expected.revision),
                'write-not-confirmed')
        return actual

    def _journal(self, previous, stage, before, guard_entry=None):
        return self._write(JOURNAL, previous,
                           encode(self._record(stage, before, guard_entry)))

    def _load(self):
        self._gate()
        journal, guard = self._read(JOURNAL), self._read(GUARD)
        require(journal is not None and guard is not None, 'transaction-missing')
        require(guard.data == self.guard, 'guard-drift-or-foreign')
        try:
            record = json.loads(journal.data)
            before = record['before']
            require(type(before) is list and len(before) == len(TIMERS)
                    and all(type(v) is bool for v in before), 'journal-shape')
            states = tuple(TimerState(name, pin, active, True)
                           for (name, pin), active in zip(self.pins.timer_sha256, before))
            require(journal.data == encode(self._record('armed', states, guard)),
                    'manual-reconcile-required')
        except (ValueError, KeyError, TypeError, RecursionError):
            raise Rejected('journal-invalid-manual-reconcile') from None
        return journal, guard, states

    def _observe(self, journal, guard, expected):
        self._gate()
        require(self._read(JOURNAL) == journal and self._read(GUARD) == guard,
                'resource-drift')
        self._timers(expected)
        request = ProbeRequest(self.owner, sha(self.guard), secrets.token_hex(16))
        proof = self._call(self.probe, request)
        require(type(proof) is ProbeProof and type(proof.request) is ProbeRequest
                and all(type(v) is str for v in (
                    proof.request.owner, proof.request.guard_sha256,
                    proof.request.challenge, proof.request.host, proof.request.path))
                and proof.request == request and type(proof.responses) is tuple
                and len(proof.responses) == 2, 'attributed-denial-required')
        for entry, result in zip(('http', 'https'), proof.responses):
            require(type(result) is Denial and type(result.entrypoint) is str
                    and result.entrypoint == entry and type(result.owner_header) is str
                    and type(result.status) is int and result.status == 418
                    and result.owner_header == self.owner and result.redirected is False,
                    'attributed-denial-required')
        self._gate()
        require(self._read(JOURNAL) == journal and self._read(GUARD) == guard,
                'resource-drift')
        self._timers(expected)

    def arm(self):
        """One attempt only; existing journal/guard (including ours) is rejected."""
        self._gate()
        require(self._read(JOURNAL) is None, 'existing-transaction')
        require(self._read(GUARD) is None, 'existing-guard')
        before = self._timers()
        journal = self._journal(None, 'guard-write-intent', before)
        guard = self._write(GUARD, None, self.guard)
        journal = self._journal(journal, 'guard-written', before, guard)
        # Prove loaded routing before stopping any schedulers.
        self._observe(journal, guard, before)
        expected = list(before)
        for i, state in enumerate(before):
            journal = self._journal(journal, 'quiesce-intent:' + state.name, before, guard)
            self._gate()
            require(self._read(JOURNAL) == journal and self._read(GUARD) == guard,
                    'pre-quiesce-drift')
            self._timers(tuple(expected))
            self._call(self.timers.quiesce, state)
            expected[i] = replace(state, active=False, idle=True)
            self._timers(tuple(expected))
            journal = self._journal(journal, 'quiesced:' + state.name, before, guard)
        self._observe(journal, guard, tuple(expected))
        self._journal(journal, 'armed', before, guard)
        return self.verify()

    def arm_prepared(self, proof, validator):
        """Authenticate durable PREP and current quiet state; never stop/rebase timers.

        validator(proof) must freshly authenticate the root-owned durable PREP,
        boot and all six currently inactive, idle timers, returning the same
        Prepared value, not a boolean. No retries or journal adoption.
        """
        require(not self.failed and not self._prepared_attempted,
                'manual-reconcile-required')
        self._prepared_attempted = True
        try:
            require(callable(validator), 'authenticated-preparation-required')
            self.preparation, self.preparation_validator = proof, validator
            self._preparation_reference = encode(self._prepared_reference())
            self._gate()
            require(self._read(JOURNAL) is None, 'existing-transaction')
            require(self._read(GUARD) is None, 'existing-guard')
            current = self._timers()
            require(all(s.active is False and s.idle is True for s in current),
                    'prepared-timers-must-be-quiet')
            # idle describes CURRENT proven quiet, not the historical capture.
            before = tuple(TimerState(s.name, s.pin, s.active, True)
                           for s in proof.original)
            journal = self._journal(None, 'guard-write-intent', before)
            guard = self._write(GUARD, None, self.guard)
            journal = self._journal(journal, 'guard-written', before, guard)
            self._observe(journal, guard, current)
            self._observe(journal, guard, current)
            self._journal(journal, 'armed', before, guard)
            return self.verify()
        except BaseException:
            self.failed = True
            raise

    def verify(self):
        """Fresh attributed observation; no mutation and no exclusion-by-file claim."""
        journal, guard, before = self._load()
        stopped = tuple(replace(s, active=False, idle=True) for s in before)
        self._observe(journal, guard, stopped)
        return Verification(self.owner, sha(self.guard), journal.revision,
                            self.pins.writer_scope_sha256)

    def release(self, success_proof):
        """No retries. Restore ONLY original active allowed timers, then CAS delete."""
        require(not self._prepared_attempted, 'prepared-two-phase-release-required')
        current = self.verify()
        require(type(success_proof) is SuccessProof
                and type(success_proof.verification) is Verification
                and success_proof.verification == current
                and type(success_proof.completion_id) is str
                and re.fullmatch('[A-Za-z0-9_-]{1,128}', success_proof.completion_id)
                is not None, 'success-proof-required')
        authorization = self._call(self.external.authorize_release, success_proof)
        require(type(authorization) is ReleaseAuthorization
                and type(authorization.proof) is SuccessProof
                and authorization.proof == success_proof, 'release-not-authorized')
        journal, guard, before = self._load()
        require(journal.revision == current.journal_revision, 'release-proof-stale')
        expected = [replace(s, active=False, idle=True) for s in before]
        for i, state in enumerate(before):
            if not state.active:
                continue
            journal = self._journal(journal, 'resume-intent:' + state.name, before, guard)
            self._observe(journal, guard, tuple(expected))
            self._call(self.timers.resume, expected[i])
            expected[i] = replace(state, idle=True)
            self._timers(tuple(expected))
            journal = self._journal(journal, 'resumed:' + state.name, before, guard)
        journal = self._journal(journal, 'guard-delete-intent', before, guard)
        self._observe(journal, guard, tuple(expected))
        self._gate()
        self._call(self.store.delete, GUARD, guard)
        require(self._read(GUARD) is None, 'delete-not-confirmed')
        self._journal(journal, 'released', before, guard)
