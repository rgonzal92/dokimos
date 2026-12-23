"""Private storage for saved Test Plans: one JSON ledger and one Markdown copy for each plan."""

import fcntl
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from itertools import islice
from pathlib import Path

import msgspec

from dokimos.core import SettingsError
from dokimos.core.files import safe_file
from dokimos.core.plan import CoverageLedger
from dokimos.core.report import ID

_LEDGER = ".plan.json"
_LIMIT = 8 * 1024 * 1024
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
_SEAL = re.compile(rb"<!-- dokimos sha256=([0-9a-f]{64}) -->\n\Z")


def plan_name(raw: str) -> str:
    """The plan behind a bare name or a direct path to either of its files."""
    parts = Path(raw).parts
    if len(parts) == 3 and parts[:2] == (".dokimos", "plans"):
        raw = parts[2].removesuffix(_LEDGER if parts[2].endswith(_LEDGER) else ".md")
    if not ID.fullmatch(raw):
        raise SettingsError("Use a plan name or a direct file path under .dokimos/plans/.")
    return raw


def _sealed(text: str) -> bytes:
    """End a generated note with its own digest, so a later save can tell it from one the user edited."""
    body = text.encode()
    return body + f"<!-- dokimos sha256={sha256(body).hexdigest()} -->\n".encode()


def _generated(data: bytes) -> bool:
    seal = _SEAL.search(data)
    return not data or bool(seal and sha256(data[: seal.start()]).hexdigest().encode() == seal[1])


def _open_dir(parent_fd: int | None, name: str, *, create: bool = False) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise SettingsError(f"Missing {name} directory.") from None
        os.mkdir(name, 0o700, dir_fd=parent_fd)
        fd = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise SettingsError(f"Unsafe or unavailable {name} directory.") from exc
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise SettingsError(f"Unsafe ownership, type or permissions on {name}.")
    return fd


class PlanFolder:
    """`.dokimos/plans`, held open so no link can redirect a read or a write."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def recent(self) -> list[str]:
        """The names of the Markdown plans, newest first."""
        entries: list[tuple[int, str]] = []
        for name in os.listdir(self._fd):
            if not name.endswith(".md"):
                continue
            try:
                info = os.stat(name, dir_fd=self._fd, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and safe_file(info, private=False):
                entries.append((info.st_mtime_ns, name))
        return [name for _, name in sorted(entries, reverse=True)]

    def read(self, name: str, *, private: bool = False) -> bytes | None:
        """A bounded file that belongs to the user alone, or None when it does not exist."""
        try:
            fd = os.open(name, _READ, dir_fd=self._fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise SettingsError("Plan path is linked or unreadable.") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not safe_file(info, private=private, limit=_LIMIT):
                raise SettingsError("Expected an owner-only regular file under .dokimos/plans/ (chmod 600).")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                return stream.read(_LIMIT)
        finally:
            os.close(fd)

    def load(self, name: str) -> CoverageLedger:
        data = self.read(name + _LEDGER, private=True)
        if data is None:
            if self.read(name + ".md") is None:
                raise SettingsError("No saved plan has that name. List plans with the plans command.")
            raise SettingsError(
                "This plan has no Coverage Ledger. "
                f"Run it from its text with /dokimos:run .dokimos/plans/{name}.md, or seed a new plan."
            )
        try:
            ledger = msgspec.json.decode(data, type=CoverageLedger)
        except msgspec.MsgspecError:
            raise SettingsError(
                "This Coverage Ledger is damaged or from a newer Dokimos. Keep the file and seed a new plan."
            ) from None
        return msgspec.structs.replace(ledger, plan_id=name)

    def ledgers(self) -> tuple[list[CoverageLedger], int, bool]:
        """Read a bounded set of owner-only ledgers and report any partial scan."""
        with os.scandir(self._fd) as entries:
            names = [entry.name for entry in islice(entries, 4096) if entry.name.endswith(_LEDGER)]
            partial = next(entries, None) is not None
        ledgers = []
        unreadable = 0
        for name in sorted(names)[:128]:
            try:
                ledgers.append(self.load(name.removesuffix(_LEDGER)))
            except SettingsError:
                unreadable += 1
        return ledgers, unreadable, partial or len(names) > 128

    def linking(self, run: str) -> CoverageLedger | None:
        """The plan that started this run, if a readable one here did."""
        for name in sorted(os.listdir(self._fd)):
            if name.endswith(_LEDGER):
                try:
                    ledger = self.load(name.removesuffix(_LEDGER))
                except SettingsError:
                    continue
                if run in ledger.run_ids:
                    return ledger
        return None

    def check_free(self, name: str) -> None:
        for path in (name + _LEDGER, name + ".md"):
            try:
                os.stat(path, dir_fd=self._fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise SettingsError("That plan name is in use. Choose a fresh --name. Nothing was changed.")

    def create(self, ledger: CoverageLedger, note: str) -> None:
        """Claim both names before writing, so a plan that already exists is never replaced."""
        claimed = []
        try:
            for path in (ledger.plan_id + _LEDGER, ledger.plan_id + ".md"):
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                os.close(os.open(path, flags, 0o600, dir_fd=self._fd))
                claimed.append(path)
            self.save(ledger, note)
        except BaseException as exc:
            for path in claimed:
                os.unlink(path, dir_fd=self._fd)
            if isinstance(exc, FileExistsError):
                self.check_free(ledger.plan_id)
            raise

    def save(self, ledger: CoverageLedger, note: str) -> str:
        """Replace both files. Return where a note the user edited was kept, if there was one."""
        name, kept = ledger.plan_id + ".md", ""
        data, body = msgspec.json.format(msgspec.json.encode(ledger), indent=1), _sealed(note)
        if max(len(data), len(body)) > _LIMIT:
            raise SettingsError("This plan is too large to save. Split it into several plans.")
        if not _generated(self.read(name) or b""):
            kept = f"{ledger.plan_id}-edited-{secrets.token_hex(4)}.md"
            os.rename(name, kept, src_dir_fd=self._fd, dst_dir_fd=self._fd)
        self._replace(ledger.plan_id + _LEDGER, data)
        self._replace(name, body)
        return kept

    def snapshot(self, name: str) -> dict[str, bytes | None]:
        """Both files of a plan, and the name alone of each edited note already kept beside them."""
        kept = {path: None for path in os.listdir(self._fd) if path.startswith(name + "-edited-")}
        both = {path: self.read(path) for path in (name + _LEDGER, name + ".md")}
        return kept | {path: data for path, data in both.items() if data is not None}

    def restore(self, name: str, before: dict[str, bytes | None]) -> None:
        """Put both files back, and drop the copy of an edited note that a failed save just made."""
        for path, data in before.items():
            if data is not None:
                self._replace(path, data)
        copy = re.compile(re.escape(name) + r"-edited-[0-9a-f]{8}\.md")
        for path in os.listdir(self._fd):
            if path not in before and copy.fullmatch(path) and self.read(path) == before.get(name + ".md"):
                os.unlink(path, dir_fd=self._fd)

    def _replace(self, name: str, data: bytes) -> None:
        """Write a whole new file beside the old one, then swap them."""
        draft = f".{name}.{secrets.token_hex(4)}.tmp"
        fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self._fd)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(fd)
            os.rename(draft, name, src_dir_fd=self._fd, dst_dir_fd=self._fd)
        except BaseException:
            os.unlink(draft, dir_fd=self._fd)
            raise
        os.fsync(self._fd)


@contextmanager
def plan_folder(*, create: bool = False, write: bool = False) -> Iterator[PlanFolder]:
    """Open the folder. A writer holds its lock from the first read to the last write."""
    dot_fd = _open_dir(None, ".dokimos")
    try:
        fd = _open_dir(dot_fd, "plans", create=create)
    finally:
        os.close(dot_fd)
    try:
        if write:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SettingsError("Another command is saving a plan. Retry when it ends.") from None
        yield PlanFolder(fd)
    finally:
        os.close(fd)
