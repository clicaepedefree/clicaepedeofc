"""Offline composition fixtures. No host/network commands or production proof."""
import copy
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
import operational_exclusion as x
import maintenance_fence as m
from maintenance_timers import TrustedFile
import operational_host as h
import operational_proxy as p
import panel_client as panel
import panel_access


class Fixture:
    def __init__(self):
        self.owner = 'a' * 32
        self.config = b'{"billing_enabled":false,"whatsapp_enabled":false}'
        self.rows = {u: dict(ActiveState='inactive', SubState='dead', MainPID='0',
                            Job='0', Result='success', ExecMainStatus='0', NeedDaemonReload='no')
                     for u in h.HOST_UNITS + h.HOST_JOBS}
        self.processes = ()
        self.helper = None
        self.idle_edit = lambda frame: frame
        self.binary = x.BinaryIdentity('/usr/bin/python3.12', 'e' * 64, 0, 0, 0o755)
        self.manifest = dict(owner=self.owner, exclusive_window=True, complete_known_sources=True,
            lock_id='reviewed-device-inode', writer_scope_sha256='b' * 64,
            files={'/etc/clicaepede/kan135/config.json': dict(sha256=m.sha(self.config), modes=[0o600]),
                   '/etc/crontab': dict(sha256=m.sha(b'cron'), modes=[0o644])},
            directory_entries={'/etc/cron.d': ['reviewed']},
            binaries={'/usr/bin/python3': asdict(self.binary)}, cron_sources=['/etc/crontab'],
            timer_pins=[[u, 'c' * 64] for u in m.TIMERS],
            host_unit_pins=[[u, 'd' * 64] for u in h.HOST_UNITS + h.HOST_JOBS],
            host_source_pins=[['/etc/crontab', m.sha(b'cron')]],
            panel_source_sha256=m.sha(b'approved-inline'),
            worker_units=['kan135-whatsapp.service', 'billing.service'])
        self.files = {'/etc/clicaepede/kan135/config.json': TrustedFile(self.config, 0, 0, 0o600),
                      '/etc/crontab': TrustedFile(b'cron', 0, 0, 0o644)}
        self.worker_rows = {u: copy.deepcopy(self.rows['cron.service']) for u in self.manifest['worker_units']}
        self.snap = m.TimerSnapshot(tuple(m.TimerState(u, 'c' * 64, True, True) for u in m.TIMERS), True, True)
        self.admin = None
        self.fence_journal = None
        self.evo = m.Entry(h.evo_guard(self.owner), 'evo-r1', 0, 0, 0o644)
        self.journal = None
        self.loaded_edit = lambda row: None
        self.proxy = object.__new__(p.ExternalCheck)
        self.api = SimpleNamespace(call=self.api_call)
        self.proxy.api = self.api
        self.proxy.guards = panel_access.access_guards('192.0.2.8', 'example.easypanel.host')
        self.proxy.loaded_config = p.DockerLoadedConfig(None)
        self.proxy.loaded_config.docker = SimpleNamespace()
        self.proxy._installed = Mock(return_value='reviewed-prefix')
        self.proxy._files = Mock(return_value=(b'main', b'pinned-custom'))
        self.proxy._proxy = Mock(return_value={'Id': 'f' * 64,
            'Networks': {'easypanel': {'IPAddress': '192.0.2.2'}}})
        self.content = 'approved-inline'
        self.enabled = False
        self.actions = [dict(projectName=panel.PROJECT, serviceName=panel.SERVICE, status='done')]
        self.flock = x.FlockIdentity(self.manifest['lock_id'], os.getpid(), True)
        self.complete = True
        self.supervised = True
        self.now = 100.0
        self.calls = 0

    def api_call(self, operation, payload):
        if operation == 'listActions':
            return copy.deepcopy(self.actions)
        assert operation == 'inspectComposeService'
        return dict(type='compose', projectName=panel.PROJECT, name=panel.SERVICE, enabled=self.enabled,
                    source=dict(type='inline', content=self.content))

    def loaded(self, *args):
        routers = {n + '@file': dict(copy.deepcopy(v), status='enabled')
                   for n, v in self.proxy.guards['http']['routers'].items()}
        middlewares = {}
        for entry in (self.admin, self.evo):
            if entry is not None:
                doc = json.loads(entry.data)['http']
                routers.update({n + '@file': dict(v, status='enabled') for n, v in doc['routers'].items()})
                middlewares.update({n + '@file': dict(v, status='enabled') for n, v in doc['middlewares'].items()})
        row = dict(schema=1, observed_at_ns=time.time_ns(), proxy_id='f' * 64,
                   routers=routers, services={}, middlewares=middlewares)
        self.loaded_edit(row)
        return row

    def inventory(self):
        self.calls += 1
        return dict(units=self.host_pins.units, sources=self.host_pins.sources,
                    states=copy.deepcopy(self.rows), processes=self.processes)

    def build(self, **overrides):
        self.proxy.loaded_config = p.DockerLoadedConfig(None)
        sha = m.sha(m.encode(self.manifest))
        self.pins = m.Pins(self.manifest['lock_id'], sha, 'b' * 64,
                           tuple(map(tuple, self.manifest['timer_pins'])))
        self.host_pins = h.HostPins(sha, tuple(map(tuple, self.manifest['host_unit_pins'])),
                                    tuple(map(tuple, self.manifest['host_source_pins'])))
        kw = dict(pins=self.pins, host_pins=self.host_pins,
            source_reader=lambda path, limit: self.files[path],
            directory_reader=lambda path: ('reviewed',), binary_reader=lambda path: self.binary,
            lock=SimpleNamespace(held=lambda: True), independent_flock=lambda: self.flock,
            host_inventory=self.inventory, process_contract=lambda *args: True,
            helper_identity=lambda proc: self.helper, proxy=self.proxy, api=self.api,
            timer_reader=lambda: self.snap, worker_inventory=lambda units: self.worker_rows,
            guard_store=SimpleNamespace(read=lambda path: self.fence_journal if path == m.JOURNAL else self.admin),
            evo_store=SimpleNamespace(read=lambda path: self.evo),
            release_journal=SimpleNamespace(read=lambda: copy.deepcopy(self.journal)),
            completion_check=lambda proof: self.complete, deadline=999,
            supervision_check=lambda: self.supervised, clock=lambda: self.now,
            idle_boundary_reader=self.idle_frame)
        kw.update(overrides)
        self.ex = x.Exclusion(self.manifest, sha, **kw)
        # Only transport is mocked: loaded metadata/config comparisons execute.
        self.ex.proxy.loaded_config = Mock(side_effect=self.loaded)
        return self.ex

    def idle_frame(self):
        scope = self.manifest['idle_boundary']
        return self.idle_edit(x.IdleBoundary(self.helper.boot_id, time.time_ns(),
            tuple((v, ()) for v in scope['apt_lock_paths']),
            tuple((v, '0') for v in scope['job_units']), (), (), None, ()))

    def check(self):
        return self.ex.check(self.owner, self.pins)

    def arm(self):
        self.admin = m.Entry(m.guard_bytes(self.owner), 'admin-r1', 0, 0, 0o644)
        before = [s.active for s in self.snap.states]
        self.fence_journal = m.Entry(m.encode(dict(schema=1, owner=self.owner,
            pins=dict(lock_id=self.pins.lock_id, policy=self.pins.policy_sha256,
                      scope=self.pins.writer_scope_sha256, timers=self.pins.timer_sha256),
            guard_sha256=m.sha(self.admin.data), guard_revision=self.admin.revision,
            before=before, stage='armed')), 'journal-r1', 0, 0, 0o600)
        self.snap = replace(self.snap, states=tuple(replace(s, active=False) for s in self.snap.states))
        verification = m.Verification(self.owner, m.sha(self.admin.data), 'journal-r1', 'b' * 64)
        self.ex.mark_armed(verification)
        return verification

    def release_plan(self):
        proof = m.SuccessProof(self.arm(), 'legacy-exercise-completion')
        self.ex.authorize_release(proof)
        def entry(e):
            return dict(data_hex=e.data.hex(), revision=e.revision, uid=e.uid, gid=e.gid, mode=e.mode)
        self.journal = dict(schema=1, owner=self.owner, pins=asdict(self.pins), proof=asdict(proof),
                            evo_path=h.EVO_GUARD, admin=entry(self.admin), evo=entry(self.evo),
                            fence_journal=dict(data_hex=self.fence_journal.data.hex(), revision=self.fence_journal.revision),
                            original=[asdict(s) for s in self.ex.before],
                            stage='guard-delete-intent', deleted=[], started=[], start_intent=None)


class ExclusionTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.f.build()

    def rejected(self, code=None):
        return self.assertRaisesRegex(m.Rejected, code or '^exclusion-')

    def test_bootstrap_allows_active_six_but_requires_idle_services(self):
        self.assertEqual(self.f.check(), m.FenceEvidence(self.f.owner, self.f.pins, True, True, True))

    def test_sources_and_human_window_not_sufficient(self):
        self.f.flock = True
        with self.rejected('real-flock'):
            self.f.check()

    def test_missing_binding_rejected(self):
        with self.rejected('bindings-required'):
            self.f.build(helper_identity=None)

    def test_wrong_manifest_hash(self):
        with self.rejected('manifest-scope'):
            self.f.build(pins=replace(self.f.pins, policy_sha256='0' * 64))

    def test_foreign_guard(self):
        self.f.evo = replace(self.f.evo, data=h.evo_guard('0' * 32))
        with self.rejected('foreign-guard'):
            self.f.check()

    def test_wrong_guard_metadata(self):
        self.f.evo = replace(self.f.evo, uid=1000)
        with self.rejected('foreign-guard'):
            self.f.check()

    def test_loaded_wrong_owner(self):
        def edit(row):
            row['middlewares']['kan140-evolution-maintenance-owner@file']['headers']['customResponseHeaders'][m.HEADER] = '0' * 32
        self.f.loaded_edit = edit
        with self.rejected('loaded-owner-middleware'):
            self.f.check()

    def test_static_guard_drift(self):
        self.f.loaded_edit = lambda row: row['routers'].pop(next(iter(row['routers'])))
        with self.rejected('static-guard-drift'):
            self.f.check()

    def test_queued_prune_shell(self):
        self.f.processes = (h.Process(900, '123', ('/bin/sh', '-c', 'sleep 600; docker system prune'), '/bin/sh', ''),)
        with self.rejected('queued-writer'):
            self.f.check()

    def test_apt_process(self):
        self.f.processes = (h.Process(900, '123', ('/usr/bin/apt-get', 'upgrade'), '/usr/bin/apt-get', ''),)
        with self.rejected('queued-writer'):
            self.f.check()

    def test_manual_docker_requires_independent_contract(self):
        self.f.ex.process_contract = lambda *args: False
        with self.rejected('process-contract'):
            self.f.check()

    def test_host_job_queued(self):
        self.f.rows['apt-daily.service']['Job'] = '23'
        with self.rejected('host-job'):
            self.f.check()

    def test_host_not_paused(self):
        self.f.rows['cron.service'].update(ActiveState='active', SubState='running')
        with self.rejected('not-paused'):
            self.f.check()

    def test_worker_active(self):
        self.f.worker_rows['billing.service']['MainPID'] = '777'
        with self.rejected('worker-active'):
            self.f.check()

    def test_panel_jobs_active(self):
        self.f.actions[0]['status'] = 'queued'
        with self.rejected('panel-active-actions'):
            self.f.check()

    def test_panel_current_source_drift(self):
        self.f.content = 'not-current-source'
        with self.rejected('panel-source-drift'):
            self.f.check()

    def test_pins_drift(self):
        with self.rejected('pins-drift'):
            self.f.ex.check(self.f.owner, replace(self.f.pins, writer_scope_sha256='0' * 64))

    def test_source_drift(self):
        self.f.files['/etc/crontab'] = TrustedFile(b'new cron', 0, 0, 0o644)
        with self.rejected('source-drift'):
            self.f.check()

    def private_script(self, approved_modes, actual_mode, uid=0):
        path = '/root/approved-private-script.py'
        data = b'pass\n'
        self.f.manifest['files'][path] = dict(sha256=m.sha(data), modes=approved_modes)
        self.f.files[path] = TrustedFile(data, uid, 0, actual_mode)
        self.f.build()

    def test_approved_private_root_script_0700(self):
        self.private_script([0o600, 0o700], 0o700)
        self.assertTrue(self.f.check().no_other_mutators)

    def test_0700_requires_explicit_manifest_approval(self):
        self.private_script([0o600], 0o700)
        with self.rejected('source-drift'):
            self.f.check()

    def test_private_script_nonroot_owner_rejected(self):
        self.private_script([0o600, 0o700], 0o700, uid=1000)
        with self.rejected('source-drift'):
            self.f.check()

    def test_group_or_other_writable_script_not_approvable(self):
        for mode in (0o720, 0o702, 0o770, 0o777):
            with self.subTest(mode=oct(mode)):
                self.private_script([mode], mode)
                with self.rejected('source-pin'):
                    self.f.check()

    def test_actual_group_writable_script_rejected_under_safe_pins(self):
        self.private_script([0o600, 0o700], 0o770)
        with self.rejected('source-drift'):
            self.f.check()

    def test_binary_drift(self):
        self.f.binary = replace(self.f.binary, sha256='0' * 64)
        with self.rejected('binary-drift'):
            self.f.check()

    def test_directory_inventory_drift(self):
        self.f.ex.directories = lambda path: ('reviewed', 'new-queued-writer')
        with self.rejected('source-list-drift'):
            self.f.check()

    def test_host_source_pin_drift(self):
        original = self.f.inventory
        def drift():
            row = original()
            row['sources'] = (('/etc/crontab', '0' * 64),)
            return row
        self.f.ex.inventory = drift
        with self.rejected('host-pin-drift'):
            self.f.check()

    def test_stale_loaded_snapshot(self):
        self.f.loaded_edit = lambda row: row.update(observed_at_ns=0)
        with self.rejected('loaded-stale'):
            self.f.check()

    def test_incomplete_manifest_even_with_reviewed_hash_rejected(self):
        self.f.manifest['complete_known_sources'] = False
        with self.rejected('manifest-scope'):
            self.f.build()

    def test_missing_human_window_rejected(self):
        self.f.manifest['exclusive_window'] = False
        with self.rejected('manifest-scope'):
            self.f.build()

    def test_independent_flock_wrong_pid_rejected(self):
        self.f.flock = replace(self.f.flock, pid=os.getpid() + 1)
        with self.rejected('real-flock'):
            self.f.check()

    def test_runtime_depth_or_lock_ack_is_not_independent_evidence(self):
        self.f.ex.lock = SimpleNamespace(held=lambda: True)
        self.f.flock = dict(lock_id=self.f.pins.lock_id, pid=os.getpid(), held=True)
        with self.rejected('real-flock'):
            self.f.check()

    def test_no_recursion_into_scheduling_verify(self):
        self.f.check()
        self.assertEqual(self.f.calls, 1)

    def test_timer_pin_drift(self):
        self.f.snap = replace(self.f.snap, states=(replace(self.f.snap.states[0], pin='0' * 64),) + self.f.snap.states[1:])
        with self.rejected('timer-drift'):
            self.f.check()

    def test_nonidle_timer_service(self):
        self.f.snap = replace(self.f.snap, states=(replace(self.f.snap.states[0], idle=False),) + self.f.snap.states[1:])
        with self.rejected('timer-drift'):
            self.f.check()

    def test_mark_armed_requires_inactive_six(self):
        self.f.arm()
        self.f.snap = replace(self.f.snap, states=(replace(self.f.snap.states[0], active=True),) + self.f.snap.states[1:])
        with self.rejected('timer-drift'):
            self.f.check()

    def test_guard_cannot_disappear_after_seen_before_arm(self):
        self.f.admin = m.Entry(m.guard_bytes(self.f.owner), 'admin-r1', 0, 0, 0o644)
        self.f.check()
        self.f.admin = None
        with self.rejected('owned-guard-missing'):
            self.f.check()

    def test_release_absence_requires_deleted_bitmap(self):
        self.f.release_plan()
        self.f.evo = None
        with self.rejected('owned-guard-missing'):
            self.f.check()

    def test_owned_release_allows_only_journaled_absence(self):
        self.f.release_plan()
        self.f.journal['deleted'] = ['evo', 'admin']
        self.f.evo = self.f.admin = None
        self.assertTrue(self.f.check().no_other_mutators)

    def test_release_completion_is_fresh(self):
        self.f.release_plan()
        self.f.journal['deleted'] = ['evo']
        self.f.evo = None
        self.f.complete = False
        with self.rejected('release-unproven'):
            self.f.check()

    def test_release_foreign_owner(self):
        self.f.release_plan()
        self.f.journal['owner'] = '0' * 32
        with self.rejected('release-unproven'):
            self.f.check()

    def restoration(self):
        self.f.release_plan()
        self.f.journal.update(deleted=['evo', 'admin'],
                              stage='maintenance-committed-timer-restore-pending')
        self.f.evo = self.f.admin = None

    def activate(self, *names):
        self.f.snap = replace(self.f.snap, states=tuple(
            replace(s, active=s.name in names) for s in self.f.snap.states))

    def test_release_exact_ordered_restoration_progress(self):
        self.restoration()
        self.f.check()
        for i, name in enumerate(m.TIMERS):
            self.f.journal.update(stage='timer-start-intent', start_intent=name)
            self.f.check()  # Durable intent precedes the actual start.
            self.activate(*m.TIMERS[:i + 1])
            self.f.check()  # The same intent covers the observed start result.
            self.f.journal.update(stage='timer-start-confirmed', start_intent=None,
                                  started=list(m.TIMERS[:i + 1]))
            self.f.check()
        self.f.journal['stage'] = 'released'
        self.assertTrue(self.f.check().no_other_mutators)

    def test_release_unjournaled_activation_rejected(self):
        self.restoration()
        self.activate(m.TIMERS[0])
        with self.rejected('timer-drift'):
            self.f.check()

    def test_release_wrong_timer_activation_under_valid_intent_rejected(self):
        self.restoration()
        self.f.journal.update(stage='timer-start-intent', start_intent=m.TIMERS[0])
        self.activate(m.TIMERS[1])
        with self.rejected('timer-drift'):
            self.f.check()

    def test_release_confirmed_timer_must_actually_be_active(self):
        self.restoration()
        self.f.journal.update(stage='timer-start-confirmed', started=[m.TIMERS[0]])
        with self.rejected('timer-drift'):
            self.f.check()

    def test_release_nonprefix_started_bitmap_rejected(self):
        self.restoration()
        self.f.journal.update(stage='timer-start-confirmed', started=[m.TIMERS[1]])
        self.activate(m.TIMERS[1])
        with self.rejected('release-progress'):
            self.f.check()

    def test_release_nonnext_intent_rejected(self):
        self.restoration()
        self.f.journal.update(stage='timer-start-intent', start_intent=m.TIMERS[1])
        with self.rejected('release-progress'):
            self.f.check()

    def test_release_restore_before_both_deletions_rejected(self):
        self.f.release_plan()
        self.f.journal.update(stage='timer-start-intent', deleted=['evo'], start_intent=m.TIMERS[0])
        self.f.evo = None
        with self.rejected('release-progress'):
            self.f.check()

    def test_release_original_states_are_bound_to_armed_journal(self):
        self.restoration()
        self.f.journal['original'][0]['active'] = False
        with self.rejected('release-original-drift'):
            self.f.check()

    def test_release_original_journal_revision_drift_rejected(self):
        self.restoration()
        self.f.journal['fence_journal']['revision'] = 'foreign-revision'
        with self.rejected('release-original-drift'):
            self.f.check()

    def test_release_journal_changes_during_observation_rejected(self):
        self.restoration()
        def change(row):
            self.f.journal.update(stage='timer-start-intent', start_intent=m.TIMERS[0])
        self.f.loaded_edit = change
        with self.rejected('release-journal-drift'):
            self.f.check()

    def test_release_originally_inactive_timer_cannot_be_restored(self):
        self.f.snap = replace(self.f.snap, states=(replace(self.f.snap.states[0], active=False),)
                              + self.f.snap.states[1:])
        self.restoration()
        self.f.journal.update(stage='timer-start-intent', start_intent=m.TIMERS[0])
        self.activate(m.TIMERS[0])
        with self.rejected('release-progress'):
            self.f.check()

    def test_release_released_stage_requires_all_original_active_timers(self):
        self.restoration()
        self.f.journal['stage'] = 'released'
        with self.rejected('release-progress'):
            self.f.check()

    def test_panel_enabled_fixture_rejected_even_with_matching_sha(self):
        self.f.enabled = True
        with self.rejected('panel-source-drift'):
            self.f.check()

    def test_panel_false_like_value_is_not_disabled(self):
        for value in (0, None, 'false'):
            with self.subTest(value=value):
                self.f.enabled = value
                with self.rejected('panel-source-drift'):
                    self.f.check()

    def test_deadline_and_supervision(self):
        self.f.now = 1000
        with self.rejected('deadline-or-supervision'):
            self.f.check()
        self.f.now = 100
        self.f.supervised = False
        with self.rejected('deadline-or-supervision'):
            self.f.check()

    def helper_fixture(self):
        proc = h.Process(716, '12345', ('/usr/bin/python3', '/usr/share/unattended-upgrades/unattended-upgrade-shutdown', '--wait-for-signal'),
                         '/usr/bin/python3.12 (deleted)', '0::/system.slice/unattended-upgrades.service')
        self.f.processes = (proc,)
        self.f.rows['unattended-upgrades.service'].update(ActiveState='active', SubState='running', MainPID='716')
        self.f.helper = x.HelperIdentity('specific-boot', 716, proc.start, proc.argv, proc.exe,
                                         'e50d468' + '0' * 57, 'independently-reviewed-loaded-source')
        self.f.manifest['shutdown_helper'] = asdict(self.f.helper)
        self.f.build()

    def test_exact_loaded_helper_identity(self):
        self.helper_fixture()
        self.assertTrue(self.f.check().no_other_mutators)

    def test_stale_helper_identity(self):
        self.helper_fixture()
        self.f.helper = replace(self.f.helper, start='54321')
        with self.rejected('helper-unproven'):
            self.f.check()

    def test_helper_wrong_boot_rejected(self):
        self.helper_fixture()
        self.f.helper = replace(self.f.helper, boot_id='different-boot')
        with self.rejected('helper-unproven'):
            self.f.check()

    def test_helper_current_exe_hash_is_not_loaded_fd_hash(self):
        self.helper_fixture()
        self.f.helper = replace(self.f.helper, exe_fd_sha256='f' * 64)
        with self.rejected('helper-unproven'):
            self.f.check()

    def test_deleted_exe_not_normalized(self):
        self.helper_fixture()
        self.f.helper = replace(self.f.helper, exe='/usr/bin/python3.12')
        with self.rejected('helper-unproven'):
            self.f.check()

    def test_unbound_helper_not_proof(self):
        self.helper_fixture()
        self.f.helper = True
        with self.rejected('helper-unproven'):
            self.f.check()

    def actor_fixture(self):
        self.helper_fixture()
        old = self.f.helper
        proc = self.f.processes[0]
        self.f.helper = x.ExistingOSShutdownListener(old.boot_id, old.pid, old.start,
            old.argv, old.exe, old.exe_fd_sha256, proc.cgroup, old.pid)
        self.f.manifest.update(exercise_scope=x.EXERCISE_SCOPE, panel_source_kind='fixture',
            no_signal_human_window=True, no_shutdown_human_window=True,
            shutdown_helper=dict(mode=x.TRUSTED_LISTENER, identity=asdict(self.f.helper),
                loaded_script_bytes='UNPROVEN', loaded_script_integrity='UNPROVEN',
                actor_trust_assumption=x.ACTOR_ASSUMPTION),
            idle_boundary=dict(apt_lock_paths=['/var/lib/dpkg/lock', '/var/lib/dpkg/lock-frontend',
                '/var/lib/apt/lists/lock', '/var/cache/apt/archives/lock'],
                job_units=list(h.HOST_UNITS + h.HOST_JOBS) + ['shutdown.target', 'reboot.target']))
        self.f.build()

    def test_actor_mode_accepts_only_explicit_trust_not_source_provenance(self):
        self.actor_fixture()
        self.assertTrue(self.f.check().no_other_mutators)
        self.assertEqual(self.f.ex.manifest['shutdown_helper']['loaded_script_bytes'], 'UNPROVEN')
        self.assertFalse(hasattr(self.f.helper, 'source_identity'))

    def test_return_listener_needs_separate_review_and_stable_identity(self):
        self.actor_fixture()
        self.f.manifest.update(exercise_scope=x.RETURN_SCOPE, panel_source_kind='roundtrip',
                               returned_panel_sha256='a'*64, instance_ids_sha256='b'*64,
                               legacy_route_sha256='c'*64)
        with self.rejected('actor-scope-required'):
            self.f.build()
        self.f.manifest['approved_listener_scope'] = x.RETURN_SCOPE
        self.f.build(completion_check=Mock(returned=False))
        self.assertTrue(self.f.check().no_other_mutators)
        self.f.helper = replace(self.f.helper, main_pid=self.f.helper.pid+1)
        with self.rejected('listener-identity'):
            self.f.check()

    def test_actor_mode_missing_reader_rejected(self):
        self.actor_fixture()
        with self.rejected('actor-scope-required'):
            self.f.build(idle_boundary_reader=None)

    def test_actor_flag_alone_rejected(self):
        self.f.manifest['shutdown_helper'] = dict(mode=x.TRUSTED_LISTENER)
        with self.rejected('actor-scope-required'):
            self.f.build()

    def test_boolean_mode_not_approval(self):
        self.f.manifest['shutdown_helper'] = dict(mode=True)
        with self.rejected('helper-mode'):
            self.f.build()

    def test_actor_mode_cannot_claim_loaded_integrity(self):
        self.actor_fixture()
        self.f.manifest['shutdown_helper']['loaded_script_integrity'] = 'PROVEN'
        with self.rejected('actor-scope-required'):
            self.f.build()

    def test_actor_mode_requires_no_signal_and_no_shutdown_window(self):
        for field in ('no_signal_human_window', 'no_shutdown_human_window'):
            with self.subTest(field=field):
                self.actor_fixture()
                self.f.manifest[field] = False
                with self.rejected('actor-scope-required'):
                    self.f.build()

    def test_actor_mode_fixture_only_and_no_data_cut(self):
        for field, value in (('exercise_scope', 'DATA_CUT'), ('panel_source_kind', 'core')):
            with self.subTest(field=field):
                self.actor_fixture()
                self.f.manifest[field] = value
                with self.rejected('actor-scope-required'):
                    self.f.build()

    def test_actor_mode_missing_process_not_silently_idle(self):
        self.actor_fixture()
        self.f.processes = ()
        self.f.rows['unattended-upgrades.service'].update(ActiveState='inactive', SubState='dead', MainPID='0')
        with self.rejected('existing-listener-missing'):
            self.f.check()

    def test_actor_identity_rejects_each_drift(self):
        changes = dict(boot_id='new-boot', pid=717, start='99999', argv=('/bin/sh',),
                       exe='/usr/bin/python3.12', exe_fd_sha256='f' * 64,
                       cgroup='0::/other.service', main_pid=717)
        for field, value in changes.items():
            with self.subTest(field=field):
                self.actor_fixture()
                self.f.helper = replace(self.f.helper, **{field: value})
                with self.rejected('existing-listener-identity'):
                    self.f.check()

    def test_actor_requires_typed_boundary_not_boolean_or_dict(self):
        self.actor_fixture()
        for value in (True, {}, None):
            with self.subTest(value=value):
                self.f.ex.idle_boundary = lambda: value
                with self.rejected('idle-boundary'):
                    self.f.check()

    def test_actor_idle_boundary_rejects_busy_or_incomplete_frames(self):
        changes = dict(boot_id='new-boot', observed_at_ns=0,
            apt_locks=(('/var/lib/dpkg/lock', (716,)),),
            unit_jobs=(('apt-daily.service', '42'),), systemd_jobs=(('42', 'shutdown.target'),),
            queued_shutdown=((800, '/sbin/shutdown'),), scheduled_shutdown={'USEC': '1'},
            unclassified_updates=((801, '/usr/bin/apt-get'),))
        for field, value in changes.items():
            with self.subTest(field=field):
                self.actor_fixture()
                self.f.idle_edit = lambda frame: replace(frame, **{field: value})
                with self.rejected('idle-boundary'):
                    self.f.check()
                self.f.idle_edit = lambda frame: frame

    def test_actor_helper_revalidated_after_frame(self):
        self.actor_fixture()
        old = self.f.helper
        self.f.ex.helper = Mock(side_effect=[old, replace(old, start='99999')])
        with self.rejected('listener-reused'):
            self.f.check()

    def test_actor_complete_lock_inventory_with_holder_rejected(self):
        self.actor_fixture()
        self.f.idle_edit = lambda frame: replace(frame,
            apt_locks=((frame.apt_locks[0][0], (999,)),) + frame.apt_locks[1:])
        with self.rejected('idle-boundary'):
            self.f.check()

    def test_actor_complete_unit_inventory_with_job_rejected(self):
        self.actor_fixture()
        self.f.idle_edit = lambda frame: replace(frame,
            unit_jobs=((frame.unit_jobs[0][0], '42'),) + frame.unit_jobs[1:])
        with self.rejected('idle-boundary'):
            self.f.check()

    def test_actor_boundary_read_error_not_empty_success(self):
        self.actor_fixture()
        self.f.ex.idle_boundary = Mock(side_effect=OSError('private host detail'))
        with self.assertRaisesRegex(m.Rejected, '^exclusion-observation-failed$'):
            self.f.check()

    def test_actor_mode_still_requires_flock(self):
        self.actor_fixture()
        self.f.flock = True
        with self.rejected('real-flock'):
            self.f.check()

    def test_actor_mode_still_rejects_host_jobs(self):
        self.actor_fixture()
        self.f.rows['apt-daily.service']['Job'] = '42'
        with self.rejected('host-job'):
            self.f.check()

    def test_actor_mode_still_rejects_queued_prune(self):
        self.actor_fixture()
        self.f.processes += (h.Process(900, '123', ('/bin/sh', '-c', 'sleep 60; docker system prune'), '/bin/sh', ''),)
        with self.rejected('queued-writer'):
            self.f.check()

    def test_actor_mode_cannot_bypass_postarm_timer_gate(self):
        self.actor_fixture()
        self.f.arm()
        self.f.snap = replace(self.f.snap, states=(replace(self.f.snap.states[0], active=True),) + self.f.snap.states[1:])
        with self.rejected('timer-drift'):
            self.f.check()

    def test_merged_proxy_module_selected_not_private_snapshot(self):
        self.assertEqual(Path(p.__file__).resolve().parent, SOURCE.resolve())

    def test_default_mode_does_not_accept_actor_identity(self):
        self.actor_fixture()
        self.f.manifest['shutdown_helper'] = asdict(self.f.helper)
        self.f.build()
        with self.rejected('helper-unproven'):
            self.f.check()

    def test_adapter_exception_sanitized(self):
        self.f.ex.inventory = Mock(side_effect=ValueError('secret'))
        with self.assertRaisesRegex(m.Rejected, '^exclusion-observation-failed$'):
            self.f.check()


if __name__ == '__main__':
    unittest.main()
