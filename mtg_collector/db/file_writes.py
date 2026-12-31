"""Writes to the files of one folder, as events (Linux inotify)."""

from __future__ import annotations

import ctypes
import os
import struct
from pathlib import Path

_IN_MODIFY = 0x00000002
_IN_Q_OVERFLOW = 0x00004000
_EVENT = struct.Struct("iIII")  # watch, mask, cookie, length of the name


class Writes:
    """Readable (`fileno`) once a file in `folder` has been written to since the
    last `seen`. A file need not exist yet, and reading one is not a write."""

    def __init__(self, folder: Path, names: set[str]):
        self.names = {os.fsencode(n) for n in names}
        libc = ctypes.CDLL(None, use_errno=True)
        self.fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if self.fd < 0 or libc.inotify_add_watch(self.fd, os.fsencode(folder), _IN_MODIFY) < 0:
            error = ctypes.get_errno()
            raise OSError(error, f"cannot watch {folder}: {os.strerror(error)}")

    def fileno(self) -> int:
        return self.fd

    def seen(self) -> bool:
        """Take every waiting event; whether any was to one of the names."""
        found = False
        while True:
            try:
                events = os.read(self.fd, 65536)
            except BlockingIOError:
                return found
            at = 0
            while at < len(events):
                _, mask, _, length = _EVENT.unpack_from(events, at)
                at += _EVENT.size
                name = events[at:at + length].rstrip(b"\0")
                at += length
                # Events lost to an overflow could have been any of them.
                found = found or name in self.names or bool(mask & _IN_Q_OVERFLOW)

    def close(self) -> None:
        os.close(self.fd)
