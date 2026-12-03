"""Fixed-path Linux/root implementation of maintenance_fence.Store; no CLI.

The supplied fence MUST freshly verify the caller's continuously held backup.lock
and exclusion of every external writer, including parent-directory writers. It
must return exactly True, not a cached boolean or a file-exists assertion. This
adapter cannot establish that operator contract, nor manufacture host evidence.
Replacement/deletion are check-then-mutate UNDER that exclusion, NOT OS atomic
CAS. Creation alone uses atomic no-overwrite link. Adversarial root is excluded.

Parents must preexist, be nonsymlink root:root directories without group/other
write access; the journal's immediate parent must be 0700. No mkdir, recovery,
retry, journal deletion, alternate-path API, network, or operations on import.
Missing statx/birthtime fails closed. Errors after publication/fsync may indicate
a completed mutation: manual reconciliation is required, never automatic retry.
"""

from contextlib import contextmanager
import ctypes
from functools import wraps
import os
from pathlib import PurePosixPath
import secrets
import stat
import sys

from maintenance_fence import Entry, GUARD, JOURNAL, LIMIT, Rejected, encode, require, sha
from native_routing import decode
from rollback_freshness import _Statx, _libc_statx


def _safe_errors(method):
    @wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except Rejected:
            raise
        except Exception:
            raise Rejected('store-unavailable-manual-reconcile') from None
    return call


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
            info.st_ctime_ns, info.st_mode, info.st_uid, info.st_gid, info.st_nlink)


def _birth(fd):
    """Reuse the existing Linux ABI helper, but require a regular-file identity."""
    before = os.fstat(fd)
    result = _Statx()
    status = _libc_statx()(fd, b'', 0x1000, 0x0fff, ctypes.byref(result))
    after = os.fstat(fd)
    require(status == 0 and result.mask & 0x0901 == 0x0901
            and 0 <= result.btime.nsec < 1_000_000_000 and result.btime.sec >= 0
            and result.btime.sec * 1_000_000_000 + result.btime.nsec > 0,
            'store-birthtime-unavailable')
    require(_identity(before) == _identity(after)
            and stat.S_ISREG(before.st_mode) and stat.S_ISREG(result.mode)
            and before.st_ino == result.ino
            and os.major(before.st_dev) == result.dev_major
            and os.minor(before.st_dev) == result.dev_minor, 'store-identity-drift')
    return result.btime.sec * 1_000_000_000 + result.btime.nsec


def _json(raw):
    require(type(raw) is bytes and 0 < len(raw) <= LIMIT, 'store-data-limit')
    try:
        decode(raw)
    except Exception:
        raise Rejected('store-invalid-json') from None


class Files:
    """Store adapter. fence is a trusted fresh callback, never a caller bool."""

    @_safe_errors
    def __init__(self, fence):
        require(callable(fence), 'store-fence-callback-required')
        self.fence = fence
        self._gate()

    def _gate(self):
        require(sys.platform == 'linux' and os.geteuid() == 0,
                'store-linux-root-required')
        try:
            held = self.fence()
        except Exception:
            raise Rejected('store-writer-fence-unavailable') from None
        require(held is True, 'store-writer-fence-required')

    def _path(self, path):
        require(type(path) is str and path in (GUARD, JOURNAL), 'store-path-denied')
        return PurePosixPath(path)

    @contextmanager
    def _parent(self, path):
        self._gate()
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open('/', flags)
        try:
            parts = path.parent.parts[1:]
            for index in range(len(parts) + 1):
                info = os.fstat(fd)
                require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                        and not info.st_mode & 0o022, 'store-unsafe-parent')
                if index == len(parts):
                    if str(path) == JOURNAL:
                        require(stat.S_IMODE(info.st_mode) == 0o700,
                                'store-private-parent-required')
                    yield fd
                    break
                child = os.open(parts[index], flags, dir_fd=fd)
                os.close(fd)
                fd = child
        finally:
            os.close(fd)

    def _metadata(self, info, path):
        require(stat.S_ISREG(info.st_mode) and info.st_uid == info.st_gid == 0
                and info.st_nlink == 1 and 0 < info.st_size <= LIMIT
                and stat.S_IMODE(info.st_mode) == (0o600 if str(path) == JOURNAL else 0o644),
                'store-unsafe-entry')

    def _read_at(self, parent, path):
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        try:
            fd = os.open(path.name, flags, dir_fd=parent)
        except FileNotFoundError:
            return None
        try:
            before = os.fstat(fd)
            self._metadata(before, path)
            birth = _birth(fd)
            chunks, remaining = [], LIMIT + 1
            while remaining:
                chunk = os.read(fd, remaining)
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b''.join(chunks)
            require(len(raw) == before.st_size and _identity(before) ==
                    _identity(os.fstat(fd)) and birth == _birth(fd), 'store-read-drift')
            # Check the name again, not just the potentially unlinked open file.
            rebound = os.open(path.name, flags, dir_fd=parent)
            try:
                require(_identity(before) == _identity(os.fstat(rebound))
                        and birth == _birth(rebound), 'store-read-drift')
            finally:
                os.close(rebound)
            _json(raw)
            revision = sha(encode([_identity(before), birth, sha(raw)]))
            return Entry(raw, revision, before.st_uid, before.st_gid,
                         stat.S_IMODE(before.st_mode))
        finally:
            os.close(fd)

    def _expected(self, expected, *, missing):
        if expected is None:
            require(missing, 'store-entry-required')
            return
        require(type(expected) is Entry and type(expected.data) is bytes
                and type(expected.revision) is str
                and all(type(v) is int for v in (expected.uid, expected.gid, expected.mode)),
                'store-entry-required')

    @_safe_errors
    def read(self, path):
        target = self._path(path)
        with self._parent(target) as parent:
            return self._read_at(parent, target)

    @_safe_errors
    def write(self, path, expected, data):
        target = self._path(path)
        self._expected(expected, missing=True)
        _json(data)
        with self._parent(target) as parent:
            require(self._read_at(parent, target) == expected, 'store-cas-conflict')
            name = '.kan140-maintenance-' + secrets.token_hex(16) + '.tmp'
            self._gate()
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
            owned = True
            try:
                try:
                    self._gate()
                    os.fchown(fd, 0, 0)
                    self._gate()
                    os.fchmod(fd, 0o600 if path == JOURNAL else 0o644)
                    offset = 0
                    while offset < len(data):
                        self._gate()
                        count = os.write(fd, data[offset:])
                        require(count > 0, 'store-short-write')
                        offset += count
                    os.fsync(fd)
                    # Refuse publication on filesystems without real birthtime.
                    _birth(fd)
                finally:
                    os.close(fd)
                self._gate()
                require(self._read_at(parent, target) == expected, 'store-cas-conflict')
                self._gate()
                if expected is None:
                    try:
                        os.link(name, target.name, src_dir_fd=parent,
                                dst_dir_fd=parent, follow_symlinks=False)
                    except FileExistsError:
                        raise Rejected('store-cas-conflict') from None
                else:
                    os.replace(name, target.name, src_dir_fd=parent, dst_dir_fd=parent)
                    owned = False
            finally:
                # Only our O_EXCL-created name; cleanup is permitted after gate loss.
                # The external contract excludes any rebinding of this private name.
                if owned:
                    os.unlink(name, dir_fd=parent)
                os.fsync(parent)

    @_safe_errors
    def delete(self, path, expected):
        target = self._path(path)
        require(path == GUARD, 'store-journal-delete-denied')
        self._expected(expected, missing=False)
        with self._parent(target) as parent:
            self._gate()
            require(self._read_at(parent, target) == expected, 'store-cas-conflict')
            self._gate()
            os.unlink(target.name, dir_fd=parent)
            os.fsync(parent)
