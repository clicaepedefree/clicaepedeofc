"""Concrete root composition for the maintenance-only scheduling exercise.

Caller authenticates PanelClient and supplies an independently reviewed manifest,
fresh human exclusive window and OUTER GNU timeout 1800s. Construction only reads;
build() briefly locks and creates a private journal directory, never stops jobs.
run() is explicit and single-use. No migration/data/domain/WhatsApp-write path.
"""
import json
import os
from pathlib import Path
import stat
import time

import maintenance_fence as m
import maintenance_store
import maintenance_probe
import maintenance_timers as timers
from maintenance_unit_files import UnitFiles
import managed_cutover as managed
import operational_bootstrap as b
import operational_completion as completion
import operational_exclusion as x
import operational_exercise as e
import operational_host as h
import operational_proxy as proxy
from operational_readers import Readers
from operational_restore import BUSY, MONITORS, Classifier, JobEntered
import panel_client as panel
import panel_preparation as prep


# Admission only: do not shorten the shared deadline once a STOP is attempted.
PROTECTED_SECONDS = 900
RESTORE_RESERVE = 600


class FirstStop:
    """Recheck after the last journal/eligibility reads, at dispatch itself."""
    def __init__(self, runner, check):
        self.runner, self.check = runner, check
        self.pending = True

    def _admit(self):
        if self.pending:
            self.check()
            self.pending = False

    def stop_group(self, units):
        self._admit()
        return self.runner.stop_group(units)

    def __call__(self, verb, unit):
        if verb == 'stop':
            self._admit()
        return self.runner(verb, unit)


class Scheduling:
    """The same binding object owns pre-pause, commit and restoration checks."""
    def __init__(self, scope, manifest, approved_sha256, lock, readers, inventory,
                 *, clock=time.monotonic, deadline, supervision_check):
        self.scope,self.lock,self.readers,self.inventory = scope,lock,readers,inventory
        self.host,self.exercise = None,None
        self.classifier = Classifier(manifest,source_reader=readers.source,state_reader=readers.state,
            image_reader=readers.image,actor_contract=readers.actors,boundary=supervision_check,
            release_sample=lambda: self.check.sample)
        observed = inventory()
        m.require(observed['units'] == scope.host_pins.units and observed['sources'] == scope.host_pins.sources,
                  'schedule-original-pins')
        original = tuple((unit,observed['states'][unit]['ActiveState'],observed['states'][unit]['SubState'])
                         for unit in h.HOST_UNITS)
        bindings = b.ReadBindings(readers.source,readers.directory,readers.binary,readers.flock,
            self._inventory,self.actor_contract,readers.helper,readers.idle,lambda:self.host,
            self.release,self.classify,supervision_check)
        self.check = b.BootstrapReadCheck(scope,manifest,approved_sha256,lock=lock,bindings=bindings,
            original_states=original,boot_id=manifest['shutdown_helper']['identity']['boot_id'],
            deadline=deadline,clock=clock,read_seconds=20,
            completed_app=getattr(readers, 'completed_app', None))
        self.bootstrap = e.Bootstrap(scope,lock,self.check,supervision_check,deadline=deadline,clock=clock)

    def release(self):
        return None if self.exercise is None else self.exercise.release

    def _restore_observation(self, contract):
        m.require(contract == self.actor_contract and self.host.inventory == self.inventory
                  and self.lock.held() is False, 'schedule-restore-observation')
        return self.check(self.scope, 'host-policy', inventory=True)

    def _inventory(self):
        sample = self.check.sample
        if not sample or not sample.host_phase:
            return self.inventory()
        monitors = tuple(u for u in self.check.release_units if u in MONITORS)
        # One settling window for both oneshots, before sampling short-lived
        # docker descendants. Under backup.lock only capture identities.
        held = self.lock.held()
        if sample.settle_until is None:
            sample.settle_until = min(self.check.until, self.check.clock() + 4)
        until = sample.settle_until
        for attempt in range(41):
            busy = False
            for unit in monitors:
                row = self.check._read(self.classifier._state, unit)
                sample.observe(unit, row['Job'])
                state = row['ActiveState'], row['SubState']
                if state == ('inactive', 'dead') and row['Job'] in ('', '0'):
                    m.require(row['MainPID'] == row['ControlPID'] == '0', 'restore-monitor-idle')
                    if unit in sample.jobs:
                        sample.exited.add(unit)
                    continue
                m.require(state in BUSY + (('inactive', 'dead'),) and row['ControlPID'] == '0'
                          and row['Job'] not in ('', '0') and unit not in sample.exited,
                          'restore-monitor-state')
                pid = int(row['MainPID'])
                if pid:
                    m.require(pid > 1 and sample.seen.setdefault(unit, pid) == pid,
                              'restore-root-replaced')
                busy = True
            if not busy or held or self.check.clock() >= until or attempt == 40:
                break
            self.check._boundary(False)
            self.host.sleep(min(0.1, max(0, until - self.check.clock())))
            self.check._boundary(False)
        return self.inventory()

    def _job_entered(self, frame, processes, rows, drift):
        # Discard only an otherwise clean sample. A second observation must
        # never erase evidence of a foreign actor, lock, queue or update.
        if self.check.release_units:
            self.check.release_queue_changed(frame)
            admitted = drift.admitted
        else:
            m.require(drift.entered_only, 'restore-job-observation-drift')
            self.check._updates(frame, ())
            self.check._queues(frame, (), ())
            admitted = ()
        m.require(self.readers.actors(processes, rows, self.scope.host_pins, admitted=admitted) is True,
                  'restore-actor-contract')
        raise b.AppJobEntered('restore-job-observation-drift', pending=drift.pending) from None

    def classify(self, context, processes, rows, frame):
        try:
            return self.classifier.classify(context, processes, rows, frame)
        except JobEntered as drift:
            self._job_entered(frame, processes, rows, drift)

    def actor_contract(self, processes, rows, pins):
        m.require(pins == self.scope.host_pins, 'schedule-actor-pins')
        context = self.check._context(self.host,self.release()) if self.host is not None else None
        held = self.lock.held()
        resample = context is not None and self.check.running and (
            bool(self.check.release_units) or not held and self.host.restoring)
        frame = None
        if context is not None:
            frame = self.check._idle() if resample else self.readers.idle()
        # On the host path validate the actor queue after classification, as
        # _job_entered does on drift. No foreign queue can reach acceptance.
        host_frame = self.check.sample and self.check.sample.host_phase
        changed = self.check.release_units and not host_frame and self.check.release_queue_changed(frame)
        try:
            result = self.classifier.process_contract(processes,rows,pins,context=context,
                held=held,frame=frame)
        except JobEntered as drift:
            if not resample:
                raise
            self._job_entered(frame, processes, rows, drift)
        if host_frame:
            changed = self.check.release_queue_changed(frame)
        if changed and result is True:
            raise b.AppJobEntered('restore-job-observation-drift')
        return result

    def bind_host(self, host):
        m.require(self.host is None and type(host) is h.HostScheduling and host.lock is self.lock
                  and host.pins == self.scope.host_pins and host.check == self.bootstrap.host_policy,
                  'schedule-host-binding')
        self.host = host
        host.restore_observation = self._restore_observation

    def bind_exercise(self, exercise):
        m.require(self.exercise is None and type(exercise) is e.MaintenanceExercise
                  and exercise.host is self.host and exercise.bootstrap is self.bootstrap,
                  'schedule-exercise-binding')
        self.exercise = exercise


def reviewed_guard_pin(manifest, expected):
    files = manifest.get('files')
    row = files.get(proxy.CUSTOM.as_posix()) if type(files) is dict else None
    m.require(type(row) is dict and m.hex_pin(expected) and row.get('sha256') == expected,
              'environment-access-guard-pin')
    return row['sha256']


class Environment:
    @staticmethod
    def _runtime_protocol():
        # Reject old partial overlays before a PREP STOP or any native binding.
        # This is interface compatibility, never source approval or exclusion.
        m.require(all(getattr(kind, 'PREPARATION_PROTOCOL', None) == 2 for kind in
                  (m.Fence, timers.ProductionRead, h.SharedLock, b.BootstrapReadCheck,
                   x.Exclusion, e.MaintenanceExercise, e.TwoPhaseRelease, Readers, Classifier)),
                  'prepared-runtime-protocol-mismatch')

    def __init__(self, backup, runtime, api, manifest, approved_sha256, *, admin_address,
                 default_hostname, deadline, clock=time.monotonic, roundtrip_factory=None):
        self._runtime_protocol()
        mode = x.EXERCISE_SCOPE if roundtrip_factory is None else x.RETURN_SCOPE
        self.roundtrip_factory = roundtrip_factory
        m.require(type(manifest) is dict and m.sha(m.encode(manifest)) == approved_sha256
                  and x.reviewed_scope(manifest, mode)
                  and (mode == x.EXERCISE_SCOPE or (callable(roundtrip_factory)
                       and manifest['legacy_route_sha256'] == completion.LEGACY_SHA))
                  and str(runtime.ROOT) == '/etc/clicaepede/kan140', 'environment-reviewed-scope')
        self.backup,self.runtime,self.api,self.manifest = backup,runtime,api,manifest
        self.clock,self.end = clock,deadline
        self.readers = Readers(manifest,deadline=deadline,clock=clock)
        self.lock = h.SharedLock(backup,runtime,ownership_check=lambda:self.readers.flock().held)
        pins = m.Pins(manifest['lock_id'],approved_sha256,manifest['writer_scope_sha256'],
                      tuple(map(tuple,manifest['timer_pins'])))
        host_pins = h.HostPins(approved_sha256,tuple(map(tuple,manifest['host_unit_pins'])),
                              tuple(map(tuple,manifest['host_source_pins'])))
        self.scope = e.ExerciseScope(manifest['owner'],pins,host_pins,scope=mode)
        self.docker = managed.Docker(runtime.ROOT, seconds=deadline-clock())
        self.proxy_files = proxy.ProxyFiles(self.boundary)
        proxy_runtime = type('ReadOnlyProxyRuntime',(),{})()
        proxy_runtime.trusted_bytes = self.proxy_files.trusted_bytes
        self.proxy = proxy.ExternalCheck(self.docker,proxy_runtime,api,admin_address=admin_address,
            default_hostname=default_hostname,loaded_config=proxy.DockerLoadedConfig(self.docker))
        inventory = h.HostInventory(h.FixedHostRunner(),self.readers.source,
                                   tuple(path for path,_ in host_pins.sources))
        self.scheduling = Scheduling(self.scope,manifest,approved_sha256,self.lock,self.readers,inventory,
            clock=clock,deadline=deadline,supervision_check=self.boundary)
        # Supplement source/host checks with independently loaded access policies.
        self.host_check = self.scheduling.bootstrap.check
        self.scheduling.bootstrap.check = self.bootstrap_check
        guard_pin = reviewed_guard_pin(manifest, self.proxy.guard_sha256)
        self.complete = completion.Completion(self.docker,runtime,api,self.evidence_bytes,
            owner=self.scope.owner,source_sha256=manifest['panel_source_sha256'],deadline_check=self.boundary,
            guard_sha256=guard_pin)
        self.exclusion,self.exercise = None,None
        self.require_preparation = True
        self.prepared = self.preparation = self.preparation_runtime = None
        self.maintenance_attempted = False
        self.phase = 'new'

    def prepare(self):
        self._runtime_protocol()
        from operational_preparation import Preparation
        from operational_preparation_runtime import Runtime, RootJournal
        m.require(self.preparation is None and self.exercise is None,
                  'environment-preparation-single-use')
        self.static_panel()
        self.complete._observe()
        bindings = self.preparation_runtime = Runtime(self)
        journal = RootJournal(bindings, lambda:getattr(self.preparation, 'original', None))
        self.preparation = Preparation(
            scope=self.scope, owner=self.scope.owner, pins=self.scope.pins, boot_id=bindings.boot_id,
            host_capture=bindings.host_capture, capture_timer=bindings.capture,
            strict_read=bindings.strict_read, journal_read=journal.read, journal_write=journal.write,
            runner=FirstStop(timers.FixedSystemctlRunner(), self._require_start_budget),
            eligibility=bindings.eligibility, group_stop=True,
            lock=self.lock, before_effect=self._preparation_effect,
            deadline=self.end, clock=self.clock, sleep=time.sleep)
        self.prepared = self.preparation.run()
        self.scheduling.check.preparation_check = self.preparation_boundary
        return self.prepared

    def _require_start_budget(self):
        m.require(self.end - self.clock() >= PROTECTED_SECONDS + RESTORE_RESERVE,
                  'insufficient-rehearsal-budget')

    def _preparation_effect(self):
        self._require_start_budget()
        self.maintenance_attempted = True

    def preparation_boundary(self, scope, host, release):
        m.require(scope == self.scope and self.prepared is not None
                  and self.preparation.verify_reference(self.prepared) == self.prepared,
                  'environment-preparation-reference')
        expected_host = tuple((unit, *self.scheduling.check.original[unit]) for unit in h.HOST_UNITS)
        m.require(self.prepared.host_original == expected_host, 'environment-preparation-host-original')
        snap = self.preparation_runtime.capture()
        m.require(type(snap) is m.TimerSnapshot and len(snap.states) == len(m.TIMERS),
                  'environment-preparation-snapshot')
        if release is not None and release.value is not None:
            from operational_preparation import reference
            m.require(release.value.get('schema') == 2
                      and proxy.same(release.value.get('preparation'), reference(self.prepared))
                      and proxy.same(release.value.get('original'),
                          [dict(name=s.name, pin=s.pin, active=s.active, idle=True)
                           for s in self.prepared.original]),
                      'environment-preparation-release-original')
        context = self.scheduling.check._context(host, release)
        started = () if context is None else tuple(release.value['started'])
        intent = None if context is None else release.value['start_intent']
        for state, original in zip(snap.states, self.prepared.original):
            allowed = (True,) if state.name in started else (False, True) if state.name == intent else (False,)
            m.require((state.name, state.pin) == (original.name, original.pin)
                      and state.active in allowed and (not state.active or original.active),
                      'environment-preparation-timer-drift')
        m.require(snap.whatsapp_timer_off is True and snap.worker_off is True,
                  'environment-preparation-worker-drift')
        return True

    def _prepared_gate(self):
        if getattr(self, 'require_preparation', False):
            m.require(self.prepared is not None and self.preparation is not None
                      and self.preparation.authenticate(self.prepared) == self.prepared,
                      'environment-preparation-required')

    def boundary(self):
        return self.readers.supervisor(x.REHEARSAL_SECONDS)

    def evidence_bytes(self, path):
        path = Path(path)
        if path in (self.runtime.ROOT/'compose.json',h.HOST_JOURNAL):
            return self.runtime.trusted_bytes(path)
        if path == proxy.CUSTOM:
            return self.proxy_files.trusted_bytes(path)
        if path == Path('/etc/easypanel/traefik/config/kan131-qa.yaml'):
            until = min(self.end,self.clock()+5)
            from maintenance_unit_files import _observe
            first = _observe(str(path),(0o644,),65536,until)
            second = _observe(str(path),(0o644,),65536,until)
            m.require(first == second, 'environment-evidence-drift')
            return first[0]
        raise m.Rejected('environment-evidence-path')

    def loaded(self):
        before = self.proxy._proxy()
        started = time.time_ns()
        value = self.proxy.loaded_config(before['Id'],before['Networks']['easypanel']['IPAddress'])
        m.require(value['proxy_id'] == before['Id'] and started <= value['observed_at_ns'] <= time.time_ns()
                  and proxy.same(before,self.proxy._proxy()), 'environment-loaded-origin')
        return value

    def static_panel(self):
        self.boundary()
        self.proxy._installed()
        files = self.proxy._files()
        m.require(m.sha(self.evidence_bytes(Path('/etc/easypanel/traefik/config/kan131-qa.yaml')))
                  == completion.LEGACY_SHA, 'environment-legacy-route')
        pin = self.manifest['panel_source_sha256']
        if self.manifest.get('exercise_scope') == x.RETURN_SCOPE and getattr(self.complete, 'returned', False):
            pin = self.manifest['returned_panel_sha256']
        row = prep.service_record(self.api.call('inspectComposeService',panel.service_payload()))
        m.require(row.get('type') == 'compose' and row.get('projectName') == panel.PROJECT
                  and row.get('name') == panel.SERVICE and row.get('enabled') is False
                  and row.get('source',{}).get('type') == 'inline'
                  and type(row['source'].get('content')) is str
                  and m.sha(row['source']['content'].encode('utf8')) == pin,
                  'environment-panel-fixture')
        m.require(prep.actions_terminal(self.api.call('listActions',panel.actions_payload())) is True,
                  'environment-panel-actions')
        loaded = self.loaded()
        for name,rule in self.proxy.guards['http']['routers'].items():
            actual = loaded['routers'].get(name+'@file')
            m.require(type(actual) is dict and actual.get('status') == 'enabled'
                      and proxy.same(self.proxy._router_config(actual),rule), 'environment-static-access')
        m.require(files == self.proxy._files(), 'environment-proxy-file-drift')
        self.boundary()
        return True

    def bootstrap_check(self, scope, operation):
        m.require(self.host_check(scope,operation) is True and self.static_panel() is True,
                  'environment-bootstrap-required')
        return True

    def full_gate(self):
        m.require(self.exclusion is not None, 'environment-fence-not-bound')
        result = self.exclusion.check(self.scope.owner,self.scope.pins)
        m.require(type(result) is m.FenceEvidence and result.owner == self.scope.owner
                  and result.pins == self.scope.pins and result.backup_lock_held is True
                  and result.external_host_policies_verified is True and result.no_other_mutators is True,
                  'environment-exclusion-unproven')
        return True

    def guard_snapshot(self, scope, path, entry, deadline):
        m.require(scope == self.scope and self.clock() < deadline, 'environment-guard-scope')
        self.boundary()
        loaded = self.loaded()
        return e.LoadedAbsence(scope.owner,path,entry,loaded['proxy_id'],self.clock(),
                              loaded['routers'],loaded['middlewares'])

    def evo_loaded(self, scope, entry, deadline):
        loaded = self.guard_snapshot(scope,h.EVO_GUARD,entry,deadline)
        doc = json.loads(entry.data)['http']
        e.ConvergentStore._absent(loaded,entry)  # Validate any already-loaded owner rule.
        present = all(name+'@file' in loaded.routers for name in doc['routers']) and all(
            name+'@file' in loaded.middlewares for name in doc['middlewares'])
        return e.LoadedGuard(scope.owner,entry,loaded.observed_at,present)

    def _journal_directory(self):
        self.scheduling.bootstrap.journal_policy()
        path = self.runtime.ROOT/'api-maintenance'
        for parent in (self.runtime.ROOT,*self.runtime.ROOT.parents):
            info = parent.lstat()
            m.require(parent.resolve(strict=True) == parent and stat.S_ISDIR(info.st_mode)
                      and info.st_uid == info.st_gid == 0 and not info.st_mode&0o022,
                      'environment-root-path')
        if not os.path.lexists(path):
            path.mkdir(mode=0o700)
            fd = os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:os.fsync(fd)
            finally:os.close(fd)
        info = path.lstat()
        m.require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
                  and info.st_uid == info.st_gid == 0 and stat.S_IMODE(info.st_mode) == 0o700,
                  'environment-journal-directory')
        fd = os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:os.fsync(fd)
        finally:os.close(fd)

    def preflight(self, *, prepared_required=False):
        if prepared_required or getattr(self, 'prepared', None) is not None:
            self._prepared_gate()
        self.boundary()
        for path in (m.GUARD,m.JOURNAL,h.EVO_GUARD,h.HOST_JOURNAL,h.RELEASE_JOURNAL,
                     self.runtime.ROOT/'managed',self.runtime.ROOT/'ownership.json',
                     self.runtime.ROOT/'lifecycle.json',self.runtime.ROOT/'roundtrip.json'):
            m.require(not os.path.lexists(path), 'environment-existing-transaction')
        for path in self.manifest['files']:self.readers.source(path,65536)
        for path in self.manifest['directory_entries']:self.readers.directory(path)
        for path in self.manifest['binaries']:self.readers.binary(path)
        self.static_panel()
        self.complete._observe()  # Do not consume/rebase the later transaction baseline.
        inventory = self.scheduling.inventory()
        self.readers.quiet_processes(inventory['processes'],inventory['states'],self.scope.host_pins)
        idle = self.readers.idle()
        m.require(all(pids == () for _,pids in idle.apt_locks)
                  and all(job in ('','0') for _,job in idle.unit_jobs)
                  and idle.systemd_jobs == idle.queued_shutdown == idle.unclassified_updates == ()
                  and idle.scheduled_shutdown is None, 'environment-preflight-jobs-busy')
        snapshot = timers.ProductionRead(timers.FixedSystemctlRunner(),UnitFiles()).read()
        m.require(tuple((state.name,state.pin) for state in snapshot.states) == self.scope.pins.timer_sha256
                  and snapshot.whatsapp_timer_off is True and snapshot.worker_off is True,
                  'environment-preflight-timers')
        self.boundary()
        return dict(status='observed',mode='preflight',approval=False,maintenance_armed=False,
                    production_cutover=False,source_count=len(self.manifest['files']),
                    timer_count=len(snapshot.states),job_observation_count=len(idle.unit_jobs),
                    calls_and_bot_paused=True,panel_fixture_disabled=True)

    def build(self):
        m.require(self.exercise is None, 'environment-build-single-use')
        self._prepared_gate()
        self.static_panel()
        self.complete.capture()
        with self.lock.acquire(timeout=1):
            self._journal_directory()
            boot = self.scheduling.bootstrap
            journal = h.JsonJournal(self.backup,self.runtime,h.HOST_JOURNAL,
                                     policy_check=boot.journal_policy,lock=self.lock)
            release_journal = h.JsonJournal(self.backup,self.runtime,h.RELEASE_JOURNAL,
                                             policy_check=boot.journal_policy,lock=self.lock)
            evidence = lambda:self.runtime.json_object(self.evidence_bytes(h.HOST_JOURNAL))
            if self.scope.scope == x.RETURN_SCOPE:
                from roundtrip_release import Completion
                import native_routing
                self.complete = Completion(self.scope, self.lock, self.prepared,
                    self.preparation.verify_reference, lambda: self.roundtrip_factory(self),
                    evidence, native_routing.Files(self.boundary), self.boundary)
                execute = self.complete
            else:
                self.complete.evidence_reader = evidence
                execute = self.complete.exercise
            host_runner = h.FixedHostRunner()
            if not self.maintenance_attempted:
                host_runner = FirstStop(host_runner, self._require_start_budget)
            host = h.HostScheduling(journal,boot.host_policy,approved_pins=self.scope.host_pins,
                inventory=self.scheduling.inventory,runner=host_runner,lock=self.lock,
                process_contract=self.scheduling.actor_contract,completion_check=self.complete,clock=self.clock,
                rehearsal_deadline=self.end)
            self.scheduling.bind_host(host)
            evo = h.EvolutionGuardStore(boot.evo_policy)
            store = maintenance_store.Files(boot.journal_policy)
            proxy_id = self.proxy._proxy()['Id']
            guards = e.ConvergentStore(store,boot,path=m.GUARD,loaded_absence=self.guard_snapshot,
                                       proxy_id=proxy_id,wait_seconds=60)
            runner = timers.FixedSystemctlRunner()
            production_read = timers.ProductionRead(runner,UnitFiles())
            reader = production_read.read
            timer_control = timers.SystemdTimers(production_read,runner,self.scope.pins.timer_sha256,self.full_gate)
            self.exclusion = x.Exclusion(self.manifest,self.scope.pins.policy_sha256,pins=self.scope.pins,
                host_pins=self.scope.host_pins,source_reader=self.readers.source,
                directory_reader=self.readers.directory,binary_reader=self.readers.binary,lock=self.lock,
                independent_flock=self.readers.flock,host_inventory=self.scheduling.inventory,
                process_contract=self.scheduling.actor_contract,helper_identity=self.readers.helper,
                proxy=self.proxy,api=self.api,timer_reader=reader,worker_inventory=self.readers.workers,
                guard_store=guards,evo_store=evo,release_journal=release_journal,completion_check=self.complete,
                deadline=self.end,supervision_check=self.boundary,clock=self.clock,idle_boundary_reader=self.readers.idle)
            if getattr(self, 'require_preparation', False):
                self.exclusion.preparation = self.prepared
                self.exclusion.preparation_check = self.preparation.verify_reference
            fence = m.Fence(guards,timer_control,self.exclusion,maintenance_probe.NativeProbe(),
                            self.scope.pins,self.scope.owner)
            self.exercise = e.MaintenanceExercise(bootstrap=boot,host=host,evo_store=evo,fence=fence,
                exclusion=self.exclusion,release=e.ReleaseBindings(release_journal,self.complete,reader,runner),
                loaded_guard=self.evo_loaded,complete=execute,wait_seconds=60)
            if getattr(self, 'require_preparation', False):
                self.exercise.preparation = self.prepared
                self.exercise.preparation_check = self.preparation.authenticate
            self.scheduling.bind_exercise(self.exercise)
        return self.exercise

    def execute(self):
        """Run only the mode bound to the reviewed manifest at construction."""
        self.phase = 'preparation'
        self._require_start_budget()
        m.require(self.readers.check_calendar() is True, 'calendar-unproven')
        self._require_start_budget()
        self.prepare()
        self.phase = 'strict-preflight'
        self.preflight(prepared_required=True)
        self.phase = 'build'
        exercise = self.build()
        self.phase = 'exercise'
        # PREP may have had no STOPs. Host/guard effects still require tracking.
        if not self.maintenance_attempted:
            self._require_start_budget()
        self.maintenance_attempted = True
        proof = exercise.run()
        self.phase = 'final-verification'
        m.require(self.complete(proof, self.scope.host_pins) is True
                  and self.scheduling.host.value['stage'] == 'restored'
                  and exercise.release.value['stage'] == 'released',
                  'environment-restoration-unproven')
        self.preparation.verify_reference(self.prepared)
        final = self.preparation_runtime.strict_read()
        m.require(tuple((s.name, s.pin, s.active) for s in final.states)
                  == tuple((s.name, s.pin, s.active) for s in self.prepared.original),
                  'environment-original-timers-not-restored')
        m.require(h.HostScheduling._state(self.scheduling.host._observe())
                  == {u:(active, sub) for u, active, sub in self.prepared.host_original},
                  'environment-original-host-not-restored')
        self.phase = 'completed'
        mode = ('qa-roundtrip-generation-3' if self.scope.scope == x.RETURN_SCOPE
                else 'maintenance-exercise-no-data-cut')
        return dict(status='pass', mode=mode, approval=False,
                    production_cutover=False, maintenance_armed=False,
                    completion_id=proof.completion_id, original_timers_restored=True,
                    original_host_dispatchers_restored=True, calls_and_bot_paused=True)
