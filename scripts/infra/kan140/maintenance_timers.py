"""Fail-closed TimerControl; dependency-only, no CLI or automatic reconciliation.

Production wiring: ProductionRead(FixedSystemctlRunner(), trusted_file_reader),
then SystemdTimers(reader, runner, approved_pins, external_exclusive). Pins are
the six (name, SHA256) pairs approved OUTSIDE this transaction, never TOFU. The
digest schema below covers timer/service fragments, ordered drop-ins, enabled
states, both static configs and the WhatsApp units. Executables, credentials,
other mutators and durable retry queues belong to the external writer contract.

trusted_file_reader(path, limit) must independently authenticate root-owned,
regular, single-link files AND every parent without following symlinks, read at
most limit bytes atomically, and return TrustedFile. It must be bounded and
fresh, not a cache. This module deliberately does not pretend a Path.read_bytes
is that reader. Only /etc/systemd/system/<fixed-unit> and <=8 per-unit .d/*.conf
drop-ins are supported; vendor units, aliases and escaped paths block.

external_exclusive() must return EXACT True freshly, continuously excluding
unit/config writers, manual/queued work and timer dispatch through release.
Holding backup.lock alone is insufficient, especially for Persistent timers.
No service is drained: all must already be inactive/dead and successful. A
pending job, failed unit or ambiguous command outcome permanently poisons this
instance. No retry, rollback, enable, daemon-reload or service mutation exists.

Bounds: 14 show calls/read, each <=5s and 16KiB combined output; <=128 trusted
file reads of <=64KiB/read (callbacks must enforce their own time bounds).
One mutation <=5s, followed by another complete read. Killing a timed-out
client allows <=1s extra for reaping; it cannot cancel a daemon-side job.
Calls are sequential;
the caller must serialize this instance. systemd daemon and dependencies are
trusted; observations are not atomic CAS without the continuous external fence.
"""

from dataclasses import dataclass, replace
import json
import os
import re
import selectors
import subprocess
import time

from maintenance_fence import (TIMERS, Rejected, TimerSnapshot, TimerState,
                               encode, hex_pin, require, sha)


ALLOWED_TIMERS = ('kan133-backup.timer', 'kan133-monitor.timer',
                  'kan133-recover.timer', 'kan133-retention.timer',
                  'kan135-monitor.timer', 'kan135-retry.timer')
WHATSAPP = 'kan135-whatsapp.timer'
PAIRS = tuple((t, t[:-6] + '.service') for t in ALLOWED_TIMERS + (WHATSAPP,))
UNITS = tuple(u for pair in PAIRS for u in pair)
CONFIGS = ('/etc/clicaepede/kan133/config.json',
           '/etc/clicaepede/kan135/config.json')
PROPERTIES = ('Id', 'Names', 'LoadState', 'ActiveState', 'SubState',
              'UnitFileState', 'FragmentPath', 'DropInPaths', 'Triggers',
              'Job', 'NeedDaemonReload', 'Result', 'ExecMainStatus')
MAX_OUTPUT = 16384
MAX_FILE = 65536
TIMEOUT = 5


class FixedSystemctlRunner:
    """Linux-only bounded pipe transport; arguments cannot carry arbitrary verbs."""

    def stop_group(self, units):
        require(type(units) is tuple and 0 < len(units) <= len(ALLOWED_TIMERS)
                and all(type(u) is str for u in units)
                and units == tuple(u for u in ALLOWED_TIMERS if u in units),
                'systemctl-stop-group-denied')
        return self._invoke('stop', units)

    def __call__(self, action, unit):
        require(type(unit) is str and type(action) is str and
                ((action == 'show' and unit in UNITS) or
                 (action in ('stop', 'start') and unit in ALLOWED_TIMERS)),
                'systemctl-command-denied')
        return self._invoke(action, (unit,))

    def _invoke(self, action, units):
        argv = ['/usr/bin/systemctl', '--system', '--no-pager', '--no-ask-password',
                action]
        if action == 'show':
            argv.append('--property=' + ','.join(PROPERTIES))
        argv.extend(units)
        process = None
        try:
            process = subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, shell=False, cwd='/', close_fds=True,
                env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C',
                     'SYSTEMD_PAGER': 'cat', 'SYSTEMD_COLORS': '0'})
            deadline = time.monotonic() + TIMEOUT
            output = bytearray()
            total = 0
            with selectors.DefaultSelector() as selector:
                for stream in (process.stdout, process.stderr):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    require(remaining > 0, 'systemctl-timeout')
                    for key, _ in selector.select(remaining):
                        chunk = os.read(key.fileobj.fileno(), 4096)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        total += len(chunk)
                        require(total <= MAX_OUTPUT, 'systemctl-output-limit')
                        if key.fileobj is process.stdout:
                            output.extend(chunk)
                remaining = deadline - time.monotonic()
                require(remaining > 0, 'systemctl-timeout')
                require(process.wait(timeout=remaining) == 0, 'systemctl-failed')
            return bytes(output)
        except Exception:
            raise Rejected('systemctl-unknown-outcome') from None
        finally:
            if process is not None:
                try:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=1)
                except Exception:
                    raise Rejected('systemctl-cleanup-unknown-outcome') from None
                finally:
                    process.stdout.close()
                    process.stderr.close()


@dataclass(frozen=True)
class TrustedFile:
    data: bytes
    uid: int = 0
    gid: int = 0
    mode: int = 0o644


def _properties(raw, unit, capture=False):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_OUTPUT, 'show-size')
    try:
        lines = raw.decode('ascii').splitlines()
    except UnicodeError:
        raise Rejected('show-encoding') from None
    result = {}
    for line in lines:
        key, sep, value = line.partition('=')
        require(sep == '=' and key in PROPERTIES and key not in result,
                'show-shape')
        result[key] = value
    # Service-only properties may be omitted by systemd on timers.
    required = set(PROPERTIES) - ({'Result', 'ExecMainStatus'} if unit.endswith('.timer') else set())
    require(required <= result.keys(), 'show-missing')
    require(result['Id'] == unit and result['Names'] == unit and
            result['LoadState'] == 'loaded' and
            result['NeedDaemonReload'] == 'no', 'unit-unsafe')
    require(result['Job'] in ('', '0') or
            (capture and re.fullmatch(r'[1-9][0-9]{0,19}', result['Job']) is not None),
            'unit-unsafe')
    require(result['UnitFileState'] in ('enabled', 'disabled', 'static'),
            'unit-enabled-state')
    active = result['ActiveState'], result['SubState']
    if unit.endswith('.timer'):
        require(active in (('active', 'waiting'), ('inactive', 'dead')) or
                (capture and active == ('active', 'running')),
                'timer-not-stable')
        require(result['Triggers'] == unit[:-6] + '.service', 'timer-trigger')
    else:
        busy = (('active', 'running'), ('active', 'exited'),
                ('activating', 'start'), ('activating', 'start-pre'),
                ('activating', 'start-post'), ('deactivating', 'stop'),
                ('deactivating', 'stop-post'))
        require((active == ('inactive', 'dead') or (capture and active in busy))
                and result['Result'] == 'success'
                and result['ExecMainStatus'] == '0' and result['Triggers'] == '',
                'service-not-idle')
    return result


class ProductionRead:
    """Authoritative systemctl show plus explicitly trusted bounded file reader."""
    PREPARATION_PROTOCOL = 2

    def __init__(self, inspect, trusted_file_reader):
        self.inspect = inspect
        self.trusted_file_reader = trusted_file_reader

    def _file(self, path, private=False):
        item = self.trusted_file_reader(path, MAX_FILE)
        require(type(item) is TrustedFile and type(item.data) is bytes
                and 0 < len(item.data) <= MAX_FILE
                and type(item.uid) is int and item.uid == 0
                and type(item.gid) is int and item.gid == 0
                and type(item.mode) is int
                and item.mode in ((0o600,) if private else (0o600, 0o644)), 'file-unsafe')
        return (path, sha(item.data), item.uid, item.gid, item.mode), item.data

    def read(self):
        return self._read(capture=False)

    def capture(self):
        """Observe real scheduling flags, allowing known busy/queued app work.

        This is NOT a quietness or writer authorization proof. WhatsApp remains
        strictly off/idle; callers must independently classify all observed work.
        """
        return self._read(capture=True)

    def _read(self, capture):
        units = {}
        for unit in UNITS:
            row = _properties(self.inspect('show', unit), unit,
                              capture=capture and unit not in PAIRS[-1])
            fragment = '/etc/systemd/system/' + unit
            require(row['FragmentPath'] == fragment, 'fragment-path')
            paths = row['DropInPaths'].split(' ') if row['DropInPaths'] else []
            require(len(paths) <= 8 and len(set(paths)) == len(paths)
                    and paths == sorted(paths), 'dropin-limit')
            pattern = re.escape(fragment + '.d/') + r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}\.conf'
            require(all(re.fullmatch(pattern, p) for p in paths), 'dropin-path')
            files = [self._file(p)[0] for p in [fragment] + paths]
            units[unit] = (row, (unit, row['UnitFileState'], files))
        configs = []
        config_data = None
        for path in CONFIGS:
            signature, data = self._file(path, private=True)
            configs.append(signature)
            if path == CONFIGS[1]:
                config_data = data
        try:
            def unique(pairs):
                obj = {}
                for key, value in pairs:
                    require(key not in obj, 'config-duplicate')
                    obj[key] = value
                return obj
            cfg = json.loads(config_data, object_pairs_hook=unique)
            require(type(cfg) is dict and cfg.get('whatsapp_enabled') is False,
                    'worker-not-off')
        except (ValueError, TypeError, RecursionError, UnicodeError):
            raise Rejected('config-invalid') from None
        require(units[WHATSAPP][0]['UnitFileState'] == 'disabled'
                and units[WHATSAPP][0]['ActiveState'] == 'inactive',
                'whatsapp-not-off')
        whatsapp = [units[u][1] for u in PAIRS[-1]]
        states = []
        for timer, service in PAIRS[:-1]:
            pin = sha(encode({'schema': 1, 'units': [units[timer][1], units[service][1]],
                              'configs': configs, 'whatsapp': whatsapp}))
            timer_row, service_row = units[timer][0], units[service][0]
            idle = (timer_row['Job'] in ('', '0')
                    and timer_row['SubState'] != 'running'
                    and service_row['Job'] in ('', '0')
                    and (service_row['ActiveState'], service_row['SubState'])
                    == ('inactive', 'dead'))
            states.append(TimerState(timer, pin,
                                     timer_row['ActiveState'] == 'active', idle))
        return TimerSnapshot(tuple(states), True, True)


class SystemdTimers:
    """Single transaction, externally pinned TimerControl implementation."""

    def __init__(self, reader, runner, approved_pins, external_exclusive):
        require(TIMERS == ALLOWED_TIMERS, 'timer-contract-drift')
        require(type(approved_pins) is tuple and len(approved_pins) == len(TIMERS)
                and all(type(p) is tuple and len(p) == 2 and p[0] == name
                        and hex_pin(p[1]) for name, p in zip(TIMERS, approved_pins)),
                'approved-pins-required')
        self.reader, self.runner = reader, runner
        self.pins, self.exclusive = approved_pins, external_exclusive
        self.original = self.current = None
        self.failed = False

    def _gate(self):
        require(self.exclusive() is True, 'continuous-external-exclusion-required')

    def _observe(self):
        self._gate()
        actual = self.reader.read()
        self._gate()
        require(type(actual) is TimerSnapshot and type(actual.states) is tuple
                and len(actual.states) == len(TIMERS)
                and actual.whatsapp_timer_off is True and actual.worker_off is True,
                'snapshot-invalid')
        for state, (name, pin) in zip(actual.states, self.pins):
            require(type(state) is TimerState and state.name == name
                    and state.pin == pin and type(state.active) is bool
                    and state.idle is True, 'timer-pin-or-state-drift')
        return actual

    def _attempt(self, operation):
        require(not self.failed, 'manual-reconcile-required')
        try:
            return operation()
        except Exception:
            self.failed = True
            raise Rejected('timer-adapter-failed-manual-reconcile') from None

    def snapshot(self):
        def operation():
            actual = self._observe()
            require(self.current is None or actual.states == self.current, 'state-drift')
            if self.original is None:
                self.original = self.current = actual.states
            return actual
        return self._attempt(operation)

    def verify(self, expected):
        def operation():
            require(self.current is not None and type(expected) is tuple
                    and expected == self.current
                    and all(type(s) is TimerState and type(s.active) is bool
                            and s.idle is True for s in expected), 'expected-state-invalid')
            actual = self._observe()
            require(actual.states == expected, 'state-drift')
            return actual
        return self._attempt(operation)

    def _change(self, expected, resume):
        def operation():
            require(type(expected) is TimerState and expected.name in ALLOWED_TIMERS
                    and type(expected.active) is bool and expected.idle is True
                    and self.current is not None, 'mutation-denied')
            index = ALLOWED_TIMERS.index(expected.name)
            require(expected == self.current[index], 'stale-state')
            if resume:
                require(self.original[index].active is True and expected.active is False,
                        'resume-denied')
            actual = self._observe()
            require(actual.states == self.current, 'state-drift')
            target = list(self.current)
            target[index] = replace(expected, active=resume)
            if resume or expected.active:
                self._gate()
                self.runner('start' if resume else 'stop', expected.name)
            actual = self._observe()
            require(actual.states == tuple(target), 'mutation-unconfirmed')
            self.current = actual.states
        return self._attempt(operation)

    def quiesce(self, expected):
        return self._change(expected, False)

    def resume(self, expected):
        return self._change(expected, True)
