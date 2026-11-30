"""Which files are being written right now (media browser "쓰는 중" mark).

Primary: Linux inotify (ctypes, no extra package) on the folders the browsers have listed. A file is
"writing" from its first IN_MODIFY until IN_CLOSE_WRITE (or it is deleted / moved away), so a file that
is open for writing is known without polling and without reading /proc. The kernel does the work; the
event loop only wakes when something in a watched folder is written.

Fallback: inotify only sees writes made through this kernel, so a file growing on an NFS / SMB share
(written by another host) or one that was being written before its folder got watched and then stalls
is caught by its mtime instead (modified within the last MTIME_SEC). The browser re-lists the folder
every few seconds while a mark is shown, so both kinds clear on their own."""
import asyncio
import ctypes
import ctypes.util
import logging
import os
import struct
import threading
import time
from collections import OrderedDict
from pathlib import Path

log = logging.getLogger("growing")

IN_MODIFY = 0x002
IN_CLOSE_WRITE = 0x008
IN_MOVED_FROM = 0x040
IN_DELETE = 0x200
IN_DELETE_SELF = 0x400
IN_IGNORED = 0x8000
IN_ONLYDIR = 0x01000000
IN_NONBLOCK = 0o4000
IN_CLOEXEC = 0o2000000
MASK = IN_MODIFY | IN_CLOSE_WRITE | IN_MOVED_FROM | IN_DELETE | IN_DELETE_SELF | IN_ONLYDIR

MAX_WATCHES = 128   # folders; the least recently listed one is dropped first
STALE_SEC = 60      # open for writing but nothing written for this long: no longer shown as writing
MTIME_SEC = 10      # fallback: modified this recently = probably still being written
_EV = struct.Struct("iIII")


class Growing:
    def __init__(self, on_change):
        """on_change(dir_path: Path) is called (in the event loop) when a file in dir starts / stops being written."""
        self.on_change = on_change
        self.fd = -1
        self.dirs: OrderedDict[Path, int] = OrderedDict()   # dir -> wd
        self.since: dict[Path, float] = {}   # dir -> time.time() the watch began, for local file systems only
        self.wds: dict[int, Path] = {}
        self.active: dict[Path, float] = {}   # file -> last IN_MODIFY (monotonic)
        self._libc = None
        self.lock = threading.Lock()   # watch() / state() run in the listing worker thread, _read() in the loop

    def start(self):
        try:
            self._libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
            fd = self._libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
            if fd < 0:
                raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
            self.fd = fd
            asyncio.get_running_loop().add_reader(fd, self._read)
            log.info("inotify ready (write detection in the media browser)")
        except (OSError, AttributeError) as e:
            log.warning("inotify unavailable, mtime fallback only: %s", e)

    def stop(self):
        if self.fd >= 0:
            try:
                asyncio.get_running_loop().remove_reader(self.fd)
            except RuntimeError:
                pass
            os.close(self.fd)
            self.fd = -1

    def watch(self, d: Path):
        """Called on every listing of folder d (keeps it most recently used)."""
        if self.fd < 0:
            return
        with self.lock:
            self._watch(d)

    def _watch(self, d: Path):
        if d in self.dirs:
            self.dirs.move_to_end(d)
            return
        wd = self._libc.inotify_add_watch(self.fd, os.fsencode(str(d)), MASK)
        if wd < 0:
            log.debug("inotify_add_watch %s: %s", d, os.strerror(ctypes.get_errno()))
            return
        self.dirs[d] = wd
        self.wds[wd] = d
        if _local_fs(d):
            self.since[d] = time.time()
        while len(self.dirs) > MAX_WATCHES:
            old, owd = self.dirs.popitem(last=False)
            self._libc.inotify_rm_watch(self.fd, owd)
            self.wds.pop(owd, None)
            self.since.pop(old, None)
            for f in [f for f in self.active if f.parent == old]:
                self.active.pop(f, None)

    def _read(self):
        with self.lock:
            changed = self._drain()
        for d in changed:
            try:
                self.on_change(d)
            except Exception as e:  # never break the reader
                log.warning("growing on_change: %s", e)

    def _drain(self) -> set:
        changed = set()
        while True:
            try:
                buf = os.read(self.fd, 64 * 1024)
            except BlockingIOError:
                break
            except OSError as e:
                log.warning("inotify read: %s", e)
                break
            if not buf:
                break
            i = 0
            now = time.monotonic()
            while i + _EV.size <= len(buf):
                wd, mask, _cookie, ln = _EV.unpack_from(buf, i)
                name = buf[i + _EV.size:i + _EV.size + ln].rstrip(b"\0")
                i += _EV.size + ln
                d = self.wds.get(wd)
                if d is None:
                    continue
                if mask & (IN_IGNORED | IN_DELETE_SELF):
                    self.wds.pop(wd, None)
                    if self.dirs.get(d) == wd:
                        self.dirs.pop(d, None)
                        self.since.pop(d, None)
                    continue
                if not name or name.startswith(b"."):   # our own .part / .upload temp files
                    continue
                f = d / os.fsdecode(name)
                if mask & IN_MODIFY:
                    if f not in self.active:
                        changed.add(d)
                    self.active[f] = now
                elif mask & (IN_CLOSE_WRITE | IN_DELETE | IN_MOVED_FROM):
                    if self.active.pop(f, None) is not None:
                        changed.add(d)
        return changed

    def state(self, f: Path, mtime: float) -> str | None:
        """'open' = inotify saw it written and it is not closed yet, 'mtime' = modified in the last
        MTIME_SEC (other host / not watched yet), None = not being written."""
        with self.lock:
            t = self.active.get(f)
            if t is not None:
                if time.monotonic() - t < STALE_SEC:
                    return "open"
                self.active.pop(f, None)
            since = self.since.get(f.parent)
        if since is not None and mtime > since:   # watched local folder: inotify saw every write since then
            return None
        if time.time() - mtime < MTIME_SEC:
            return "mtime"
        return None


NETWORK_FS = ("nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "ceph", "glusterfs", "lustre", "afs")


def _local_fs(d: Path) -> bool:
    """False for a network file system (or FUSE), where writes by other hosts raise no inotify event."""
    best, fstype = "", ""
    try:
        with open("/proc/self/mountinfo") as f:
            for line in f:
                a, _, b = line.partition(" - ")
                mp = a.split()[4].replace("\\040", " ")
                s = str(d)
                if (s == mp or s.startswith(mp.rstrip("/") + "/")) and len(mp) >= len(best):
                    best, fstype = mp, b.split()[0]
    except (OSError, IndexError):
        return False
    return not (fstype in NETWORK_FS or fstype.startswith("fuse"))
