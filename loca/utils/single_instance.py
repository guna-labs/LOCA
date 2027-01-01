"""Single-instance process lock for LOCA using msvcrt exclusive locking.

msvcrt is confined strictly to this module across the codebase.
Built in Prompt 10.
"""

import msvcrt
import os
from pathlib import Path
from typing import TextIO


class SingleInstanceLock:
    """Holds a non-blocking exclusive OS file lock for the lifetime of one LOCA process.

    Because the OS kernel releases msvcrt locks automatically on process exit or crash,
    a leftover lock file from a dead process will not block the next start.
    """

    def __init__(self, lock_path: Path | None = None):
        if lock_path is None:
            root = Path(__file__).resolve().parent.parent.parent
            lock_path = root / "data" / "loca.lock"
        self.lock_path = Path(lock_path)
        self._file: TextIO | None = None
        self._acquired: bool = False

    @property
    def is_acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> bool:
        """Tries to acquire an exclusive lock without blocking. Returns False if another instance holds it."""
        if self._acquired:
            return True
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh: TextIO | None = None
        try:
            fh = open(self.lock_path, "a+", encoding="utf-8")
            fh.seek(0)
            content = fh.read(1)
            if not content:
                fh.write(" ")
                fh.flush()
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            fh.seek(0)
            fh.truncate()
            fh.write(f"{os.getpid()}\n")
            fh.flush()
            self._file = fh
            self._acquired = True
            return True
        except OSError:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            return False

    def release(self) -> None:
        """Unlocks and closes the lock file, removing it cleanly if possible."""
        fh = self._file
        self._file = None
        was_acquired = self._acquired
        self._acquired = False
        if fh is not None:
            if was_acquired:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            try:
                fh.close()
            except OSError:
                pass
        if was_acquired:
            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                pass

    def __enter__(self) -> "SingleInstanceLock":
        self.acquire()
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        self.release()
