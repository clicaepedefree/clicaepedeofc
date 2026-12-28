"""Read-only attribution of jobs released by this maintenance transaction.

No queued/running work is authorized merely by its name or cgroup. The active
timer must occur in the same durable restore context. Unit/source pins and the
actual root process image/argv authenticate execution; descendants must form a
complete ancestry chain back to that root. Root/OS compromise is outside the
explicit operator contract. No service actions, imports with effects or retries.

Preparation drain attribution is separate from postcommit restoration. MAIN
authenticates original active timers from its owner's durable PREP or a real
capture before the initial effect, and validates all frame jobs/scopes and idle
conditions. DrainActivities is neither a commit proof nor permission to mutate.
"""
from dataclasses import dataclass
import errno
import json
import re
from pathlib import Path, PurePosixPath

import maintenance_fence as m
from maintenance_timers import TrustedFile
import operational_bootstrap as b
import operational_host as h
import operational_exclusion as x


@dataclass(frozen=True)
class ProcessImage:
    pid: int
    start: str
    ppid: int
    argv: tuple
    exe: str
    sha256: str
    uid: int
    cgroup: str


@dataclass(frozen=True)
class DrainActivities:
    processes: tuple
    unit_pairs: tuple


APP = '/opt/clicaepede/kan133/'
SCHEDULER = '/opt/clicaepede/kan135/scheduler.py'
APT = '/usr/lib/apt/apt.systemd.daily'
APT_HELPER = '/usr/lib/apt/apt-helper'
PROFILES = {
    'kan133-backup.service': ((('/usr/bin/python3', APP+'backup.py', 'backup'), '/usr/bin/python3', APP+'backup.py'),),
    'kan133-recover.service': ((('/usr/bin/python3', APP+'backup.py', 'recover'), '/usr/bin/python3', APP+'backup.py'),),
    'kan133-monitor.service': ((('/usr/bin/python3', APP+'monitor.py'), '/usr/bin/python3', APP+'monitor.py'),),
    'kan133-retention.service': ((('/usr/bin/python3', APP+'retention.py', '--apply'), '/usr/bin/python3', APP+'retention.py'),),
    'kan135-monitor.service': ((('/usr/bin/python3', '-B', SCHEDULER, 'monitor'), '/usr/bin/python3', SCHEDULER),),
    'kan135-retry.service': ((('/usr/bin/python3', '-B', SCHEDULER, 'retry'), '/usr/bin/python3', SCHEDULER),),
    'apt-daily.service': (((APT_HELPER, 'wait-online'), APT_HELPER, None),
                          (('/bin/sh', APT, 'update'), '/usr/bin/dash', APT)),
    'apt-daily-upgrade.service': (((APT_HELPER, 'wait-online'), APT_HELPER, None),
                                  (('/bin/sh', APT, 'install'), '/usr/bin/dash', APT)),
}
ALLOWED = tuple((unit, unit[:-8]+'.timer') for unit in PROFILES)
APP_ALLOWED = tuple(pair for pair in ALLOWED if pair[1] in m.TIMERS)
MONITORS = ('kan133-monitor.service', 'kan135-monitor.service')
BUSY = (('active','running'), ('activating','start'), ('activating','start-pre'),
        ('activating','start-post'), ('deactivating','stop'), ('deactivating','stop-post'))


def unit_member(proc, unit):
    for line in proc.cgroup.splitlines():
        cells = line.split(':', 2)
        m.require(len(cells) == 3, 'restore-cgroup-shape')
        path = cells[2]
        prefix = '/system.slice/'+unit
        if path == prefix or path.startswith(prefix+'/'):
            return True
    return False


class JobEntered(m.Rejected):
    """A torn APP observation. Only independently verified peers are attributed."""

    def __init__(self, admitted, pending, entered_only):
        super().__init__('restore-job-observation-drift')
        self.admitted = admitted
        self.pending = pending
        self.entered_only = entered_only


class Classifier:
    PREPARATION_PROTOCOL = 2
    def __init__(self, manifest, *, source_reader, state_reader, image_reader,
                 actor_contract, boundary, release_sample=lambda: None):
        m.require(type(manifest) is dict and all(callable(c) for c in
                  (source_reader,state_reader,image_reader,actor_contract,boundary)), 'restore-bindings')
        self.manifest = json.loads(m.encode(manifest))
        self.source, self.state, self.image = source_reader, state_reader, image_reader
        self.actors, self.boundary = actor_contract, boundary
        self.release_sample = release_sample

    def _file(self, path):
        pin = self.manifest['files'].get(path)
        m.require(type(pin) is dict and set(pin) == {'sha256','modes'}, 'restore-source-unapproved')
        item = self.source(path,65536)
        m.require(type(item) is TrustedFile and item.uid == item.gid == 0
                  and item.mode in pin['modes'] and type(item.data) is bytes
                  and 0 < len(item.data) <= 65536 and m.sha(item.data) == pin['sha256'],
                  'restore-source-drift')

    def _state(self, unit):
        row = self.state(unit)
        fragment = ('/etc/systemd/system/' if unit.startswith('kan') else '/usr/lib/systemd/system/')+unit
        m.require(type(row) is dict and row.get('Id') == unit and row.get('LoadState') == 'loaded'
                  and row.get('FragmentPath') == fragment and row.get('DropInPaths') == ''
                  and row.get('NeedDaemonReload') == 'no', 'restore-unit-source')
        self._file(fragment)
        for name in ('MainPID','ControlPID'):
            m.require(type(row.get(name)) is str and row[name].isascii() and row[name].isdigit(),
                      'restore-unit-pid')
        m.require(type(row.get('Job')) is str and (row['Job'] == '' or row['Job'].isascii()
                  and row['Job'].isdigit()), 'restore-unit-job')
        return row

    def _image(self, proc):
        value = self.image(proc)
        m.require(type(value) is ProcessImage and value.pid == proc.pid and value.start == proc.start
                  and value.argv == proc.argv and value.exe == proc.exe and value.cgroup == proc.cgroup
                  and type(value.ppid) is int and value.ppid > 0
                  and type(value.uid) is int and value.uid >= 0
                  and m.hex_pin(value.sha256), 'restore-process-image')
        return value

    def _monitor_members(self, members):
        children = tuple(p for p in members if p.monitor_child is not None)
        if not children:
            return members, ()
        roots = tuple(p for p in members if p.monitor_child is None)
        m.require(len(roots) == len(children) == 1, 'restore-monitor-family')
        child = children[0]
        parent, digest = child.monitor_child
        pin = self.manifest['binaries'].get('/usr/bin/docker')
        m.require(type(parent) is int and parent == roots[0].pid and type(pin) is dict
                  and pin['target'] == child.exe == '/usr/bin/docker' and m.hex_pin(digest)
                  and pin['sha256'] == digest and pin['uid'] == pin['gid'] == 0
                  and pin['mode'] in (0o700, 0o755)
                  and child.cgroup.splitlines() == ['0::/system.slice/kan133-monitor.service'],
                  'restore-monitor-child')
        argv = child.argv
        m.require(argv == ('docker', 'service', 'ls', '--format', '{{json .}}')
                  or len(argv) == 5 and argv[:2] == ('docker', 'ps') and argv[2] in ('-q', '-aq')
                  and argv[3] == '--filter' and re.fullmatch(
                      r'label=com\.docker\.swarm\.service\.name=(?:clica-evolution-qa_(?:postgres|redis|evolution)|easypanel(?:-traefik)?)', argv[4])
                  or len(argv) == 5 and argv[:4] == ('docker', 'inspect', '--format', '{{json .State}}')
                  and re.fullmatch('[0-9a-f]{12,64}', argv[4]), 'restore-monitor-child-command')
        return roots, children

    def _profile(self, unit, image):
        profiles = [profile for profile in PROFILES[unit] if image.argv == profile[0]]
        m.require(len(profiles) == 1, 'restore-root-command')
        _, binary, script = profiles[0]
        pin = self.manifest['binaries'].get(binary)
        m.require(type(pin) is dict and image.exe == pin.get('target')
                  and pin.get('uid') == pin.get('gid') == 0
                  and pin.get('mode') in (0o700,0o755), 'restore-root-binary')
        if script is not None:
            self._file(script)
        return pin

    def _root(self, unit, proc, image):
        m.require(image.uid == 0, 'restore-root-uid')
        m.require(image.sha256 == self._profile(unit, image).get('sha256'), 'restore-root-binary')

    def classify(self, context, processes, rows, frame):
        m.require(self.boundary() is True and type(context) is b.RestoreContext
                  and type(context.proof) is m.SuccessProof
                  and type(context.proof.verification) is m.Verification
                  and context.proof.verification.owner == self.manifest['owner']
                  and context.proof.verification.writer_scope_sha256 == self.manifest['writer_scope_sha256']
                  and type(context.allowed_pairs) is tuple
                  and len(set(context.allowed_pairs)) == len(context.allowed_pairs)
                  and all(pair in ALLOWED for pair in context.allowed_pairs)
                  and type(processes) is tuple and len(processes) <= 8192
                  and type(frame) is x.IdleBoundary, 'restore-context-required')
        admitted, pairs = self._classify(context.allowed_pairs, processes, frame)
        return b.PersistentActivities(context.proof, admitted, pairs)

    def classify_preparation(self, original_timer_names: tuple[str, ...], processes, rows, frame) -> DrainActivities:
        """Attribute only APP drain work; caller authenticates timer provenance.

        A queued unit with PID 0 admits a pinned unit pair, never a process.
        Current processes, including newly forked children, are authenticated
        afresh against the current service state and whole-frame job queue.
        Unselected/foreign work is never added to the returned activities.
        """
        m.require(self.boundary() is True and type(original_timer_names) is tuple
                  and all(type(name) is str and name in m.TIMERS for name in original_timer_names)
                  and len(set(original_timer_names)) == len(original_timer_names)
                  and type(processes) is tuple and len(processes) <= 8192
                  and type(frame) is x.IdleBoundary, 'restore-preparation-input')
        pairs = tuple(pair for pair in APP_ALLOWED if pair[1] in original_timer_names)
        admitted, pairs = self._classify(pairs, processes, frame, preparation=True)
        return DrainActivities(admitted, pairs)

    def _classify(self, allowed_pairs, processes, frame, *, preparation=False):
        m.require(all(type(proc) is h.Process for proc in processes), 'restore-process-snapshot')
        by_pid = {proc.pid:proc for proc in processes}
        m.require(len(by_pid) == len(processes) and all(type(proc) is h.Process for proc in processes),
                  'restore-process-snapshot')
        observed_jobs = dict(frame.unit_jobs)
        m.require(type(frame.unit_jobs) is tuple and len(observed_jobs) == len(frame.unit_jobs)
                  and type(frame.systemd_jobs) is tuple, 'restore-job-frame')
        admitted, pairs = [], []
        drift, entered_only, pending = False, True, []
        for unit, timer in allowed_pairs:
            m.require(unit in self.manifest['idle_boundary']['job_units'], 'restore-job-observation-scope')
            state = self._state(unit)
            sample = self.release_sample() if not preparation and (unit, timer) in APP_ALLOWED else None
            torn = sample is not None and unit in sample.torn
            if sample is not None:
                # A state-only queue entry with no PID was never a live root.
                # Preserve the host's original entry-only fresh-read path.
                if not (sample.host_phase and unit not in MONITORS
                        and observed_jobs.get(unit) in ('', '0') and unit not in sample.jobs
                        and state['MainPID'] == state['ControlPID'] == '0'
                        and (state['ActiveState'], state['SubState']) == ('inactive', 'dead')):
                    sample.observe(unit, state['Job'])
                if torn:
                    drift, entered_only = True, False
            members = tuple(proc for proc in processes if unit_member(proc,unit))
            active = state['ActiveState'],state['SubState']
            root_ids = {int(state[name]) for name in ('MainPID','ControlPID') if state[name] != '0'}
            queued = state['Job'] not in ('','0')
            observed = observed_jobs.get(unit)
            recovery = sample is not None and unit == 'kan133-recover.service'
            if (recovery and active == ('activating', 'start') and queued
                    and state['ControlPID'] == '0' and int(state['MainPID']) > 1):
                main = int(state['MainPID'])
                m.require(sample.seen.setdefault(unit, main) == main and unit not in sample.post_pids,
                          'restore-recovery-main-replaced')
            # ExecStartPost is a separate process, not a replacement MainPID.
            # Discard this frame; only the next idle frame plus terminal proof
            # of this exact control PID may confirm the timer.
            if recovery and active == ('activating', 'start-post'):
                control = int(state['ControlPID'])
                script = APP + 'restore-recover.py'
                m.require(queued and state['MainPID'] == '0' and control > 1
                          and unit not in sample.post_pids and len(members) <= 1
                          and (control not in by_pid or by_pid[control] in members),
                          'restore-recovery-post')
                self._file(script)
                main = sample.seen.get(unit)
                if members:
                    proc = members[0]
                    pin = self.manifest['binaries']['/usr/bin/python3']
                    if proc.pid != control:
                        # The inventory may still show the main process from
                        # before systemd launched the post action.
                        self._profile(unit, proc)
                        m.require(main in (None, proc.pid), 'restore-recovery-main-replaced')
                        main = proc.pid
                    else:
                        m.require(proc.argv == ('/usr/bin/python3', script), 'restore-recovery-post-command')
                    m.require(proc.exe == pin['target'] and pin['uid'] == pin['gid'] == 0
                              and pin['mode'] in (0o700, 0o755) and m.hex_pin(pin['sha256'])
                              and proc.cgroup.splitlines() == ['0::/system.slice/'+unit],
                              'restore-recovery-post-command')
                    if proc.recovery_sha256 is None:
                        image = self._image(proc)
                        m.require(image.ppid == 1 and image.uid == 0 and image.sha256 == pin['sha256'],
                                  'restore-recovery-image')
                    else:
                        m.require(proc.recovery_sha256 == pin['sha256'], 'restore-recovery-image')
                sample.post_pids[unit] = control
                pending.append((unit, main))
                admitted.extend(members)
                drift, entered_only = True, False
                continue
            # A released timer can dispatch during its own journal confirmation,
            # before host restoration. Both checkpoints require the same PID proof.
            monitor = sample is not None and unit in MONITORS
            if monitor and unit == 'kan133-monitor.service':
                members, children = self._monitor_members(members)
                # The remaining parent still needs normal root authentication
                # or independent terminal evidence before this frame can pass.
                admitted.extend(children)
            if monitor and root_ids:
                pid = int(state['MainPID'])
                m.require(unit not in sample.exited and state['ControlPID'] == '0' and pid > 1
                          and sample.seen.setdefault(unit, pid) == pid, 'restore-root-replaced')
            if (monitor and len(members) == 1 and active == ('inactive', 'dead')
                    and not queued and not root_ids and unit in sample.jobs):
                proc = members[0]
                m.require(proc.pid > 1 and sample.seen.setdefault(unit, proc.pid) == proc.pid,
                          'restore-root-replaced')
                self._profile(unit, proc)
                sample.exited.add(unit)
                pending.append((unit, proc.pid))
                admitted.append(proc)
                drift, entered_only = True, False
                continue
            if (sample is not None and members and active == ('inactive', 'dead')
                    and not queued and not root_ids and sample.verified.get(unit) == members):
                # The actor check repeats classification against the original
                # inventory. Only an already authenticated root may have exited.
                admitted.extend(members)
                drift, entered_only = True, False
                continue
            if not preparation and (unit, timer) in APP_ALLOWED and not members:
                entered = observed in ('', '0') and queued and int(state['Job']) > 0
                drained = observed not in (None, '', '0') and not queued
                if active == ('inactive', 'dead') and not root_ids and (entered or drained):
                    drift = True
                    entered_only &= entered
                    continue
                # A new root needs fresh attribution or exact exit proof.
                if (active in BUSY and (entered or observed == state['Job']
                                        or sample is not None and drained)
                        and state['ControlPID'] == '0' and root_ids and root_ids.isdisjoint(by_pid)):
                    pending.extend((unit, pid) for pid in root_ids)
                    drift, entered_only = True, False
                    continue
                if active in BUSY and entered and not root_ids:
                    drift, entered_only = True, False
                    continue
            m.require(torn or observed == state['Job'], 'restore-job-observation-drift')
            matching_queue = tuple(row for row in frame.systemd_jobs if row[1] == unit)
            m.require(torn or matching_queue == (((state['Job'],unit),) if queued else ()),
                      'restore-systemd-job-attribution')
            if active == ('inactive','dead') and not queued and not root_ids and not members:
                continue
            m.require(active in BUSY or active == ('inactive','dead') and queued,
                      'restore-job-state')
            m.require(all(pid in by_pid and by_pid[pid] in members for pid in root_ids),
                      'restore-job-root-missing')
            m.require(root_ids or queued and not members, 'restore-unattributed-members')
            try:
                images = {}
                for proc in members:
                    if (recovery and proc.recovery_sha256 is not None and proc.pid in root_ids
                            and proc.argv == PROFILES[unit][0][0]):
                        # The snapshot authenticated all UIDs and PPID while
                        # the executable was open. The process can exit here.
                        images[proc.pid] = ProcessImage(proc.pid, proc.start, 1, proc.argv,
                            proc.exe, proc.recovery_sha256, 0, proc.cgroup)
                    else:
                        images[proc.pid] = self._image(proc)
            except FileNotFoundError as exc:
                # Only a singleton systemd MainPID can be reconciled by the
                # exact oneshot completion. Never infer a child's identity.
                if not (monitor and len(members) == 1 and queued
                        and root_ids == {members[0].pid} and exc.errno == errno.ENOENT
                        and exc.filename in tuple(str(Path('/proc') / str(members[0].pid) / name)
                            for name in ('stat', 'status', 'cmdline', 'exe', 'cgroup'))):
                    raise
                self._profile(unit, members[0])
                sample.exited.add(unit)
                pending.append((unit, members[0].pid))
                admitted.extend(members)
                drift, entered_only = True, False
                continue
            for pid in root_ids:
                self._root(unit,by_pid[pid],images[pid])
            for proc in members:
                uid = images[proc.pid].uid
                m.require(uid == 0 or unit.startswith('apt-') and type(self.manifest.get('apt_sandbox_uid')) is int
                          and self.manifest['apt_sandbox_uid'] > 0 and uid == self.manifest['apt_sandbox_uid'],
                          'restore-descendant-uid')
                current, visited = proc.pid, set()
                while current not in root_ids:
                    m.require(current in images and current not in visited and len(visited) < 128,
                              'restore-descendant-not-attributed')
                    visited.add(current)
                    current = images[current].ppid
                text = (' '.join(proc.argv)+' '+proc.exe).lower()
                m.require(not ('prune' in text and any(token in text for token in ('docker','containerd'))),
                          'restore-prune-never-authorized')
                if preparation:
                    m.require(not any(token in text for token in ('/apt-get', '/apt ', '/dpkg',
                              'apt.systemd.daily', 'unattended-upgrade', APT_HELPER)),
                              'restore-preparation-os-writer')
            after = self._state(unit)
            if sample is not None:
                sample.observe(unit, after['Job'])
                if (recovery and active == ('activating', 'start') and queued
                        and (after['ActiveState'], after['SubState']) == ('activating', 'start-post')):
                    control = int(after['ControlPID'])
                    m.require(after['Job'] == state['Job'] and after['MainPID'] == '0'
                              and control > 1 and control not in by_pid and unit not in sample.post_pids
                              and len(members) == 1 and sample.seen.get(unit) == members[0].pid,
                              'restore-recovery-transition')
                    self._file(APP+'restore-recover.py')
                    sample.post_pids[unit] = control
                    pending.append((unit, members[0].pid))
                    admitted.extend(members)
                    drift, entered_only = True, False
                    continue
                if (not members and not root_ids and queued and after['Job'] in (state['Job'], '', '0')
                        and (after['ActiveState'], after['SubState']) in BUSY
                        and after['ControlPID'] == '0' and int(after['MainPID']) > 1
                        and int(after['MainPID']) not in by_pid):
                    pending.append((unit, int(after['MainPID'])))
                    drift, entered_only = True, False
                    continue
                if state['MainPID'] != '0' and state['ControlPID'] == '0':
                    pid = int(state['MainPID'])
                    m.require(sample.roots.setdefault(unit, by_pid[pid]) == by_pid[pid],
                              'restore-root-replaced')
                    sample.live[unit] = pid
                    if len(members) == 1:
                        sample.verified[unit] = members
                if (after != state and after['Job'] in ('', '0')
                        and (after['ActiveState'], after['SubState']) == ('inactive', 'dead')
                        and after['MainPID'] == after['ControlPID'] == '0'
                        and (not members or sample.verified.get(unit) == members)):
                    if monitor:
                        sample.exited.add(unit)
                    admitted.extend(members)
                    drift, entered_only = True, False
                    continue
            m.require(after == state, 'restore-unit-observation-changed')
            admitted.extend(members)
            pairs.append((unit,timer))
        m.require(self.boundary() is True, 'restore-boundary')
        if drift:
            raise JobEntered(tuple(admitted), tuple(pending), entered_only)
        return tuple(admitted), tuple(pairs)

    def process_contract_preparation(self, processes, rows, host_pins, allowed_timer_names, frame) -> DrainActivities:
        """Fresh all-actor check; no global precommit process-contract bypass."""
        result = self.classify_preparation(allowed_timer_names, processes, rows, frame)
        m.require(self.actors(processes,rows,host_pins,admitted=result.processes) is True,
                  'restore-actor-contract')
        return result

    def process_contract(self, processes, rows, pins, *, context=None, held=True, frame=None):
        admitted = ()
        if context is not None:
            m.require(frame is not None, 'restore-idle-frame-required')
            result = self.classify(context,processes,rows,frame)
            m.require(not held or all(unit.startswith('kan') for unit,_ in result.unit_pairs),
                      'restore-os-writer-under-lock')
            admitted = result.processes
        m.require(self.actors(processes,rows,pins,admitted=admitted) is True,
                  'restore-actor-contract')
        return True
