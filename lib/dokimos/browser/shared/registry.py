"""One Shared Browser per project. A stale entry is never a reason to take over."""

import fcntl
import os
import re
import socket
import stat
import struct
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import msgspec

from dokimos.browser import auth
from dokimos.core.config import WorkspaceConfig
from dokimos.core.files import personal_storage

BUSY = "BUSY. Shared Browser in use. Wait for the current client or operation to finish."
BLOCKED = "LOCK_PRESENT. Shared owner or exit uncertain. Do not remove locks. Use /dokimos:setup."
MISMATCH = "Shared Browser settings or build changed. Request release via /dokimos:setup."
UNAVAILABLE = "Cannot verify native Linux. Use default mode."
WSL = "Shared Browser not available on WSL. Use default mode."
DISPLAY = "Shared Browser requires a display and headless=false. Check /dokimos:setup."
PROTOCOL = 1


def require_native(cfg: WorkspaceConfig, *, read_proc: Callable[[str], str] | None = None) -> None:
    if sys.platform != "linux" or not cfg.browser.shared:
        raise ValueError(UNAVAILABLE)
    if any(key in os.environ for key in ("WSL_INTEROP", "WSL_DISTRO_NAME", "WSLENV")):
        raise ValueError(WSL)
    read_text = read_proc or (lambda path: Path(path).read_text())
    try:
        kernel = read_text("/proc/sys/kernel/osrelease") + read_text("/proc/version")
        boot = read_text("/proc/cmdline")
        if re.search(r"microsoft|wsl", kernel + boot, re.I) or any(
            os.path.lexists(p) for p in ("/run/WSL", "/proc/sys/fs/binfmt_misc/WSLInterop", "/mnt/wslg")
        ):
            raise ValueError(WSL)
        roots = [s for s in boot.split() if s.startswith("root=")]
        if len(roots) != 1 or not re.fullmatch("root=(/dev/|UUID=|PARTUUID=|LABEL=).+", roots[0]):
            raise ValueError(UNAVAILABLE)
        os.close(os.pidfd_open(os.getpid()))
    except (OSError, AttributeError, UnicodeError) as exc:
        raise ValueError(UNAVAILABLE) from exc
    if cfg.browser.headless or not (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        raise ValueError(DISPLAY)


class Identity(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    project: str
    profile: str
    settings: str
    build: str
    protocol: int = PROTOCOL

    @classmethod
    def current(cls, cfg: WorkspaceConfig, build: str) -> "Identity":
        exe = cfg.browser.executable_path
        resolved = str(Path(exe).expanduser().resolve()) if exe else None
        digest = sha256(msgspec.json.encode((cfg.app, cfg.browser, resolved))).hexdigest()
        return cls(str(Path.cwd()), auth.profile_id(cfg), digest, build)


class Process(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    pid: int
    parent: int
    group: int
    start: int

    @classmethod
    def read(cls, pid: int) -> "Process":
        fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b") ", 1)[-1].split()
        if len(fields) < 20 or fields[0] == b"Z":
            raise ValueError(BLOCKED)
        return cls(pid, int(fields[1]), int(fields[2]), int(fields[19]))


class Record(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    identity: Identity
    owner: Process
    chrome: Process | None = None
    chrome_exit_observed: bool = False


def peer(sock: socket.socket, *, getuid: Callable[[], int] = os.getuid) -> int:
    pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != getuid() or pid <= 0:
        raise ValueError(BLOCKED)
    return int(pid)


def _file(path: Path, mode: int, fd: int | None = None) -> os.stat_result:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode != mode or info.st_nlink != 1:
        raise ValueError(BLOCKED)
    if fd is not None and not os.path.samestat(info, os.fstat(fd)):
        raise ValueError(BLOCKED)
    return info


class Registry:
    def __init__(self) -> None:
        self.root = personal_storage(create=True)
        self.project = str(Path.cwd())
        name = "shared-" + sha256(os.fsencode(self.project)).hexdigest()[:16]
        self.lock = self.root / (name + ".lock")
        self.record = self.root / (name + ".json")
        self.socket = self.root / (name + ".sock")
        self.owned: os.stat_result | None = None

    @contextmanager
    def gate(self) -> Iterator[int | None]:
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            _file(self.lock, stat.S_IFREG | 0o600, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
            else:
                self.check_start(fd)
                yield fd
        finally:
            # The bootstrapped owner inherits this open file description, including its lock.
            os.close(fd)

    def check_start(self, fd: int) -> None:
        _file(self.lock, stat.S_IFREG | 0o600, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.lexists(self.record) or os.path.lexists(self.socket):
            raise ValueError(BLOCKED)

    @contextmanager
    def address(self) -> Iterator[str]:
        fd = os.open(self.root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not os.path.samestat(os.fstat(fd), self.root.lstat()):
                raise ValueError(BLOCKED)
            yield f"/proc/self/fd/{fd}/{self.socket.name}"
        finally:
            os.close(fd)

    @contextmanager
    def listen(self) -> Iterator[socket.socket]:
        with socket.socket(socket.AF_UNIX) as sock, self.address() as address:
            mask = os.umask(0o177)
            try:
                sock.bind(address)
            finally:
                os.umask(mask)
            original = self.check_socket()
            try:
                sock.listen()
                sock.setblocking(False)
                yield sock
            finally:
                if not os.path.samestat(original, self.check_socket()):
                    raise ValueError(BLOCKED)
                self.socket.unlink()

    def check_socket(self) -> os.stat_result:
        return _file(self.socket, stat.S_IFSOCK | 0o600)

    def read(self) -> Record:
        fd = os.open(self.record, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            _file(self.record, stat.S_IFREG | 0o600, fd)
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError(BLOCKED)
        record = msgspec.json.decode(data, type=Record)
        if record.identity.project != self.project or record.chrome_exit_observed:
            raise ValueError(BLOCKED)
        return record

    def _check_owned(self) -> None:
        if not self.owned or not os.path.samestat(self.owned, _file(self.record, stat.S_IFREG | 0o600)):
            raise ValueError(BLOCKED)

    def _sync(self) -> None:
        fd = os.open(self.root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def publish(self, record: Record) -> None:
        with tempfile.NamedTemporaryFile(dir=self.root, delete_on_close=False) as stream:
            stream.write(msgspec.json.encode(record))
            stream.flush()
            os.fsync(stream.fileno())
            current = os.fstat(stream.fileno())
            if self.owned is None:
                os.link(stream.name, self.record)
            else:
                self._check_owned()
                os.replace(stream.name, self.record)
            self.owned = current
        self._sync()

    def forget(self) -> None:
        self._check_owned()
        self.record.unlink()
        self._sync()
