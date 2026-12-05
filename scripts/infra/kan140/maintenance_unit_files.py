"""Fixed-allowlist Linux/root trusted_file_reader for maintenance_timers.

No CLI, mutation, path override API, cached trust, or I/O on import/construction.
Each call authenticates every parent and reads twice through independently
opened nonsymlink descriptor chains, checking metadata and name bindings.
Continuous external exclusion of root/parent writers is still required: these
observations are not atomic CAS and cannot defend against adversarial root.

One absolute monotonic budget covers both walks and all read iterations. It
only bounds progress BETWEEN syscalls. O_NONBLOCK does not bound regular-file
or NFS open/stat/read/close latency. Production callers MUST additionally use
outer process supervision for an absolute wall deadline; a thread timeout is
insufficient. This callable alone does not provide that wall-time guarantee.
"""

from contextlib import ExitStack
import os
import re
import stat
import sys
import time

from maintenance_fence import Rejected, require
from maintenance_timers import CONFIGS, MAX_FILE, UNITS, TrustedFile


_ROOT = '/'
_UNIT_ROOT = '/etc/systemd/system/'
_BUDGET = 5


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _mode(path):
    require(type(path) is str, 'unit-files-path')
    if path in CONFIGS:
        return (0o600,)
    for unit in UNITS:
        fragment = _UNIT_ROOT + unit
        if path == fragment or re.fullmatch(
                re.escape(fragment + '.d/') + r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}\.conf',
                path):
            return (0o600, 0o644)
    raise Rejected('unit-files-path')


def _check(deadline):
    require(time.monotonic() < deadline, 'unit-files-budget')


def _observe(path, modes, limit, deadline):
    def call(fn, *args, **kwargs):
        _check(deadline)
        result = fn(*args, **kwargs)
        _check(deadline)
        return result

    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    parts = path.split('/')[1:]
    require(0 < len(parts) <= 16 and all(p not in ('', '.', '..') for p in parts),
            'unit-files-path')
    with ExitStack() as stack:
        def opened(name, directory=False, **kwargs):
            # Register cleanup before checking time after a potentially slow open.
            _check(deadline)
            fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), **kwargs)
            stack.callback(os.close, fd)
            _check(deadline)
            return fd

        fd = opened(_ROOT, directory=True)
        parents = []
        for name in parts:
            info = call(os.fstat, fd)
            require(stat.S_ISDIR(info.st_mode) and info.st_uid == info.st_gid == 0
                    and not info.st_mode & 0o022, 'unit-files-parent')
            parents.append((fd, info))
            fd = opened(name, directory=len(parents) < len(parts), dir_fd=fd)
        before = call(os.fstat, fd)
        actual_mode = stat.S_IMODE(before.st_mode)
        require(stat.S_ISREG(before.st_mode) and before.st_uid == before.st_gid == 0
                and before.st_nlink == 1 and actual_mode in modes
                and 0 < before.st_size <= limit, 'unit-files-metadata')
        chunks, remaining = [], limit + 1
        while remaining:
            chunk = call(os.read, fd, min(4096, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b''.join(chunks)
        require(len(raw) == before.st_size and len(raw) <= limit
                and _identity(before) == _identity(call(os.fstat, fd)),
                'unit-files-drift')
        # Verify every retained parent and each name, not just the opened inode.
        for index, (parent, info) in enumerate(parents):
            require(_identity(info) == _identity(call(os.fstat, parent)),
                    'unit-files-drift')
            expected = parents[index + 1][1] if index + 1 < len(parents) else before
            bound = call(os.stat, parts[index], dir_fd=parent, follow_symlinks=False)
            require(_identity(bound) == _identity(expected), 'unit-files-drift')
        return (raw, _identity(before), tuple(_identity(info) for _, info in parents),
                actual_mode)


class UnitFiles:
    """Callable (path, limit) -> TrustedFile; no configurable filesystem roots.

    ProductionRead enforces the <=8 sorted unique drop-ins per unit/read. This
    stateless callback authenticates only their fixed per-unit path grammar.
    Units/drop-ins must be exactly 0600 or 0644; configs exactly 0600. The
    authenticated actual mode is preserved for the caller's inventory pins.
    """

    def __call__(self, path, limit):
        try:
            require(sys.platform == 'linux' and os.geteuid() == 0
                    and os.getegid() == 0, 'unit-files-linux-root')
            require(type(limit) is int and 0 < limit <= MAX_FILE, 'unit-files-limit')
            modes = _mode(path)
            deadline = time.monotonic() + _BUDGET
            first = _observe(path, modes, limit, deadline)
            rebound = _observe(path, modes, limit, deadline)
            require(first == rebound, 'unit-files-drift')
            _check(deadline)
            return TrustedFile(first[0], uid=0, gid=0, mode=first[3])
        except Exception:
            raise Rejected('unit-files-unavailable') from None
