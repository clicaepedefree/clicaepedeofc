"""Portable fd mocks and opt-in Linux/root tests using ONLY a temporary root.

Native: KAN140_UNIT_FILES_NATIVE=true python3 -B \
    scripts/infra/kan140/maintenance_unit_files_test.py
No real /etc, systemctl, SSH, services, or host authentication evidence.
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

import maintenance_timers as timers
import maintenance_unit_files as m


UNIT = '/etc/systemd/system/' + m.UNITS[0]
DROP = UNIT + '.d/override.conf'
RAW = b'[Unit]\nDescription=fixture\n'


class Fds:
    """Descriptor snapshots remain on the old inode when a name is rebound."""

    def __init__(self):
        self.entries, self.handles, self.closed = {}, {}, []
        self.add('/', b'', stat.S_IFDIR | 0o755)
        for path, data, mode in ((UNIT, RAW, 0o644), (DROP, RAW, 0o644),
                                 (m.CONFIGS[0], b'{}', 0o600),
                                 (m.CONFIGS[1], b'{"whatsapp_enabled":false}', 0o600)):
            for parent in reversed(Path(path).parents):
                name = parent.as_posix()
                if name not in self.entries:
                    self.add(name, b'', stat.S_IFDIR | 0o755)
            self.add(path, data, stat.S_IFREG | mode)
        self.next_fd = 10

    def add(self, path, data, mode):
        info = SimpleNamespace(st_dev=1, st_ino=len(self.entries) + 1,
                               st_mode=mode, st_uid=0, st_gid=0, st_nlink=1,
                               st_size=len(data), st_mtime_ns=1, st_ctime_ns=2)
        self.entries[path] = SimpleNamespace(info=info, data=data)

    def path(self, name, dir_fd=None):
        if dir_fd is None:
            return name
        return self.handles[dir_fd].path.rstrip('/') + '/' + name

    def open(self, name, flags, dir_fd=None):
        path = self.path(name, dir_fd)
        entry = self.entries[path]
        # Model O_NOFOLLOW even where the host OS has no such flag.
        if stat.S_ISLNK(entry.info.st_mode):
            raise OSError('private symlink detail')
        self.next_fd += 1
        self.handles[self.next_fd] = SimpleNamespace(path=path, entry=entry, offset=0)
        return self.next_fd

    def fstat(self, fd):
        return SimpleNamespace(**vars(self.handles[fd].entry.info))

    def stat(self, name, *, dir_fd, follow_symlinks):
        assert follow_symlinks is False
        return SimpleNamespace(**vars(self.entries[self.path(name, dir_fd)].info))

    def read(self, fd, size):
        handle = self.handles[fd]
        data = handle.entry.data[handle.offset:handle.offset + size]
        handle.offset += len(data)
        return data

    def close(self, fd):
        self.closed.append(fd)


@contextmanager
def mocked():
    fs = Fds()
    with ExitStack() as stack:
        stack.enter_context(patch.object(m.sys, 'platform', 'linux'))
        for name in ('geteuid', 'getegid'):
            stack.enter_context(patch.object(m.os, name, return_value=0, create=True))
        for index, name in enumerate(('O_DIRECTORY', 'O_NOFOLLOW', 'O_CLOEXEC', 'O_NONBLOCK')):
            stack.enter_context(patch.object(m.os, name, 1 << (16 + index), create=True))
        stack.enter_context(patch.object(m.time, 'monotonic', return_value=0))
        for name in ('open', 'fstat', 'stat', 'read', 'close'):
            stack.enter_context(patch.object(m.os, name, side_effect=getattr(fs, name)))
        yield fs


class Portable(unittest.TestCase):
    def denied(self, path=UNIT, limit=m.MAX_FILE):
        with self.assertRaisesRegex(m.Rejected, '^unit-files-unavailable$') as error:
            m.UnitFiles()(path, limit)
        self.assertIsNone(error.exception.__cause__)
        self.assertTrue(error.exception.__suppress_context__)

    def test_constructor_has_no_io_or_path_override(self):
        with patch.object(m.os, 'open') as opened:
            self.assertTrue(callable(m.UnitFiles()))
            with self.assertRaises(TypeError):
                m.UnitFiles('/tmp')
            opened.assert_not_called()

    def test_units_configs_and_dropins_return_exact_trusted_file(self):
        for path, mode in ((UNIT, 0o600), (UNIT, 0o644),
                           (DROP, 0o600), (DROP, 0o644),
                           (m.CONFIGS[0], 0o600), (m.CONFIGS[1], 0o600)):
            with self.subTest(path=path), mocked() as fs:
                fs.entries[path].info.st_mode = stat.S_IFREG | mode
                result = m.UnitFiles()(path, m.MAX_FILE)
                self.assertIs(type(result), timers.TrustedFile)
                self.assertEqual(result, timers.TrustedFile(fs.entries[path].data, mode=mode))
                self.assertEqual(set(fs.closed), set(fs.handles))
                self.assertEqual(len(fs.closed), len(set(fs.closed)))
                leaf_opens = [c for c in m.os.open.call_args_list if c.args[0] == path.split('/')[-1]]
                self.assertEqual(len(leaf_opens), 2)
                for call in m.os.open.call_args_list:
                    flags = call.args[1]
                    self.assertTrue(flags & m.os.O_NOFOLLOW)
                    self.assertTrue(flags & m.os.O_CLOEXEC)
                    self.assertTrue(flags & m.os.O_NONBLOCK)
                    if call not in leaf_opens:
                        self.assertTrue(flags & m.os.O_DIRECTORY)
                self.assertTrue(all(c.args[1] <= 4096 for c in m.os.read.call_args_list))

    def test_fixed_allowlist_and_strict_limit_before_io(self):
        invalid = ('/tmp/x', '/usr/lib/systemd/system/' + m.UNITS[0],
                   UNIT + '/..', UNIT.replace('/etc/', '//etc/'),
                   UNIT + '.d/../x.conf', UNIT + '.d/.hidden.conf',
                   UNIT + '.d/a/b.conf', UNIT + '.d/a\\b.conf',
                   UNIT + '.d/' + 'a' * 97 + '.conf', UNIT + '.d/x.conf\n',
                   '/etc/systemd/system/ssh.service', UNIT + '.d/a.txt',
                   Path(UNIT), None, b'/etc/x')
        with mocked():
            for path in invalid:
                with self.subTest(path=path):
                    self.denied(path)
            for limit in (True, False, 0, -1, m.MAX_FILE + 1, 2.0, None):
                with self.subTest(limit=limit):
                    self.denied(limit=limit)
            m.os.open.assert_not_called()

    def test_linux_root_uid_and_gid_required_on_each_call(self):
        with mocked():
            for target, attr, value in ((m.sys, 'platform', 'win32'),
                                         (m.os, 'geteuid', 1000), (m.os, 'getegid', 1)):
                kwargs = {'new': value} if attr == 'platform' else {'return_value': value}
                with patch.object(target, attr, **kwargs):
                    self.denied()
            m.os.open.assert_not_called()

    def test_regular_single_link_root_exact_modes_and_size_required(self):
        changes = ({'st_uid': 1}, {'st_gid': 1}, {'st_nlink': 2},
                   {'st_mode': stat.S_IFIFO | 0o644},
                   {'st_mode': stat.S_IFDIR | 0o644},
                   {'st_mode': stat.S_IFLNK | 0o644},
                   {'st_mode': stat.S_IFREG | 0o640},
                   {'st_mode': stat.S_IFREG | 0o4644},
                   {'st_size': 0}, {'st_size': m.MAX_FILE + 1})
        for change in changes:
            with self.subTest(change=change), mocked() as fs:
                vars(fs.entries[UNIT].info).update(change)
                self.denied()
                m.os.read.assert_not_called()
                self.assertEqual(set(fs.closed), set(fs.handles))
        with mocked() as fs:
            fs.entries[m.CONFIGS[0]].info.st_mode = stat.S_IFREG | 0o644
            self.denied(m.CONFIGS[0])
        with mocked():
            self.denied(limit=len(RAW) - 1)
            m.os.read.assert_not_called()

    def test_only_exact_unit_modes_and_private_config_mode_are_allowed(self):
        for path in (UNIT, DROP, *m.CONFIGS):
            modes = (0o400, 0o604, 0o640, 0o660, 0o664, 0o666, 0o755,
                     0o4600, 0o4644, 0o2644, 0o1644)
            if path in m.CONFIGS:
                modes += (0o644,)
            for mode in modes:
                with self.subTest(path=path, mode=oct(mode)), mocked() as fs:
                    fs.entries[path].info.st_mode = stat.S_IFREG | mode
                    self.denied(path)
                    m.os.read.assert_not_called()

    def test_each_parent_including_root_is_authenticated(self):
        for parent in ('/', '/etc', '/etc/systemd', '/etc/systemd/system'):
            for change in ({'st_uid': 1}, {'st_gid': 1},
                           {'st_mode': stat.S_IFDIR | 0o775},
                           {'st_mode': stat.S_IFDIR | 0o757},
                           {'st_mode': stat.S_IFREG | 0o755},
                           {'st_mode': stat.S_IFLNK | 0o755}):
                with self.subTest(parent=parent, change=change), mocked() as fs:
                    vars(fs.entries[parent].info).update(change)
                    self.denied()
                    m.os.read.assert_not_called()
                    self.assertEqual(set(fs.closed), set(fs.handles))

    def test_content_growth_truncation_and_short_reads(self):
        for data in (b'', RAW[:-1], RAW + b'x', b'x' * (m.MAX_FILE + 1)):
            with self.subTest(length=len(data)), mocked() as fs:
                fs.entries[UNIT].data = data
                self.denied()
                self.assertLessEqual(sum(c.args[1] for c in m.os.read.call_args_list),
                                     m.MAX_FILE + 1 + 4096)
        with mocked() as fs:
            with patch.object(m.os, 'read', side_effect=lambda fd, size: fs.read(fd, 1)):
                self.assertEqual(m.UnitFiles()(UNIT, len(RAW)).data, RAW)

    def test_maximum_exact_size_and_requested_limit(self):
        with mocked() as fs:
            fs.entries[UNIT].data = b'x' * m.MAX_FILE
            fs.entries[UNIT].info.st_size = m.MAX_FILE
            self.assertEqual(len(m.UnitFiles()(UNIT, m.MAX_FILE).data), m.MAX_FILE)
        with mocked():
            self.assertEqual(m.UnitFiles()(UNIT, len(RAW)).data, RAW)

    def test_midread_metadata_parent_and_name_rebinding_drift(self):
        for field in ('st_ino', 'st_dev', 'st_size', 'st_mtime_ns', 'st_ctime_ns',
                      'st_uid', 'st_gid', 'st_mode', 'st_nlink', 'parent', 'leaf-name',
                      'parent-name'):
            with self.subTest(field=field), mocked() as fs:
                def read(fd, size):
                    raw = fs.read(fd, size)
                    if raw:
                        if field == 'parent':
                            fs.entries['/etc'].info.st_ctime_ns += 1
                        elif field in ('leaf-name', 'parent-name'):
                            name = UNIT if field == 'leaf-name' else '/etc'
                            old = fs.entries[name]
                            fs.add(name, old.data, old.info.st_mode)
                            fs.entries[name].info.st_ino = 999
                        else:
                            info = fs.entries[UNIT].info
                            setattr(info, field, getattr(info, field) + 1)
                    return raw
                with patch.object(m.os, 'read', side_effect=read):
                    self.denied()

    def test_independent_rebound_walk_checks_bytes_and_parent_identity(self):
        for change in ('bytes', 'leaf', 'parent', 'allowed-mode'):
            with self.subTest(change=change), mocked() as fs:
                roots = 0
                def opened(name, flags, **kwargs):
                    nonlocal roots
                    if name == '/':
                        roots += 1
                        if roots == 2:
                            if change == 'bytes':
                                fs.entries[UNIT].data = b'x' * len(RAW)
                            elif change == 'allowed-mode':
                                fs.entries[UNIT].info.st_mode = stat.S_IFREG | 0o600
                            else:
                                fs.entries[UNIT if change == 'leaf' else '/etc'].info.st_ino += 1
                    return fs.open(name, flags, **kwargs)
                with patch.object(m.os, 'open', side_effect=opened):
                    self.denied()

    def test_shared_absolute_budget_not_reset_by_reads_or_second_walk(self):
        with mocked() as fs:
            now = [0]
            def read(fd, size):
                now[0] += 1
                return fs.read(fd, 1)
            with patch.object(m.time, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(m.os, 'read', side_effect=read):
                self.denied()
                self.assertEqual(m.os.read.call_count, m._BUDGET)
            self.assertEqual(set(fs.closed), set(fs.handles))
        with mocked() as fs:
            now = [0]
            roots = 0
            def opened(name, flags, **kwargs):
                nonlocal roots
                if name == '/':
                    roots += 1
                    if roots == 2:
                        now[0] = m._BUDGET
                return fs.open(name, flags, **kwargs)
            with patch.object(m.time, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(m.os, 'open', side_effect=opened):
                self.denied()
            self.assertEqual(set(fs.closed), set(fs.handles))

    def test_static_errors_and_descriptor_cleanup_on_syscall_failure(self):
        for operation in ('open', 'fstat', 'stat', 'read', 'close'):
            with self.subTest(operation=operation), mocked() as fs:
                with patch.object(m.os, operation, side_effect=OSError('SECRET file contents')):
                    self.denied()
                if operation not in ('open', 'close'):
                    self.assertEqual(set(fs.closed), set(fs.handles))


NATIVE = (os.environ.get('KAN140_UNIT_FILES_NATIVE') == 'true'
          and sys.platform == 'linux' and os.geteuid() == os.getegid() == 0)


@unittest.skipUnless(NATIVE, 'requires KAN140_UNIT_FILES_NATIVE=true and Linux/root')
class Native(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kan140-unit-files-', dir='/')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        # Private test seam only: virtual /etc resolves entirely under this root.
        patcher = patch.object(m, '_ROOT', str(self.root))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.reader = m.UnitFiles()
        self.write(UNIT, RAW, 0o644)
        self.write(DROP, RAW, 0o644)
        for path in m.CONFIGS:
            self.write(path, b'{"whatsapp_enabled":false}', 0o600)

    def real(self, path):
        target = self.root / path.lstrip('/')
        self.assertTrue(target.is_relative_to(self.root))
        return target

    def write(self, path, raw, mode):
        target = self.real(path)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
        target.write_bytes(raw)
        target.chmod(mode)
        return target

    def denied(self, path=UNIT, limit=m.MAX_FILE):
        with self.assertRaisesRegex(m.Rejected, '^unit-files-unavailable$'):
            self.reader(path, limit)

    def test_real_units_dropins_configs_modes_and_duplicate_hardlinks(self):
        for path, mode in ((UNIT, 0o600), (UNIT, 0o644),
                           (DROP, 0o600), (DROP, 0o644),
                           (m.CONFIGS[0], 0o600), (m.CONFIGS[1], 0o600)):
            with self.subTest(path=path, mode=oct(mode)):
                target = self.real(path)
                target.chmod(mode)
                self.assertEqual(self.reader(path, m.MAX_FILE).mode, mode)
                target.chmod(0o640)
                self.denied(path)
                target.chmod(mode)
                alias = self.root / 'duplicate'
                os.link(target, alias)
                self.denied(path)
                alias.unlink()
                self.assertEqual(self.reader(path, m.MAX_FILE).data, target.read_bytes())

    def test_real_600_units_dropins_accepted_but_644_configs_rejected(self):
        for path in (UNIT, DROP):
            target = self.real(path)
            target.chmod(0o600)
            item = self.reader(path, m.MAX_FILE)
            self.assertEqual(item, timers.TrustedFile(RAW, mode=0o600))
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
            for mode in (0o640, 0o660, 0o664, 0o666):
                target.chmod(mode)
                self.denied(path)
        for path in m.CONFIGS:
            target = self.real(path)
            target.chmod(0o644)
            self.denied(path)
            target.chmod(0o600)
            self.assertEqual(self.reader(path, m.MAX_FILE).mode, 0o600)

    def test_real_symlink_leaf_parent_fifo_and_writable_parent(self):
        target = self.real(UNIT)
        target.unlink()
        target.symlink_to(self.real(DROP))
        self.denied()
        target.unlink()
        os.mkfifo(target, 0o644)
        self.denied()  # O_NONBLOCK must prevent a FIFO read-open from hanging.
        target.unlink()
        self.write(UNIT, RAW, 0o644)
        parent = target.parent
        moved = parent.with_name('saved-system')
        parent.rename(moved)
        parent.symlink_to(moved, target_is_directory=True)
        self.denied()
        parent.unlink()
        moved.rename(parent)
        parent.chmod(0o777)
        self.denied()
        parent.chmod(0o755)

    def test_real_owner_size_and_nonzero_bounds(self):
        target = self.real(UNIT)
        for uid, gid in ((1, 0), (0, 1)):
            os.chown(target, uid, gid)
            self.denied()
        os.chown(target, 0, 0)
        for data in (b'', b'x' * (m.MAX_FILE + 1)):
            target.write_bytes(data)
            self.denied()
        target.write_bytes(RAW)
        self.denied(limit=len(RAW) - 1)
        self.assertEqual(self.reader(UNIT, len(RAW)).data, RAW)

    def test_real_midread_drift_and_rebound_name(self):
        real_read, real_open = os.read, os.open
        target = self.real(UNIT)
        changed = False
        def read(fd, size):
            nonlocal changed
            raw = real_read(fd, size)
            if raw and not changed:
                changed = True
                target.write_bytes(b'x' * len(RAW))
            return raw
        with patch.object(m.os, 'read', side_effect=read):
            self.denied()
        roots = 0
        def opened(name, flags, **kwargs):
            nonlocal roots
            if name == str(self.root):
                roots += 1
                if roots == 2:
                    replacement = self.root / 'replacement'
                    replacement.write_bytes(target.read_bytes())
                    replacement.chmod(0o644)
                    replacement.replace(target)
            return real_open(name, flags, **kwargs)
        with patch.object(m.os, 'open', side_effect=opened):
            self.denied()

    def test_real_files_production_read_full_mock_systemctl_cycle_and_drift(self):
        from maintenance_timers_test import Host

        h = Host()  # All service observations/mutations are synthetic fixtures.
        for path, item in h.files.items():
            self.write(path, item.data, item.mode)
        h.rows[m.UNITS[0]]['DropInPaths'] = DROP
        h.reader = timers.ProductionRead(h.show, self.reader)
        # Fixture-only approval, NOT an operational TOFU/pin approval mechanism.
        approved = tuple((s.name, s.pin) for s in h.reader.read().states)
        adapter = timers.SystemdTimers(h.reader, h.command, approved, h.gate)
        original = adapter.snapshot()
        for state in original.states:
            adapter.quiesce(state)
        stopped = tuple(replace(s, active=False) for s in original.states)
        self.assertEqual(adapter.verify(stopped).states, stopped)
        for state in stopped:
            adapter.resume(state)
        self.assertEqual(adapter.verify(original.states), original)
        self.assertEqual(h.commands, [('stop', n) for n in timers.ALLOWED_TIMERS]
                         + [('start', n) for n in timers.ALLOWED_TIMERS])
        h.commands.clear()
        self.real(DROP).write_bytes(b'[Timer]\nAccuracySec=2\n')
        with self.assertRaises(timers.Rejected):
            adapter.quiesce(original.states[0])
        self.assertEqual(h.commands, [])


if __name__ == '__main__':
    unittest.main()
