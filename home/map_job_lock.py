"""A two-lane host-wide lease, shared across workers and even databases.

The parent holds byte 0; its child holds byte 1 until its process exits. A new
parent verifies both bytes before claiming a job, so a surviving child cannot
overlap with another calculation if the original parent stops unexpectedly.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
import threading

from django.conf import settings


_local_guard = threading.Lock()


def lock_path():
    value = getattr(settings, "MAP_JOB_LOCK_PATH", "")
    if not value:
        if not settings.DEBUG:
            raise ValueError("MAP_JOB_LOCK_PATH must identify the shared host lock.")
        value = Path(tempfile.gettempdir()) / "envoyatlas-map-heavy.lock"
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("MAP_JOB_LOCK_PATH must be absolute.")
    return path


def _lock(stream, offset):
    stream.seek(offset)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.lockf(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB, 1, offset)
        return True
    except (BlockingIOError, OSError):
        return False


def _unlock(stream, offset):
    stream.seek(offset)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.lockf(stream.fileno(), fcntl.LOCK_UN, 1, offset)


@contextmanager
def host_lease(*, child=False):
    """Yield False immediately when another parent or orphan child owns it."""
    guard = child or _local_guard.acquire(blocking=False)
    if not guard:
        yield False
        return
    stream, held = None, []
    try:
        path = lock_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = path.open("a+b")
        if os.fstat(stream.fileno()).st_size < 2:
            stream.write(b"00")
            stream.flush()
        lane = 1 if child else 0
        if not _lock(stream, lane):
            yield False
            return
        held.append(lane)
        if not child:
            if not _lock(stream, 1):
                yield False
                return
            _unlock(stream, 1)
        yield True
    finally:
        if stream is not None:
            for lane in reversed(held):
                _unlock(stream, lane)
            stream.close()
        if not child:
            _local_guard.release()
