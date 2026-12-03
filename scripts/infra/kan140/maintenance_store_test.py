"""Portable mocks plus explicitly opted-in, isolated Linux/root filesystem tests.

Native: sudo env KAN140_MAINTENANCE_STORE_NATIVE=true python3 -B \
    scripts/infra/kan140/maintenance_store_test.py
No production paths, SSH, services, or installs. Mock tests are not host proof.
Opted-in native tests require real statx birthtime: unsupported filesystems FAIL.
"""

from contextlib import ExitStack, contextmanager
from dataclasses import replace
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import maintenance_store as ms


RAW = b'{"stage":"test"}'


def metadata(**changes):
    fields = dict(st_dev=1, st_ino=2, st_size=len(RAW), st_mtime_ns=3,
                  st_ctime_ns=4, st_mode=stat.S_IFREG | 0o644, st_uid=0,
                  st_gid=0, st_nlink=1)
    return SimpleNamespace(**(fields | changes))


class Portable(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(ms.sys, 'platform', 'linux'))
        self.stack.enter_context(patch.object(ms.os, 'geteuid', return_value=0, create=True))
        # Windows lacks these flags; all descriptor operations below are mocks.
        for name in ('O_NOFOLLOW', 'O_DIRECTORY', 'O_CLOEXEC', 'O_NONBLOCK'):
            if not hasattr(ms.os, name):
                self.stack.enter_context(patch.object(ms.os, name, 0, create=True))
        self.gate = Mock(return_value=True)
        self.store = ms.Files(self.gate)

    def mocked(self, name, **kwargs):
        return self.stack.enter_context(patch.object(ms.os, name, create=True, **kwargs))

    def read_mocks(self, info=None):
        self.mocked('open', return_value=10)
        self.mocked('close')
        self.mocked('fstat', return_value=info or metadata())
        self.mocked('read', side_effect=[RAW, b''])
        self.stack.enter_context(patch.object(ms, '_birth', return_value=99))

    def test_constructor_requires_callback_exact_true_and_linux_root(self):
        for value in (True, False, None, 1):
            with self.subTest(value=value), self.assertRaises(ms.Rejected):
                ms.Files(value)
        for value in (1, 'yes', object(), False, None):
            with self.subTest(result=value), self.assertRaises(ms.Rejected):
                ms.Files(lambda: value)
        with patch.object(ms.sys, 'platform', 'win32'), self.assertRaises(ms.Rejected):
            ms.Files(lambda: True)
        with patch.object(ms.os, 'geteuid', return_value=1000), self.assertRaises(ms.Rejected):
            ms.Files(lambda: True)

    def test_path_allowlist_precedes_io(self):
        opened = self.mocked('open')
        for path in ('/tmp/transaction.json', ms.GUARD + '/..', Path(ms.GUARD), None):
            with self.subTest(path=path), self.assertRaises(ms.Rejected):
                self.store.read(path)
        opened.assert_not_called()

    def test_callback_exception_details_are_not_exposed(self):
        self.gate.side_effect = ms.Rejected('sensitive external detail')
        with self.assertRaisesRegex(ms.Rejected, '^store-writer-fence-unavailable$'):
            self.store.read(ms.GUARD)

    def test_duplicate_json_and_bounds_rejected_before_mutation(self):
        opened = self.mocked('open')
        for raw in (b'', b' ' * (ms.LIMIT + 1), b'[]', b'{"a":1,"a":2}',
                    b'{"a":{"x":1,"x":2}}', b'{"n":NaN}', b'{', 'text'):
            with self.subTest(raw=str(raw)[:60]), self.assertRaises(ms.Rejected):
                self.store.write(ms.GUARD, None, raw)
        opened.assert_not_called()

    def test_read_captures_real_metadata_revision(self):
        self.read_mocks()
        item = self.store._read_at(1, PurePosixPath(ms.GUARD))
        self.assertEqual((item.data, item.uid, item.gid, item.mode), (RAW, 0, 0, 0o644))
        self.assertEqual(len(item.revision), 64)
        ms.os.read.assert_any_call(10, ms.LIMIT + 1)
        self.assertEqual(ms.os.close.call_count, 2)

    def test_read_rejects_metadata_and_symlink_types(self):
        for changes in (dict(st_uid=1), dict(st_gid=1), dict(st_nlink=2),
                        dict(st_mode=stat.S_IFLNK | 0o644),
                        dict(st_mode=stat.S_IFIFO | 0o644),
                        dict(st_mode=stat.S_IFREG | 0o600),
                        dict(st_mode=stat.S_IFREG | 0o4644),
                        dict(st_size=0), dict(st_size=ms.LIMIT + 1)):
            with self.subTest(changes=changes), patch.object(ms.os, 'open', return_value=10), \
                    patch.object(ms.os, 'close') as close, \
                    patch.object(ms.os, 'fstat', return_value=metadata(**changes)), \
                    self.assertRaises(ms.Rejected):
                self.store._read_at(1, PurePosixPath(ms.GUARD))
            close.assert_called_once_with(10)

    def test_read_missing_only_enoent_is_none(self):
        for error in (PermissionError('secret'), OSError('secret')):
            with patch.object(self.store, '_parent', side_effect=error), \
                    self.assertRaisesRegex(ms.Rejected, '^store-unavailable-manual-reconcile$'):
                self.store.read(ms.GUARD)
        with patch.object(ms.os, 'open', side_effect=FileNotFoundError):
            self.assertIsNone(self.store._read_at(1, PurePosixPath(ms.GUARD)))

    def test_read_rejects_midread_metadata_birth_or_binding_drift(self):
        self.read_mocks()
        for sequence in ([metadata(), metadata(st_ctime_ns=5)],
                         [metadata(), metadata(), metadata(st_ino=8)]):
            with patch.object(ms.os, 'fstat', side_effect=sequence), \
                    patch.object(ms.os, 'read', side_effect=[RAW, b'']), \
                    self.assertRaises(ms.Rejected):
                self.store._read_at(1, PurePosixPath(ms.GUARD))
        with patch.object(ms, '_birth', side_effect=[99, 100]), \
                patch.object(ms.os, 'read', side_effect=[RAW, b'']), self.assertRaises(ms.Rejected):
            self.store._read_at(1, PurePosixPath(ms.GUARD))

    def test_same_inode_same_bytes_new_birth_changes_revision(self):
        self.read_mocks()
        first = self.store._read_at(1, PurePosixPath(ms.GUARD))
        with patch.object(ms, '_birth', return_value=100), \
                patch.object(ms.os, 'read', side_effect=[RAW, b'']):
            second = self.store._read_at(1, PurePosixPath(ms.GUARD))
        self.assertNotEqual(first.revision, second.revision)

    def test_statx_missing_birth_or_identity_mismatch_fails_closed(self):
        self.mocked('fstat', return_value=metadata())
        self.mocked('major', return_value=0)
        self.mocked('minor', return_value=1)

        def statx(mask=0x901, ino=2, mode=stat.S_IFREG, sec=1):
            def invoke(fd, path, flags, requested, pointer):
                result = pointer._obj
                result.mask, result.ino, result.mode = mask, ino, mode
                result.dev_major, result.dev_minor = 0, 1
                result.btime.sec = sec
                return 0
            return invoke

        for kwargs in (dict(mask=0x101), dict(ino=3), dict(mode=stat.S_IFDIR), dict(sec=0)):
            with self.subTest(kwargs=kwargs), patch.object(ms, '_libc_statx', return_value=statx(**kwargs)), \
                    self.assertRaises(ms.Rejected):
                ms._birth(10)
        with patch.object(ms, '_libc_statx', return_value=statx()):
            self.assertEqual(ms._birth(10), 1_000_000_000)

    def test_untrusted_parents_and_private_mode_rejected(self):
        self.mocked('open', return_value=10)
        self.mocked('close')
        for info in (metadata(st_mode=stat.S_IFLNK | 0o755),
                     metadata(st_mode=stat.S_IFDIR | 0o777),
                     metadata(st_mode=stat.S_IFDIR | 0o755, st_uid=1),
                     metadata(st_mode=stat.S_IFDIR | 0o755, st_gid=1)):
            with patch.object(ms.os, 'fstat', return_value=info), self.assertRaises(ms.Rejected):
                with self.store._parent(PurePosixPath(ms.GUARD)):
                    self.fail('unsafe parent accepted')
        with patch.object(ms.os, 'fstat', return_value=metadata(st_mode=stat.S_IFDIR | 0o755)), \
                self.assertRaisesRegex(ms.Rejected, 'private-parent'):
            with self.store._parent(PurePosixPath(ms.JOURNAL)):
                self.fail('public journal parent accepted')

    def mutation_mocks(self, current=None):
        @contextmanager
        def parent(_):
            yield 20
        self.stack.enter_context(patch.object(self.store, '_parent', side_effect=parent))
        self.current = self.stack.enter_context(patch.object(self.store, '_read_at', return_value=current))
        self.stack.enter_context(patch.object(ms, '_birth', return_value=99))
        for name in ('open', 'close', 'fchown', 'fchmod', 'fsync', 'link', 'replace', 'unlink'):
            self.mocked(name, return_value=10 if name == 'open' else None)
        self.mocked('write', side_effect=lambda fd, raw: len(raw))

    def test_full_entry_cas_rejects_each_changed_field_without_mutation(self):
        item = ms.Entry(RAW, 'revision', 0, 0, 0o644)
        self.mutation_mocks(item)
        for changes in (dict(data=b'{}'), dict(revision='new'), dict(uid=1),
                        dict(gid=1), dict(mode=0o600), dict(uid=False)):
            with self.subTest(changes=changes), self.assertRaises(ms.Rejected):
                self.store.write(ms.GUARD, replace(item, **changes), RAW)
        ms.os.open.assert_not_called()
        ms.os.replace.assert_not_called()

    def test_creation_is_no_overwrite_and_racing_existing_is_preserved(self):
        self.mutation_mocks()
        ms.os.link.side_effect = FileExistsError
        with self.assertRaisesRegex(ms.Rejected, 'cas-conflict'):
            self.store.write(ms.GUARD, None, RAW)
        ms.os.replace.assert_not_called()
        ms.os.unlink.assert_called_once()
        self.assertTrue(ms.os.unlink.call_args.args[0].startswith('.kan140-maintenance-'))
        ms.os.fsync.assert_any_call(20)

    def test_final_drift_cleans_only_temp_and_never_publishes(self):
        self.mutation_mocks()
        self.current.side_effect = [None, ms.Entry(RAW, 'foreign', 0, 0, 0o644)]
        with self.assertRaisesRegex(ms.Rejected, 'cas-conflict'):
            self.store.write(ms.GUARD, None, RAW)
        ms.os.link.assert_not_called()
        ms.os.replace.assert_not_called()
        ms.os.unlink.assert_called_once()

    def test_create_and_replace_fsync_and_short_writes(self):
        self.mutation_mocks()
        ms.os.write.side_effect = lambda fd, raw: min(3, len(raw))
        self.store.write(ms.JOURNAL, None, RAW)
        ms.os.link.assert_called_once()
        ms.os.fchmod.assert_called_with(10, 0o600)
        self.assertGreater(ms.os.write.call_count, 1)
        self.assertEqual(ms.os.fsync.call_args_list[-1].args, (20,))
        item = ms.Entry(RAW, 'revision', 0, 0, 0o644)
        self.current.return_value = item
        ms.os.unlink.reset_mock()
        self.store.write(ms.GUARD, item, RAW)
        ms.os.replace.assert_called_once()
        ms.os.unlink.assert_not_called()
        ms.os.fchmod.assert_called_with(10, 0o644)

    def test_temp_collision_never_cleans_someone_elses_file(self):
        self.mutation_mocks()
        ms.os.open.side_effect = FileExistsError('secret')
        with self.assertRaises(ms.Rejected):
            self.store.write(ms.GUARD, None, RAW)
        ms.os.unlink.assert_not_called()

    def test_unavailable_birthtime_prevents_publication_and_cleans_temp(self):
        self.mutation_mocks()
        with patch.object(ms, '_birth', side_effect=ms.Rejected('store-birthtime-unavailable')), \
                self.assertRaisesRegex(ms.Rejected, 'birthtime-unavailable'):
            self.store.write(ms.GUARD, None, RAW)
        ms.os.link.assert_not_called()
        ms.os.replace.assert_not_called()
        ms.os.unlink.assert_called_once()
        ms.os.fsync.assert_any_call(20)

    def test_late_fence_loss_blocks_replace_and_delete(self):
        item = ms.Entry(RAW, 'revision', 0, 0, 0o644)
        self.mutation_mocks(item)

        def final_read(*_):
            if self.current.call_count == 2:
                self.gate.return_value = False
            return item

        self.current.side_effect = final_read
        with self.assertRaises(ms.Rejected):
            self.store.write(ms.GUARD, item, RAW)
        ms.os.replace.assert_not_called()
        ms.os.unlink.assert_called_once()  # Owned temporary only.
        self.gate.return_value = True
        ms.os.unlink.reset_mock()

        def delete_read(*_):
            self.gate.return_value = False
            return item

        self.current.side_effect = delete_read
        with self.assertRaises(ms.Rejected):
            self.store.delete(ms.GUARD, item)
        ms.os.unlink.assert_not_called()

    def test_directory_fsync_failure_is_uncertain_not_rollback(self):
        item = ms.Entry(RAW, 'revision', 0, 0, 0o644)
        self.mutation_mocks(item)
        ms.os.fsync.side_effect = [None, OSError('secret')]
        with self.assertRaisesRegex(ms.Rejected, '^store-unavailable-manual-reconcile$'):
            self.store.write(ms.GUARD, item, RAW)
        ms.os.replace.assert_called_once()
        ms.os.unlink.assert_not_called()

    def test_gate_loss_and_file_fsync_failure_clean_temp(self):
        self.mutation_mocks()
        self.gate.side_effect = [True, False]
        with self.assertRaises(ms.Rejected):
            self.store.write(ms.GUARD, None, RAW)
        ms.os.unlink.assert_called_once()
        ms.os.link.assert_not_called()
        self.gate.side_effect = None
        self.gate.return_value = True
        ms.os.unlink.reset_mock()
        ms.os.fsync.side_effect = [OSError('secret'), None]
        with self.assertRaisesRegex(ms.Rejected, '^store-unavailable-manual-reconcile$'):
            self.store.write(ms.GUARD, None, RAW)
        ms.os.unlink.assert_called_once()

    def test_delete_guard_only_full_entry_and_fresh_gate(self):
        item = ms.Entry(RAW, 'revision', 0, 0, 0o644)
        self.mutation_mocks(item)
        with self.assertRaises(ms.Rejected):
            self.store.delete(ms.JOURNAL, item)
        with self.assertRaises(ms.Rejected):
            self.store.delete(ms.GUARD, replace(item, revision='old'))
        self.gate.return_value = 1
        with self.assertRaises(ms.Rejected):
            self.store.delete(ms.GUARD, item)
        ms.os.unlink.assert_not_called()
        self.gate.return_value = True
        self.store.delete(ms.GUARD, item)
        ms.os.unlink.assert_called_once_with(PurePosixPath(ms.GUARD).name, dir_fd=20)
        ms.os.fsync.assert_called_once_with(20)


NATIVE = (os.environ.get('KAN140_MAINTENANCE_STORE_NATIVE') == 'true'
          and sys.platform == 'linux' and hasattr(os, 'geteuid') and os.geteuid() == 0)


@unittest.skipUnless(NATIVE, 'requires KAN140_MAINTENANCE_STORE_NATIVE=true and Linux/root')
class Native(unittest.TestCase):
    def setUp(self):
        # /tmp is intentionally NOT trusted. A temporary directory under / has
        # a root-owned non-writable ancestor chain without relaxing production.
        self.temp = tempfile.TemporaryDirectory(prefix='kan140-store-test-', dir='/')
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.private = self.base / 'private'
        self.private.mkdir(mode=0o700)
        self.guard = self.base / 'guard.json'
        self.journal = self.private / 'transaction.json'
        for key, value in (('GUARD', str(self.guard)), ('JOURNAL', str(self.journal))):
            patcher = patch.object(ms, key, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = ms.Files(lambda: True)

    def assert_no_temps(self):
        self.assertEqual(list(self.base.rglob('.kan140-maintenance-*.tmp')), [])

    def test_real_create_cas_recreate_and_guard_delete_journal_retention(self):
        for path, mode in ((self.guard, 0o644), (self.journal, 0o600)):
            self.assertIsNone(self.store.read(str(path)))
            self.store.write(str(path), None, RAW)
            first = self.store.read(str(path))  # Mandatory real statx, no skip.
            self.assertEqual((first.uid, first.gid, first.mode), (0, 0, mode))
            self.assertEqual(path.stat().st_nlink, 1)
            with self.assertRaises(ms.Rejected):
                self.store.write(str(path), None, b'{}')
            self.store.write(str(path), first, RAW)
            second = self.store.read(str(path))
            self.assertNotEqual(first.revision, second.revision)
            with self.assertRaises(ms.Rejected):
                self.store.write(str(path), first, b'{}')
            # Explicit fixture recreation, NOT production adapter deletion.
            path.unlink()
            self.store.write(str(path), None, RAW)
            self.assertNotEqual(second.revision, self.store.read(str(path)).revision)
            with self.assertRaises(ms.Rejected):
                self.store.write(str(path), second, b'{}')
        with self.assertRaises(ms.Rejected):
            self.store.delete(str(self.journal), self.store.read(str(self.journal)))
        self.store.delete(str(self.guard), self.store.read(str(self.guard)))
        self.assertFalse(self.guard.exists())
        self.assertTrue(self.journal.exists())
        self.assert_no_temps()

    def test_real_symlinks_modes_hardlinks_and_parent_trust(self):
        self.store.write(str(self.guard), None, RAW)
        self.guard.chmod(0o600)
        with self.assertRaises(ms.Rejected):
            self.store.read(str(self.guard))
        self.guard.chmod(0o644)
        alias = self.base / 'alias'
        os.link(self.guard, alias)
        with self.assertRaises(ms.Rejected):
            self.store.read(str(self.guard))
        alias.unlink()
        self.journal.symlink_to(self.guard)
        with self.assertRaises(ms.Rejected):
            self.store.read(str(self.journal))
        self.journal.unlink()
        self.private.chmod(0o755)
        with self.assertRaises(ms.Rejected):
            self.store.write(str(self.journal), None, RAW)
        self.private.chmod(0o700)
        self.private.rmdir()
        self.private.symlink_to(self.base, target_is_directory=True)
        with self.assertRaises(ms.Rejected):
            self.store.read(str(self.journal))
        self.private.unlink()
        with self.assertRaises(ms.Rejected):
            self.store.write(str(self.journal), None, RAW)
        self.assertFalse(self.private.exists())
        self.base.chmod(0o777)
        try:
            with self.assertRaises(ms.Rejected):
                self.store.read(str(self.guard))
        finally:
            self.base.chmod(0o700)
        self.assert_no_temps()

    def test_real_no_overwrite_race_and_failure_cleanup(self):
        real_link = os.link

        def race(src, dst, **kwargs):
            self.guard.write_bytes(b'{"foreign":true}')
            self.guard.chmod(0o644)
            return real_link(src, dst, **kwargs)

        with patch.object(ms.os, 'link', side_effect=race), self.assertRaises(ms.Rejected):
            self.store.write(str(self.guard), None, RAW)
        self.assertEqual(self.guard.read_bytes(), b'{"foreign":true}')
        self.assert_no_temps()
        before = self.store.read(str(self.guard))
        with patch.object(ms.os, 'replace', side_effect=OSError('injected')), \
                self.assertRaises(ms.Rejected):
            self.store.write(str(self.guard), before, RAW)
        self.assertEqual(self.store.read(str(self.guard)), before)
        self.assert_no_temps()

    def test_real_store_fence_arm_release_with_synthetic_contracts(self):
        # Only filesystem durability/Store-Fence compatibility is real here.
        # External policies, lock ownership, timers, probe and authorization
        # are explicitly synthetic; this is NOT evidence about any live host.
        import maintenance_fence as fence
        from maintenance_fence_test import Harness

        with patch.object(fence, 'GUARD', str(self.guard)), \
                patch.object(fence, 'JOURNAL', str(self.journal)):
            h = Harness()
            h.store = self.store
            h.fence = h.new()
            armed = h.fence.arm()
            self.assertEqual(h.fence.verify(), armed)
            self.assertTrue(all(not state.active for state in h.timers.states))
            self.assertEqual(self.store.read(str(self.guard)).data, fence.guard_bytes(h.owner))
            self.assertEqual(ms.decode(self.store.read(str(self.journal)).data)['stage'], 'armed')
            h.external.authorized = True
            h.fence.release(h.success())
            self.assertEqual(h.timers.states, h.original)
            self.assertIsNone(self.store.read(str(self.guard)))
            retained = self.store.read(str(self.journal))
            self.assertEqual(ms.decode(retained.data)['stage'], 'released')
            self.assertEqual(retained.mode, 0o600)
            self.assertNotEqual(retained.revision, armed.journal_revision)
            self.assertEqual([e for e in h.events if e.startswith('start:')],
                             ['start:' + s.name for s in h.original if s.active])
            self.assert_no_temps()


if __name__ == '__main__':
    unittest.main()
