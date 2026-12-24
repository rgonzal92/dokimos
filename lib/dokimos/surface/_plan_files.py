"""Private storage for saved Test Plans: one JSON ledger and one Markdown copy for each plan."""

import fcntl
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterable, Iterator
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

    def _ledger_names(self) -> tuple[list[str], bool]:
        with os.scandir(self._fd) as entries:
            names = [entry.name for entry in islice(entries, 4096) if entry.name.endswith(_LEDGER)]
            return sorted(names), next(entries, None) is not None

    def ledgers(self) -> tuple[list[CoverageLedger], int, bool]:
        """Read a bounded set of owner-only ledgers and report any partial scan."""
        names, partial = self._ledger_names()
        ledgers = []
        unreadable = 0
        for name in names[:128]:
            try:
                ledgers.append(self.load(name.removesuffix(_LEDGER)))
            except SettingsError:
                unreadable += 1
        return ledgers, unreadable, partial or len(names) > 128

    def linking(self, runs: set[str], current: CoverageLedger) -> dict[str, CoverageLedger]:
        """The first readable plan for each run outside the current plan."""
        pending = runs.difference(current.run_ids)
        if not pending:
            return {}
        found: dict[str, CoverageLedger] = {}
        names, partial = self._ledger_names()
        for name in names:
            if name == current.plan_id + _LEDGER:
                continue
            try:
                ledger = self.load(name.removesuffix(_LEDGER))
            except SettingsError:
                continue
            for run in pending.intersection(ledger.run_ids):
                found[run] = ledger
                pending.remove(run)
            if not pending:
                break
        if pending and partial:
            raise SettingsError(
                "Could not verify all prior runs within 4096 entries. "
                "Move unrelated files out of .dokimos/plans/ and retry."
            )
        return found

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
            self._cleanup(claimed, failed=True)
            if isinstance(exc, FileExistsError):
                self.check_free(ledger.plan_id)
            raise

    def save(self, ledger: CoverageLedger, note: str) -> str:
        """Replace both files. Return where a note the user edited was kept, if there was one."""
        with self.saving(ledger, note) as kept:
            return kept

    @contextmanager
    def saving(
        self, ledger: CoverageLedger, note: str, *, committed: Callable[[BaseException], bool] | None = None
    ) -> Iterator[str]:
        """Keep recovery copies until the pair and any linked journal have been saved."""
        plan, name = ledger.plan_id + _LEDGER, ledger.plan_id + ".md"
        data, body = msgspec.json.format(msgspec.json.encode(ledger), indent=1), _sealed(note)
        if max(len(data), len(body)) > _LIMIT:
            raise SettingsError("This plan is too large to save. Split it into several plans.")
        previous = {plan: self.read(plan, private=True), name: self.read(name)}
        kept = ""
        if not _generated(previous[name] or b""):
            kept = f"{ledger.plan_id}-edited-{secrets.token_hex(4)}.md"
        temps: set[str] = set()
        backups: dict[str, str] = {}
        attempted: dict[str, str] = {}
        ready = False
        failed = True
        try:
            drafts = {plan: self._stage(plan, data, temps), name: self._stage(name, body, temps)}
            for path, old in previous.items():
                if old is not None:
                    backups[path] = self._stage(path, old, temps, kept if path == name else "")
            for path, draft in drafts.items():
                attempted[path] = draft
                os.rename(draft, path, src_dir_fd=self._fd, dst_dir_fd=self._fd)
                temps.remove(draft)
            os.fsync(self._fd)
            ready = True
            yield kept
        except BaseException as exc:
            if ready and committed and committed(exc):
                temps.discard(kept)
            else:
                self._restore(attempted, backups, temps)
            raise
        else:
            temps.discard(kept)
            failed = False
        finally:
            self._cleanup(temps, failed=failed)

    def _cleanup(self, paths: Iterable[str], *, failed: bool) -> None:
        for path in paths:
            try:
                os.unlink(path, dir_fd=self._fd)
            except OSError:
                if not failed:
                    raise

    def _restore(self, attempted: dict[str, str], backups: dict[str, str], temps: set[str]) -> None:
        temps.difference_update(backups.values())
        try:
            for path, draft in attempted.items():
                if draft in temps:
                    try:
                        os.stat(draft, dir_fd=self._fd, follow_symlinks=False)
                    except FileNotFoundError:
                        temps.remove(draft)
                    else:
                        continue
                if backup := backups.pop(path, None):
                    os.rename(backup, path, src_dir_fd=self._fd, dst_dir_fd=self._fd)
                else:
                    os.unlink(path, dir_fd=self._fd)
            if attempted:
                os.fsync(self._fd)
            temps.update(backups.values())
        except OSError as exc:
            raise SettingsError(
                "Dokimos could not restore the previous plan. Check both files and any hidden recovery "
                "copies in .dokimos/plans/ before retrying."
            ) from exc

    def _stage(self, name: str, data: bytes, temps: set[str], kept: str = "") -> str:
        draft = kept or f".{name}.{secrets.token_hex(4)}.tmp"
        fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self._fd)
        temps.add(draft)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        return draft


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
