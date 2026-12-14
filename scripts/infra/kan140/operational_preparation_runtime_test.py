"""Offline runtime bindings; no SSH, credentials, services or production paths.

Native filesystem coverage is opt-in by platform/root availability and confined
to a private temporary directory. This is not VPS or operational authorization.
"""
from contextlib import ExitStack, contextmanager
from dataclasses import replace
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import maintenance_fence as m
import maintenance_store as store
from maintenance_timers_test import Host
import operational_host as h
import operational_preparation as prep
import operational_preparation_runtime as runtime
from operational_readers import Readers
import operational_schedule as schedule
from operational_schedule_test import SyntheticWorld


class RuntimeFixture:
    def __init__(self):
        self.world = w = SyntheticWorld()
        self.timer = Host()
        self.scope = replace(w.f.scope, pins=replace(w.f.scope.pins,
                                                   timer_sha256=self.timer.approved))
        self.expired = False
        self.boundaries = []
        self.env = SimpleNamespace(manifest=w.f.fx.manifest, scope=self.scope,
            readers=w, scheduling=w.scheduling, lock=w.f.lock,
            runtime=SimpleNamespace(ROOT=Path('/explicit-offline-root')),
            boundary=self.boundary, proxy=w.f.fx.proxy, api=w.f.fx.api,
            evidence_bytes=lambda path: b'explicit-synthetic-legacy')
        self.env.clock, self.env.end = w.f.clock, 999
        self.env.loaded = schedule.Environment.loaded.__get__(self.env)
        self.env.static_panel = schedule.Environment.static_panel.__get__(self.env)
        self.env.proxy.loaded_config = w.f.fx.loaded
        self.runtime = runtime.Runtime(self.env)
        # Preserve ProductionRead's real capture/read methods, replacing transport only.
        self.runtime.production = self.timer.reader
        self.original = tuple(prep.OriginalTimer(n, pin, True)
                              for n, pin in self.timer.approved)

    def boundary(self):
        self.boundaries.append(self.env.lock.held())
        m.require(not self.expired, 'fixture-deadline')
        return True

    def busy(self, mode):
        # dispatch's postcommit bootstrap check is not a PREP gate. Populate the
        # shared observations here and let actual Runtime eligibility decide.
        with patch.object(self.world.scheduling.bootstrap, 'host_policy'):
            self.world.dispatch(mode)
        row = self.timer.rows[self.world.apps[0]]
        observed = self.world.state(self.world.apps[0])
        row.update({key: observed[key] for key in row if key in observed})


class OfflineTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target in ('builtins.open', 'os.open', 'subprocess.Popen', 'socket.socket'):
            stack.enter_context(patch(target, side_effect=AssertionError('offline: '+target)))
        stack.enter_context(patch.object(schedule.completion, 'LEGACY_SHA',
                                        m.sha(b'explicit-synthetic-legacy')))
        self.exists = stack.enter_context(patch('os.path.lexists', return_value=False))


class RuntimeTests(OfflineTests):
    def test_originally_inactive_timer_cannot_become_active_during_prep(self):
        f = RuntimeFixture()
        original = tuple(replace(s, active=False) if i == 0 else s
                         for i, s in enumerate(f.original))
        with self.assertRaisesRegex(m.Rejected, 'original-inactive-reactivated'):
            f.runtime.eligibility(original)

    def test_real_actor_checker_rejects_foreign_python_writer_with_idle_app_units(self):
        f = RuntimeFixture()
        w = f.world
        helper = h.Process(716, '1716',
            ('/usr/bin/python3', 'unattended-upgrade-shutdown'),
            '/usr/bin/python3', '0::/system.slice/unattended-upgrades.service')
        writer = h.Process(900, '1900',
            ('/usr/bin/python3', '/opt/clicaepede/kan133/backup.py', 'backup'),
            '/usr/bin/python3', '0::/system.slice/foreign.service')
        readers = object.__new__(Readers)
        readers.manifest = dict(f.env.manifest, shutdown_helper=dict(
            identity=dict(pid=helper.pid, boot_id=w.boot)))
        readers.boundary = f.boundary
        def check_helper(proc):
            m.require(proc == helper, 'fixture-helper-identity')
            return True
        readers.helper = check_helper
        w.scheduling.classifier.actors = readers.actors
        processes = w.processes() + (helper,)
        with patch.object(w, 'processes', side_effect=lambda: processes):
            self.assertTrue(f.runtime.eligibility(f.original))
            self.assertTrue(all(state.idle for state in f.runtime.capture().states))
            self.assertTrue(all(w.state(unit)['MainPID'] == '0' and
                                w.state(unit)['Job'] == '0' for unit in w.apps))
            processes += (writer,)
            with self.assertRaisesRegex(m.Rejected, '^actor-unclassified-application-writer$'):
                f.runtime.eligibility(f.original)

    def test_real_capture_strict_read_and_original_host_snapshot(self):
        f = RuntimeFixture()
        self.assertTrue(f.runtime.eligibility(None))
        self.assertTrue(f.runtime.eligibility(f.original))
        self.assertEqual(f.runtime.host_capture(), f.runtime.host_before)
        self.assertEqual(f.runtime.capture(), f.runtime.strict_read())
        self.assertTrue(f.world.source_reads)
        self.assertGreaterEqual(len(f.boundaries), 4)

    def test_pinned_running_and_queued_original_work_is_eligible_not_idle(self):
        for mode in ('app', 'queued'):
            with self.subTest(mode=mode):
                f = RuntimeFixture()
                f.busy(mode)
                self.assertFalse(f.runtime.capture().states[0].idle)
                self.assertTrue(f.runtime.eligibility(f.original))
                with self.assertRaises(m.Rejected):
                    f.runtime.strict_read()
                self.assertEqual(bool(f.world.actor_reads[-1][2]), mode == 'app')

    def test_nonoriginal_busy_unit_and_foreign_root_image_are_rejected(self):
        for mode in ('app', 'queued', 'foreign', 'updater', 'prune'):
            with self.subTest(mode=mode):
                f = RuntimeFixture()
                f.busy(mode)
                original = f.original
                if mode in ('app', 'queued'):
                    original = (replace(original[0], active=False),) + original[1:]
                    f.timer.set_active(m.TIMERS[0], False)
                reason = ('preparation-unattributed-work' if mode == 'queued' else
                          'restore-actor-contract' if mode == 'app' else
                          'restore-root-binary' if mode == 'foreign' else
                          'preparation-os-boundary' if mode == 'updater' else 'restore-root-command')
                with self.assertRaisesRegex(m.Rejected, reason):
                    f.runtime.eligibility(original)

    def test_sources_require_root_ownership_digest_directory_and_binary_pins(self):
        for kind in ('uid', 'digest', 'directory', 'binary'):
            with self.subTest(kind=kind):
                f = RuntimeFixture()
                w = f.world
                path = next(iter(w.f.fx.manifest['files']))
                if kind in ('uid', 'digest'):
                    item = w.f.fx.files[path]
                    w.f.fx.files[path] = replace(item, **(
                        {'uid': 1000} if kind == 'uid' else {'data': b'foreign'}))
                elif kind == 'directory':
                    f.runtime.directories = lambda _: ('foreign',)
                else:
                    path = next(iter(w.binaries))
                    w.binaries[path] = replace(w.binaries[path], sha256='0'*64)
                with self.assertRaisesRegex(m.Rejected, 'exclusion-'):
                    f.runtime.eligibility(f.original)

    def test_worker_config_off_is_semantic_even_with_matching_source_pin(self):
        for worker in ('billing_enabled', 'whatsapp_enabled'):
            f = RuntimeFixture()
            path = '/etc/clicaepede/kan135/config.json'
            raw = m.encode({
                'billing_enabled': worker == 'billing_enabled',
                'whatsapp_enabled': worker == 'whatsapp_enabled'})
            f.world.f.fx.files[path] = replace(f.world.f.fx.files[path], data=raw)
            f.env.manifest['files'][path]['sha256'] = m.sha(raw)
            with self.assertRaisesRegex(m.Rejected, 'exclusion-workers-enabled'):
                f.runtime.eligibility(f.original)

    def test_api_worker_gate_timer_whatsapp_and_worker_capture_fail_closed(self):
        f = RuntimeFixture()
        f.world.f.fx.enabled = True
        with self.assertRaisesRegex(m.Rejected, 'environment-panel-fixture'):
            f.runtime.eligibility(f.original)
        f = RuntimeFixture()
        f.world.f.fx.actions[0]['status'] = 'running'
        with self.assertRaisesRegex(m.Rejected, 'environment-panel-actions'):
            f.runtime.eligibility(f.original)
        for kind in ('timer', 'worker'):
            f = RuntimeFixture()
            if kind == 'timer':
                f.timer.set_active('kan135-whatsapp.timer', True)
            else:
                path = '/etc/clicaepede/kan135/config.json'
                f.timer.files[path] = replace(f.timer.files[path],
                                            data=b'{"whatsapp_enabled":true}')
            with self.assertRaises(m.Rejected):
                f.runtime.eligibility(f.original)

    def test_deadline_is_checked_on_entry_and_after_observation(self):
        for late in (False, True):
            f = RuntimeFixture()
            if late:
                idle = f.world.idle
                def expire():
                    frame = idle()
                    f.expired = True
                    return frame
                f.world.idle = expire
            else:
                f.expired = True
            with self.assertRaisesRegex(m.Rejected, 'fixture-deadline'):
                f.runtime.eligibility(f.original)

    def test_all_frame_unknown_queues_boot_shutdown_updates_and_apt_locks(self):
        changes = (
            dict(boot_id='foreign-boot'), dict(queued_shutdown=(('42', 'shutdown.target'),)),
            dict(scheduled_shutdown='shutdown'), dict(unclassified_updates=((99, '100'),)),
            dict(apt_locks=(('/var/lib/dpkg/lock', (99,)),)),
        )
        f = RuntimeFixture()
        frame = f.world.idle()
        for change in changes:
            with self.subTest(change=change):
                with patch.object(f.world, 'idle', return_value=replace(frame, **change)):
                    with self.assertRaisesRegex(m.Rejected, 'preparation-os-boundary'):
                        f.runtime.eligibility(f.original)
        for jobs, systemd in (
                (frame.unit_jobs, (('42', 'foreign.service'),)),
                (frame.unit_jobs + (('foreign.service', '42'),),
                 (('42', 'foreign.service'),)),
                (frame.unit_jobs[:-1], ()),
                (frame.unit_jobs + (frame.unit_jobs[-1],), ()),
                (tuple((u, '42' if u == 'kan135-billing.service' else j)
                       for u, j in frame.unit_jobs), (('42', 'kan135-billing.service'),))):
            with self.subTest(jobs=jobs, systemd=systemd):
                with patch.object(f.world, 'idle', return_value=replace(
                        frame, unit_jobs=jobs, systemd_jobs=systemd)):
                    with self.assertRaises(m.Rejected):
                        f.runtime.eligibility(f.original)

    def test_other_transactions_host_drift_pins_and_os_jobs_block(self):
        f = RuntimeFixture()
        paths = (m.GUARD, m.JOURNAL, h.EVO_GUARD, h.HOST_JOURNAL, h.RELEASE_JOURNAL,
                 f.env.runtime.ROOT/'managed', f.env.runtime.ROOT/'ownership.json',
                 f.env.runtime.ROOT/'lifecycle.json')
        for path in paths:
            with self.subTest(path=path):
                self.exists.side_effect = lambda observed: observed == path
                with self.assertRaisesRegex(m.Rejected, 'preparation-other-transaction'):
                    f.runtime.eligibility(f.original)
        self.exists.side_effect = None
        for field, value in (('Job', '42'), ('NeedDaemonReload', 'yes'),
                             ('ActiveState', 'active'), ('Result', 'exit-code')):
            f = RuntimeFixture()
            f.world.f.rows['apt-daily.service'][field] = value
            with self.assertRaisesRegex(m.Rejected, 'preparation-os-'):
                f.runtime.eligibility(f.original)
        f = RuntimeFixture()
        f.world.f.rows['cron.service']['ActiveState'] = 'inactive'
        with self.assertRaisesRegex(m.Rejected, 'preparation-host-original-drift'):
            f.runtime.host_capture()
        with self.assertRaisesRegex(m.Rejected, 'preparation-host-original-drift'):
            f.runtime.eligibility(f.original)
        for key in ('units', 'sources'):
            f = RuntimeFixture()
            observed = f.world.inventory()
            observed[key] = ()
            with patch.object(f.env.scheduling, 'inventory', return_value=observed):
                with self.assertRaisesRegex(m.Rejected, 'preparation-host-pins'):
                    f.runtime.eligibility(f.original)
                with self.assertRaisesRegex(m.Rejected, 'preparation-host-pins'):
                    f.runtime.host_capture()


class JournalTests(OfflineTests):
    def test_actual_cas_writer_rechecks_expiry_after_final_comparison(self):
        for replacing in (False, True):
            with self.subTest(replacing=replacing), ExitStack() as stack:
                f = RuntimeFixture()
                journal = runtime.RootJournal(f.runtime, lambda: f.original)
                before = m.Entry(b'{}', 'old', 0, 0, 0o600) if replacing else None
                reads = []
                def read_at(files, *args):
                    reads.append(True)
                    if len(reads) == 2:
                        f.world.f.now += 6
                    return before
                @contextmanager
                def parent(files, *args):
                    files._gate()
                    yield 7
                stack.enter_context(patch.object(runtime.PreparationFiles, '_parent', parent))
                stack.enter_context(patch.object(runtime.PreparationFiles, '_read_at', read_at))
                stack.enter_context(patch.object(store.sys, 'platform', 'linux'))
                stack.enter_context(patch('os.geteuid', return_value=0, create=True))
                stack.enter_context(patch.object(store, '_birth', return_value=1))
                for name, value in (('O_NOFOLLOW', 0x20000), ('O_CLOEXEC', 0x80000)):
                    if not hasattr(os, name):
                        stack.enter_context(patch('os.'+name, value, create=True))
                calls = {name: stack.enter_context(patch('os.'+name, create=True)) for name in
                         ('open', 'fchown', 'fchmod', 'write', 'fsync', 'close',
                          'link', 'replace', 'unlink')}
                calls['open'].return_value = 8
                calls['write'].side_effect = lambda fd, data: len(data)
                with self.assertRaises(m.Rejected):
                    journal.write(before, b'{"stage":1}')
                self.assertEqual(len(reads), 2)
                calls['link'].assert_not_called()
                calls['replace'].assert_not_called()
                self.assertFalse(journal._writing)
                self.assertIsNone(journal._current_gate)
                self.assertFalse(f.env.lock.held())

    def test_one_cas_authority_expires_binds_identity_and_cannot_escape(self):
        faults = ('expired-before', 'expired-after', 'lock-loss', 'reacquired',
                  'foreign-thread', 'manifest-drift', 'owner-drift', 'pin-drift',
                  'path-drift', 'clock-drift', 'nested')
        for fault in faults:
            with self.subTest(fault=fault):
                f = RuntimeFixture()
                journal = runtime.RootJournal(f.runtime, lambda: f.original)
                retained, published = [], []
                entry = m.Entry(b'{}', 'new', 0, 0, 0o600)
                class Files:
                    def __init__(self, gate):
                        self.gate = gate
                        retained.append(gate)
                        gate()
                    def write(self, *args):
                        if fault == 'nested':
                            journal.write(None, b'{}')
                        if fault == 'expired-before':
                            f.world.f.now += 6
                        elif fault == 'lock-loss':
                            f.world.f.lock_state.active = False
                        elif fault == 'reacquired':
                            f.env.lock._generation += 1
                        elif fault == 'manifest-drift':
                            f.env.manifest = dict(f.env.manifest, changed=True)
                        elif fault == 'owner-drift':
                            f.env.scope = replace(f.env.scope, owner='f'*32)
                        elif fault == 'pin-drift':
                            f.env.scope = replace(f.env.scope,
                                pins=replace(f.env.scope.pins, writer_scope_sha256='f'*64))
                        elif fault == 'clock-drift':
                            f.env.clock = lambda:f.world.f.now
                        if fault == 'path-drift':
                            with patch.object(prep, 'JOURNAL', '/foreign'):
                                self.gate()
                        if fault == 'foreign-thread':
                            with patch.object(runtime.threading, 'current_thread', return_value=object()):
                                self.gate()
                        self.gate()
                        published.append(True)
                        if fault == 'expired-after':
                            f.world.f.now += 6
                    def read(self, *args):
                        self.gate()
                        return entry
                with patch.object(runtime, 'PreparationFiles', Files):
                    with self.assertRaisesRegex(m.Rejected, 'cas-authority|journal-lock|reentrant'):
                        journal.write(None, b'{}')
                self.assertEqual(published, [True] if fault == 'expired-after' else [])
                self.assertFalse(journal._writing)
                self.assertIsNone(journal._current_gate)
                self.assertFalse(f.env.lock.held())
                with self.assertRaisesRegex(m.Rejected, 'cas-authority'):
                    retained[0]()

    def test_success_authority_is_invalidated_and_full_eligibility_runs_twice(self):
        f = RuntimeFixture()
        journal = runtime.RootJournal(f.runtime, lambda: f.original)
        entry = m.Entry(b'{}', 'new', 0, 0, 0o600)
        retained, checked = [], []
        original = f.runtime.eligibility
        def eligibility(value):
            checked.append(f.env.lock.held())
            return original(value)
        class Files:
            def __init__(self, gate):
                self.gate = gate
                retained.append(gate)
                gate()
            def write(self, *args):
                self.gate()
            def read(self, *args):
                self.gate()
                return entry
        with patch.object(runtime, 'PreparationFiles', Files), \
                patch.object(f.runtime, 'eligibility', side_effect=eligibility):
            self.assertEqual(journal.write(None, b'{}'), entry)
        self.assertEqual(checked, [False, True])
        self.assertFalse(journal._writing)
        with self.assertRaisesRegex(m.Rejected, 'cas-authority'):
            retained[0]()

    def test_boundary_expiration_is_rechecked_after_each_gate(self):
        f = RuntimeFixture()
        journal = runtime.RootJournal(f.runtime, lambda: f.original)
        original = f.env.boundary
        class Files:
            def __init__(self, gate):
                self.gate = gate
                def expire():
                    original()
                    f.world.f.now += 6
                    return True
                f.env.boundary = expire
                gate()
        with patch.object(runtime, 'PreparationFiles', Files):
            with self.assertRaisesRegex(m.Rejected, 'cas-expired'):
                journal.write(None, b'{}')
        self.assertFalse(journal._writing)
        self.assertFalse(f.env.lock.held())

    def test_lock_acquisition_race_rechecks_actual_eligibility_before_io(self):
        f = RuntimeFixture()
        journal = runtime.RootJournal(f.runtime, lambda: f.original)
        hit = f.world.f.hit
        def expire_at_lock(phase):
            hit(phase)
            if phase == 'lock':
                f.expired = True
        f.world.f.hit = expire_at_lock
        class Files:
            def __init__(self, gate):
                gate()
            def write(self, *args):
                raise AssertionError('journal I/O after deadline')
        with patch.object(runtime, 'PreparationFiles', Files):
            with self.assertRaisesRegex(m.Rejected, 'fixture-deadline'):
                journal.write(None, b'{}')
        self.assertFalse(f.env.lock.held())

    def test_actual_bound_gates_lock_scope_and_cas_confirmation(self):
        f = RuntimeFixture()
        journal = runtime.RootJournal(f.runtime, lambda: f.original)
        entry = m.Entry(b'{"stage":1}', 'revision-1', 0, 0, 0o600)
        events = []
        class Files:
            def __init__(self, gate):
                self.gate = gate
                self.gate()
            def write(self, path, expected, raw):
                self.gate()
                events.append((f.env.lock.held(), path, expected, raw))
            def read(self, path):
                self.gate()
                return entry
        with patch.object(runtime, 'PreparationFiles', Files):
            self.assertEqual(journal.write(None, entry.data), entry)
            self.assertEqual(events, [(True, str(prep.JOURNAL), None, entry.data)])
            self.assertFalse(f.env.lock.held())
            self.assertIn(True, f.boundaries)
            f.world.f.lock_state.active = True
            with self.assertRaisesRegex(m.Rejected, 'preparation-journal-outside-entry'):
                journal.write(None, entry.data)
            f.world.f.lock_state.active = False
            # Reference reads use only boundary, not PREP eligibility after host pause.
            f.world.f.fx.enabled = True
            self.assertEqual(journal.read(), entry)
            with self.assertRaisesRegex(m.Rejected, 'preparation-journal-lock'):
                journal._write_gate()

    def test_cas_conflict_unconfirmed_data_and_revision_aba_release_lock(self):
        for kind in ('cas', 'data', 'revision'):
            f = RuntimeFixture()
            journal = runtime.RootJournal(f.runtime, lambda: f.original)
            before = m.Entry(b'{"stage":0}', 'old', 0, 0, 0o600)
            raw = b'{"stage":1}'
            after = replace(before, data=raw, revision='new')
            if kind == 'data':
                after = replace(after, data=b'{}')
            if kind == 'revision':
                after = replace(after, revision=before.revision)
            with patch.object(runtime, 'PreparationFiles') as files:
                files.return_value.read.return_value = after
                if kind == 'cas':
                    files.return_value.write.side_effect = m.Rejected('store-cas-conflict')
                with self.assertRaisesRegex(m.Rejected, 'cas-conflict|write-unconfirmed'):
                    journal.write(before, raw)
            self.assertFalse(f.env.lock.held())


class PreparationFilesTests(unittest.TestCase):
    def files(self):
        return object.__new__(runtime.PreparationFiles)

    def test_fixed_path_and_private_regular_root_metadata(self):
        files = self.files()
        self.assertEqual(str(files._path(str(prep.JOURNAL))), str(prep.JOURNAL))
        with self.assertRaisesRegex(m.Rejected, 'preparation-journal-path'):
            files._path('/foreign/journal')
        good = dict(st_mode=stat.S_IFREG | 0o600, st_uid=0, st_gid=0,
                    st_nlink=1, st_size=2)
        files._metadata(SimpleNamespace(**good), prep.JOURNAL)
        for change in (dict(st_mode=stat.S_IFLNK | 0o600), dict(st_mode=stat.S_IFREG | 0o644),
                       dict(st_uid=1000), dict(st_gid=1000), dict(st_nlink=2),
                       dict(st_size=0), dict(st_size=m.LIMIT+1)):
            with self.subTest(change=change):
                with self.assertRaisesRegex(m.Rejected, 'preparation-private-journal'):
                    files._metadata(SimpleNamespace(**(good | change)), prep.JOURNAL)

    def test_parent_requires_0700_even_when_base_parent_is_trusted(self):
        @contextmanager
        def parent(*args):
            yield 7
        for mode in (0o700, 0o750, 0o755):
            with patch.object(store.Files, '_parent', parent), patch('os.fstat',
                    return_value=SimpleNamespace(st_mode=stat.S_IFDIR | mode)):
                if mode == 0o700:
                    with self.files()._parent(prep.JOURNAL) as fd:
                        self.assertEqual(fd, 7)
                else:
                    with self.assertRaisesRegex(m.Rejected, 'preparation-private-parent'):
                        with self.files()._parent(prep.JOURNAL):
                            self.fail('unsafe parent admitted')

    def test_read_symlink_open_failure_is_closed_with_nofollow(self):
        @contextmanager
        def parent(*args):
            yield 7
        files = self.files()
        with ExitStack() as stack:
            stack.enter_context(patch.object(files, '_parent', parent))
            for name, value in (('O_NOFOLLOW', 0x20000), ('O_CLOEXEC', 0x80000),
                                ('O_NONBLOCK', 0x800)):
                if not hasattr(os, name):
                    stack.enter_context(patch('os.'+name, value, create=True))
            opened = stack.enter_context(patch('os.open', side_effect=OSError(
                'synthetic ELOOP: symlink must never be followed')))
            with self.assertRaisesRegex(m.Rejected, '^store-unavailable-manual-reconcile$'):
                files.read(str(prep.JOURNAL))
            self.assertTrue(opened.call_args.args[1] & os.O_NOFOLLOW)
            self.assertEqual(opened.call_args.kwargs['dir_fd'], 7)

    def test_actual_write_0600_creation_replacement_and_both_cas_checks(self):
        @contextmanager
        def parent(*args):
            yield 7
        before = m.Entry(b'{}', 'old', 0, 0, 0o600)
        foreign = replace(before, revision='foreign')
        for expected, reads in ((None, [None, None]), (before, [before, before]),
                                (before, [foreign]), (before, [before, foreign])):
            with self.subTest(expected=expected, reads=reads), ExitStack() as stack:
                files = self.files()
                stack.enter_context(patch.object(files, '_parent', parent))
                stack.enter_context(patch.object(files, '_gate', return_value=None))
                stack.enter_context(patch.object(files, '_read_at', side_effect=reads))
                stack.enter_context(patch.object(store, '_birth', return_value=1))
                for name, value in (('O_NOFOLLOW', 0x20000), ('O_CLOEXEC', 0x80000)):
                    if not hasattr(os, name):
                        stack.enter_context(patch('os.'+name, value, create=True))
                calls = {name: stack.enter_context(patch('os.'+name, create=True)) for name in
                         ('open', 'fchown', 'fchmod', 'write', 'fsync', 'close',
                          'link', 'replace', 'unlink')}
                calls['open'].return_value = 8
                calls['write'].side_effect = lambda data_fd, data: len(data)
                if foreign in reads:
                    with self.assertRaisesRegex(m.Rejected, 'store-cas-conflict'):
                        files.write(str(prep.JOURNAL), expected, b'{"stage":1}')
                    calls['link'].assert_not_called()
                    calls['replace'].assert_not_called()
                    if len(reads) == 2:
                        calls['unlink'].assert_called_once()
                else:
                    files.write(str(prep.JOURNAL), expected, b'{"stage":1}')
                    self.assertEqual(calls['open'].call_args.args[2], 0o600)
                    self.assertTrue(calls['open'].call_args.args[1] & os.O_NOFOLLOW)
                    calls['fchmod'].assert_called_once_with(8, 0o600)
                    calls['fchown'].assert_called_once_with(8, 0, 0)
                    calls['link' if expected is None else 'replace'].assert_called_once()


@unittest.skipUnless(sys.platform == 'linux' and getattr(os, 'geteuid', lambda: -1)() == 0,
                     'native temporary CAS requires Linux/root; never uses VPS')
class NativeRootCASFilesTests(unittest.TestCase):
    def test_private_temp_create_replace_stale_cas_symlink_and_foreign_owner(self):
        # /tmp is deliberately rejected by the real ancestor policy (world writable).
        with tempfile.TemporaryDirectory(prefix='.kan162-test-', dir=Path.home()) as tmp:
            root = Path(tmp)
            root.chmod(0o700)
            target = root/'preparation.json'
            with patch.object(prep, 'JOURNAL', target):
                files = runtime.PreparationFiles(lambda: True)
                self.assertIsNone(files.read(str(target)))
                files.write(str(target), None, b'{"stage":0}')
                first = files.read(str(target))
                self.assertEqual((first.uid, first.gid, first.mode), (0, 0, 0o600))
                files.write(str(target), first, b'{"stage":1}')
                second = files.read(str(target))
                self.assertNotEqual(first.revision, second.revision)
                with self.assertRaisesRegex(m.Rejected, 'store-cas-conflict'):
                    files.write(str(target), first, b'{}')
                os.chown(target, 1000, 1000)
                with self.assertRaises(m.Rejected):
                    files.read(str(target))
                os.chown(target, 0, 0)
                target.unlink()
                target.symlink_to(root/'missing')
                with self.assertRaises(m.Rejected):
                    files.read(str(target))
                self.assertEqual(tuple(root.iterdir()), (target,))


if __name__ == '__main__':
    unittest.main()
