"""The lock on this installation's files: shared by every Freehand that runs from them, exclusive for an automatic
update that replaces them. It is on the folder itself, whatever FREEHAND_HOME is, and needs no write access to it.
Imports nothing else of Freehand, whose files can be missing until use() returns."""
from __future__ import annotations

import errno
import os
import sys
from pathlib import Path

import freehand

try:
    import fcntl
except ImportError:                                  # pragma: no cover  (native Windows, where Freehand does not run)
    fcntl = None  # type: ignore[assignment]

LIMIT_S = 600                                        # an installer that takes longer hangs, and is stopped
_shared: int | None = None                           # open, and so locked, until this process ends or updates


def folder() -> Path | None:
    """Where an installer replaces files; None for a source checkout, which no installer touches."""
    package = Path(freehand.__file__).resolve()
    return package.parents[1] if "site-packages" in package.parts else None


def _open() -> int:
    path = folder()
    if path is None or fcntl is None:
        raise OSError(errno.ENOLCK, os.strerror(errno.ENOLCK))
    return os.open(path, os.O_RDONLY)


def use() -> None:
    """Keep automatic updates away while this process runs. During one, wait for it and then start over, because
    modules imported before the wait can be of the old version."""
    global _shared
    try:
        fd = _open()
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        print(f"Freehand is being updated; waiting for that to finish, at most {LIMIT_S // 60} minutes",
              file=sys.stderr, flush=True)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH)
        except KeyboardInterrupt:
            raise SystemExit(130) from None
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
    except OSError:                                  # a file system without locks
        os.close(fd)
        return
    _shared = fd


def replace() -> int:
    """The exclusive lock as a file descriptor, for the installer to inherit: it then lasts as long as the installer.
    BlockingIOError while another Freehand runs from these files, any other OSError when they cannot be locked. Gives
    up this process's own share either way."""
    global _shared
    if _shared is not None:
        os.close(_shared)
        _shared = None
    fd = _open()
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise
    return fd
