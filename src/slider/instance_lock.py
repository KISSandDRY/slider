"""Cross-platform single-host exclusive file lock preventing duplicate Slider servers/backends."""

from __future__ import annotations

import contextlib
import logging
import os
from pathlib import Path
import sys
from typing import IO, Any

from .session_file import default_state_dir

logger = logging.getLogger(__name__)


def default_instance_lock_path() -> Path:
    """Return the path to the host-level exclusive instance lock file."""
    return default_state_dir() / "slider.lock"


_WIN32_LOCK_OFFSET = 1024


class SingleInstanceLock:
    """Non-blocking OS-enforced exclusive lock (``flock`` on POSIX, ``msvcrt.locking`` on Win32)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or default_instance_lock_path()
        self._fp: IO[bytes] | None = None
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    @property
    def is_held(self) -> bool:
        return self._acquired

    def holder_pid(self) -> int | None:
        """Read the PID recorded in the lock file, or None if unavailable."""
        if self._acquired:
            return os.getpid()
        try:
            with self.path.open("rb") as fh:
                raw = fh.read(32).split(b"\x00", 1)[0].decode("ascii", errors="ignore").strip()
            return int(raw) if raw.isdigit() else None
        except (OSError, ValueError):
            return None

    def acquire(self) -> bool:
        """Alias for :meth:`try_acquire`."""
        return self.try_acquire()

    def try_acquire(self) -> bool:
        """Attempt to acquire the exclusive lock without blocking; return True if acquired."""
        if self._acquired:
            return True
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR, 0o600)
            if sys.platform != "win32":
                with contextlib.suppress(OSError):
                    os.fchmod(fd, 0o600)
            fp = os.fdopen(fd, "r+b")
        except OSError as exc:
            logger.debug("Could not open instance lock %s: %s", self.path, exc)
            return False

        try:
            if sys.platform == "win32":
                import msvcrt

                # Lock at offset 1024 so the ASCII PID at bytes 0..31 remains readable on Windows.
                fp.seek(_WIN32_LOCK_OFFSET)
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            with contextlib.suppress(OSError):
                fp.close()
            return False

        with contextlib.suppress(OSError):
            fp.seek(0)
            if sys.platform != "win32":
                fp.truncate()
            pid_bytes = f"{os.getpid()}\n".encode("ascii")
            if sys.platform == "win32":
                pid_bytes = pid_bytes.ljust(32, b"\x00")
            fp.write(pid_bytes)
            fp.flush()
        self._fp = fp
        self._acquired = True
        return True

    def release(self) -> None:
        """Release the OS lock and close the underlying descriptor safely."""
        fp = self._fp
        self._fp = None
        was_acquired = self._acquired
        self._acquired = False
        if fp is None:
            return
        if was_acquired:
            with contextlib.suppress(OSError):
                if sys.platform == "win32":
                    import msvcrt

                    fp.seek(_WIN32_LOCK_OFFSET)
                    msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            fp.close()

    def __enter__(self) -> SingleInstanceLock:
        self.try_acquire()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.release()
