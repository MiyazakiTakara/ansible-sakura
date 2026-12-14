"""Serialize controller lifecycle operations without blocking timer-triggered runs."""
import contextlib
import fcntl
import functools
import os
import stat


@contextlib.contextmanager
def lifecycle_lock(store):
    path = store.base / "lifecycle.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Unsafe controller lifecycle lock.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another Sakura schedule change or update is running.") from None
        yield
    finally:
        os.close(fd)


def serialized(func):
    """Acquire the lifecycle lock before acquiring the normal runner lock."""
    @functools.wraps(func)
    def wrapped(store, *args, **kwargs):
        with lifecycle_lock(store):
            return func(store, *args, **kwargs)
    return wrapped
