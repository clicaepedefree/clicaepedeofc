"""Concrete root composition for the maintenance-only scheduling exercise.

Caller authenticates PanelClient and supplies an independently reviewed manifest,
fresh human exclusive window and OUTER GNU timeout 900s. Construction only reads;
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
from operational_restore import Classifier
import panel_client as panel
import panel_preparation as prep


class Scheduling:
    """The same binding object owns pre-pause, commit and restoration checks."""
    def __init__(self, scope, manifest, approved_sha256, lock, readers, inventory,
                 *, clock=time.monotonic, deadline, supervision_check):
        self.scope,self.lock,self.readers,self.inventory = scope,lock,readers,inventory
        self.host,self.exercise = None,None
        self.classifier = Classifier(manifest,source_reader=readers.source,state_reader=readers.state,
            image_reader=readers.image,actor_contract=readers.actors,boundary=supervision_check)
        observed = inventory()
        m.require(observed['units'] == scope.host_pins.units and observed['sources'] == scope.host_pins.sources,
                  'schedule-original-pins')
        original = tuple((unit,observed['states'][unit]['ActiveState'],observed['states'][unit]['SubState'])
                         for unit in h.HOST_UNITS)
        bindings = b.ReadBindings(readers.source,readers.directory,readers.binary,readers.flock,
            inventory,self.actor_contract,readers.helper,readers.idle,lambda:self.host,
            self.release,self.classifier.classify,supervision_check)
        self.check = b.BootstrapReadCheck(scope,manifest,approved_sha256,lock=lock,bindings=bindings,
            original_states=original,boot_id=manifest['shutdown_helper']['identity']['boot_id'],
            deadline=deadline,clock=clock,read_seconds=20)
        self.bootstrap = e.Bootstrap(scope,lock,self.check,supervision_check,deadline=deadline,clock=clock)

    def release(self):
        return None if self.exercise is None else self.exercise.release

    def actor_contract(self, processes, rows, pins):
        m.require(pins == self.scope.host_pins, 'schedule-actor-pins')
        context = self.check._context(self.host,self.release()) if self.host is not None else None
        return self.classifier.process_contract(processes,rows,pins,context=context,
            held=self.lock.held(),frame=self.readers.idle() if context is not None else None)

    def bind_host(self, host):
        m.require(self.host is None and type(host) is h.HostScheduling and host.lock is self.lock
                  and host.pins == self.scope.host_pins and host.check == self.bootstrap.host_policy,
                  'schedule-host-binding')
        self.host = host

    def bind_exercise(self, exercise):
        m.require(self.exercise is None and type(exercise) is e.MaintenanceExercise
                  and exercise.host is self.host and exercise.bootstrap is self.bootstrap,
                  'schedule-exercise-binding')
        self.exercise = exercise


class Environment:
    def __init__(self, backup, runtime, api, manifest, approved_sha256, *, admin_address,
                 default_hostname, deadline, clock=time.monotonic):
        m.require(type(manifest) is dict and m.sha(m.encode(manifest)) == approved_sha256
                  and manifest.get('exercise_scope') == x.EXERCISE_SCOPE
                  and manifest.get('panel_source_kind') == 'fixture'
                  and str(runtime.ROOT) == '/etc/clicaepede/kan140', 'environment-reviewed-scope')
        self.backup,self.runtime,self.api,self.manifest = backup,runtime,api,manifest
        self.clock,self.end = clock,deadline
        self.readers = Readers(manifest,deadline=deadline,clock=clock)
        self.lock = h.SharedLock(backup,runtime,ownership_check=lambda:self.readers.flock().held)
        pins = m.Pins(manifest['lock_id'],approved_sha256,manifest['writer_scope_sha256'],
                      tuple(map(tuple,manifest['timer_pins'])))
        host_pins = h.HostPins(approved_sha256,tuple(map(tuple,manifest['host_unit_pins'])),
                              tuple(map(tuple,manifest['host_source_pins'])))
        self.scope = e.ExerciseScope(manifest['owner'],pins,host_pins)
        self.docker = managed.Docker(runtime.ROOT,seconds=min(900,max(1,deadline-clock())))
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
        self.complete = completion.Completion(self.docker,runtime,api,self.evidence_bytes,
            owner=self.scope.owner,source_sha256=manifest['panel_source_sha256'],deadline_check=self.boundary)
        self.exclusion,self.exercise = None,None

    def boundary(self):
        return self.readers.supervisor(900)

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
        row = prep.service_record(self.api.call('inspectComposeService',panel.service_payload()))
        m.require(row.get('type') == 'compose' and row.get('projectName') == panel.PROJECT
                  and row.get('name') == panel.SERVICE and row.get('enabled') is False
                  and row.get('source',{}).get('type') == 'inline'
                  and type(row['source'].get('content')) is str
                  and m.sha(row['source']['content'].encode('utf8')) == self.manifest['panel_source_sha256'],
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

    def preflight(self):
        self.boundary()
        for path in (m.GUARD,m.JOURNAL,h.EVO_GUARD,h.HOST_JOURNAL,h.RELEASE_JOURNAL,
                     self.runtime.ROOT/'managed',self.runtime.ROOT/'ownership.json',
                     self.runtime.ROOT/'lifecycle.json'):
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
        self.static_panel()
        self.complete.capture()
        with self.lock.acquire(timeout=1):
            self._journal_directory()
            boot = self.scheduling.bootstrap
            journal = h.JsonJournal(self.backup,self.runtime,h.HOST_JOURNAL,
                                     policy_check=boot.journal_policy,lock=self.lock)
            release_journal = h.JsonJournal(self.backup,self.runtime,h.RELEASE_JOURNAL,
                                             policy_check=boot.journal_policy,lock=self.lock)
            self.complete.evidence_reader = lambda:self.runtime.json_object(self.evidence_bytes(h.HOST_JOURNAL))
            host = h.HostScheduling(journal,boot.host_policy,approved_pins=self.scope.host_pins,
                inventory=self.scheduling.inventory,runner=h.FixedHostRunner(),lock=self.lock,
                process_contract=self.scheduling.actor_contract,completion_check=self.complete,clock=self.clock)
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
            fence = m.Fence(guards,timer_control,self.exclusion,maintenance_probe.NativeProbe(),
                            self.scope.pins,self.scope.owner)
            self.exercise = e.MaintenanceExercise(bootstrap=boot,host=host,evo_store=evo,fence=fence,
                exclusion=self.exclusion,release=e.ReleaseBindings(release_journal,self.complete,reader,runner),
                loaded_guard=self.evo_loaded,complete=self.complete.exercise,wait_seconds=60)
            self.scheduling.bind_exercise(self.exercise)
        return self.exercise
