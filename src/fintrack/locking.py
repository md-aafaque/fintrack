"""One change at a time. The app, a command and the scheduled report can run at the same moment, and each of them reads
the data files, changes something and writes them back. Without a lock, the last one to write would undo what the others
did in between.
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import suppress
from pathlib import Path

from .config import Config
from .util import FileLockedError

WAIT_SECONDS = 30.0  # a change takes a second or two

if os.name == "nt":
    import msvcrt

    def _lock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class DataLock:
    """Use it in a `with` block, also a nested one. If the program ends inside, the system frees the lock."""

    def __init__(self, folder: Path):
        self._path = folder / ".lock"
        self._threads = threading.RLock()  # the lock on the file only works between programs
        self._depth = 0
        self._fd = -1

    def __enter__(self) -> None:
        self._threads.acquire()
        try:
            if self._depth == 0:
                self._fd = self._acquire()
            self._depth += 1
        except BaseException:
            self._threads.release()
            raise

    def __exit__(self, *_exc) -> None:
        self._depth -= 1
        if self._depth == 0:
            with suppress(OSError):
                _unlock(self._fd)
            os.close(self._fd)
        self._threads.release()

    def _acquire(self) -> int:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._path, os.O_RDWR | os.O_CREAT, 0o600)
        give_up = time.monotonic() + WAIT_SECONDS
        while True:
            try:
                _lock(fd)
                return fd
            except (BlockingIOError, PermissionError):  # another program has it
                if time.monotonic() > give_up:
                    os.close(fd)
                    raise FileLockedError("Another fintrack window or the scheduled report is changing your data "
                                          "right now. Try again in a moment.") from None
                time.sleep(0.05)
            except OSError:
                return fd  # some network drives have no locks; there it stays as it was without this one


_locks: dict[str, DataLock] = {}


def data_lock(cfg: Config) -> DataLock:
    """The lock for this project's data files. Hold it from reading a file until the changed one is written."""
    return _locks.setdefault(str(cfg.data_dir), DataLock(cfg.data_dir))
