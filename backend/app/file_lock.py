"""A lock held across processes as well as threads: the API and agent workers (app/worker.py) share the data folder,
so two of them must not fetch into the same repository mirror (app/repos.py) or replace the same shared read-only copy
of the monolith (app/legacy.py) at once.

A lock file next to what it guards (`<path>.lock`) is locked with flock (fcntl) or, on Windows, msvcrt. The lock goes
with the process: one that dies holding it releases it. Within a process a thread lock comes first, as the OS lock is
per process on some systems."""

import os
import threading
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

_threads: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def _thread_lock(key: str) -> threading.Lock:
    with _guard:
        return _threads.setdefault(key, threading.Lock())


@contextmanager
def locked(path: Path):
    """Hold the lock for `path` (which need not exist) for the block."""
    lock_file = Path(f"{path}.lock")
    with _thread_lock(str(lock_file)):
        lock_file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)  # retries for 10 s, then raises
            try:
                yield
            finally:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                else:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)
