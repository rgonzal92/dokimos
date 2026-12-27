"""Crash-safe private storage for saved Test Plans: one JSON ledger and one Markdown copy for each plan."""

import fcntl
import os
import re
import secrets
import stat
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from itertools import islice
from pathlib import Path

import msgspec

from dokimos.core import SettingsError
from dokimos.core.files import safe_file
from dokimos.core.plan import BatchSelection, CoverageLedger, render_markdown
from dokimos.core.report import ID

_STAGING = ".dokimos-staging"
_SCRATCH = _STAGING + ".tmp"
_PENDING = ".dokimos-save"
_DAMAGED = "Cannot recover the interrupted plan save. Keep the files in .dokimos/plans/ for inspection."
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


def _open_dir(parent_fd: int | None, path: Path, *, create: bool = False) -> int:
    name = path.name
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(path, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        if not create:
            raise MissingPlanFolder(f"Missing {name} directory.") from None
        os.mkdir(path, 0o700, dir_fd=parent_fd)
        fd = os.open(path, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise SettingsError(f"Unsafe or unavailable {name} directory.") from exc
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        os.close(fd)
        raise SettingsError(f"Unsafe ownership, type or permissions on {name}.")
    return fd


class MissingPlanFolder(SettingsError):
    """The workspace has no saved plans yet."""


class RecoveryNeeded(SettingsError):
    """A read-only command found an unfinished save."""


def _digest(data: bytes | None) -> str:
    return sha256(data).hexdigest() if data else ""


class _Save(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    name: str
    token: str
    before: str
    after: str
    body: str
    original_body: str

    def __post_init__(self) -> None:
        if not self.after or not self.body:
            raise ValueError(_DAMAGED)
        for digest in (self.after, self.body, self.before, self.original_body):
            if digest and not re.fullmatch("[0-9a-f]{64}", digest):
                raise ValueError(_DAMAGED)
        if not ID.fullmatch(self.name) or not re.fullmatch("[a-f0-9]{16}", self.token):
            raise ValueError(_DAMAGED)

    @property
    def plan(self) -> str:
        return self.name + _LEDGER

    @property
    def note(self) -> str:
        return self.name + ".md"

    @property
    def draft(self) -> str:
        return f".{self.token}.ledger"

    @property
    def markdown(self) -> str:
        return f".{self.token}.note"

    @property
    def backup(self) -> str:
        return f".{self.token}.backup"

    @property
    def original(self) -> str:
        return f".{self.token}.previous"

    def edited(self, token: str = "") -> str:
        return f"{self.name}-edited-{token or self.token}.md"


class PlanFolder:
    """`.dokimos/plans`, held open so no link can redirect a read or a write."""

    def __init__(self, fd: int) -> None:
        self._fd = fd
        self.notice = ""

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
        with self._open(name, private=private) as fd:
            if fd is None:
                return None
            with os.fdopen(fd, "rb", closefd=False) as stream:
                return stream.read(_LIMIT)

    @contextmanager
    def _open(self, name: str, *, private: bool) -> Iterator[int | None]:
        try:
            fd = os.open(name, _READ, dir_fd=self._fd)
        except FileNotFoundError:
            yield None
            return
        except OSError as exc:
            raise SettingsError("Plan path is linked or unreadable.") from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not safe_file(info, private=private, limit=_LIMIT):
                raise SettingsError("Expected an owner-only regular file under .dokimos/plans/ (chmod 600).")
            yield fd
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

    def linking(self, runs: dict[str, str], current: CoverageLedger) -> dict[str, CoverageLedger]:
        """Find each external run's matching start in one bounded scan."""
        pending = runs.keys() - current.run_ids
        if not pending:
            return {}
        manual = {run for run in pending if not runs[run]}
        pending -= manual
        found: dict[str, CoverageLedger] = {}
        names, partial = self._ledger_names()
        for name in names:
            if not pending:
                break
            if name == current.plan_id + _LEDGER:
                continue
            try:
                ledger = self.load(name.removesuffix(_LEDGER))
            except SettingsError:
                continue
            for run in pending.intersection(ledger.run_ids):
                if not ledger.owns(run, runs[run]):
                    continue
                found[run] = ledger
                pending.remove(run)
        if partial and (manual or pending):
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

    def save(self, ledger: CoverageLedger, *, create: bool = False) -> str:
        """Replace both files. Return where a note the user edited was kept, if there was one."""
        with self.saving(ledger, create=create) as kept:
            return kept

    @contextmanager
    def saving(
        self,
        ledger: CoverageLedger,
        *,
        selection: BatchSelection | None = None,
        create: bool = False,
        committed: Callable[[BaseException], bool] | None = None,
    ) -> Iterator[str]:
        """Keep recovery copies until the pair and any linked journal have been saved."""
        data = msgspec.json.format(msgspec.json.encode(ledger), indent=1)
        body = _sealed(render_markdown(ledger, selection))
        if max(len(data), len(body)) > _LIMIT:
            raise SettingsError("This plan is too large to save. Split it into several plans.")
        name = ledger.plan_id
        old = None if create else self.read(name + _LEDGER, private=True)
        previous = None if create else self.read(name + ".md")
        save = _Save(
            name, secrets.token_hex(8), _digest(old), _digest(data), _digest(body), _digest(previous)
        )
        self._prepare(save, data, body, old)
        ready = False
        try:
            if previous is not None or create:
                self._rename(save.note, save.original)
            os.fsync(self._fd)
            self._rename(save.draft, save.plan)
            self._publish(save, save.markdown)
            os.fsync(self._fd)
            ready = True
            yield save.edited() if not _generated(previous or b"") else ""
        except BaseException as exc:
            if not (ready and committed and committed(exc)):
                self._rollback(save)
            self._finish(save)
            raise
        self._finish(save)

    def _prepare(self, save: _Save, data: bytes, body: bytes, old: bytes | None) -> None:
        temps: set[str] = set()
        try:
            self._stage(_SCRATCH, msgspec.json.encode(save), temps)
            self._rename(_SCRATCH, _STAGING)
            os.fsync(self._fd)
            self._stage(save.draft, data, temps)
            self._stage(save.markdown, body, temps)
            if old is not None:
                self._stage(save.backup, old, temps)
            self._rename(_STAGING, _PENDING)
            os.fsync(self._fd)
            if old is None:
                self._stage(save.plan, b"", temps)
                self._stage(save.note, b"", temps)
        except BaseException as exc:
            for path in temps:
                self._remove(path)
            if _SCRATCH in temps:
                self._remove(_STAGING)
                self._remove(_PENDING)
            if isinstance(exc, FileExistsError):
                self.check_free(save.name)
            raise

    def _rollback(self, save: _Save) -> None:
        """Put the drafts back in a recoverable state before switching the ledger back."""
        try:
            if self.read(save.markdown, private=True) is None and _digest(self.read(save.note)) == save.body:
                self._rename(save.note, save.markdown)
            if self.read(save.draft, private=True) is None:
                if save.before:
                    self._rename(save.backup, save.plan)
                else:
                    self._remove(save.plan)
            self._restore_original(save)
            os.fsync(self._fd)
        except OSError as exc:
            if not _generated(self.read(save.original) or b""):
                self._publish(save, save.original)
            raise SettingsError(
                "Dokimos could not restore the previous plan. Check both files and any hidden recovery "
                "copies in .dokimos/plans/ before retrying."
            ) from exc

    def recover(self, *, write: bool) -> None:
        """The ledger replacement decides which exact Markdown belongs beside it (ADR-0018)."""
        records = [
            (name, data)
            for name in (_SCRATCH, _STAGING, _PENDING)
            if (data := self.read(name, private=True)) is not None
        ]
        if not records:
            return
        if len(records) > 1:
            raise SettingsError(_DAMAGED)
        name, marker = records[0]
        if not write:
            self.notice = "Interrupted plan save. Run dokimos plans to finish recovery."
        if name == _SCRATCH:
            if write:
                self._cleanup(_SCRATCH)
            return
        try:
            save = msgspec.json.decode(marker, type=_Save)
        except msgspec.MsgspecError:
            raise SettingsError(_DAMAGED) from None
        if name == _PENDING:
            self._recover_pair(save, write=write)
        elif write:
            self._discard_drafts(save)

    def _discard_drafts(self, save: _Save) -> None:
        drafts = []
        for path in (save.draft, save.markdown, save.backup):
            if path == save.backup and not save.before:
                continue
            with self._open(path, private=True) as fd:
                if fd is not None:
                    drafts.append(path)
        self._cleanup(_STAGING, *drafts)

    def _recover_pair(self, save: _Save, *, write: bool) -> None:
        installed = self._installed(save)
        draft = self.read(save.markdown, private=True)
        if installed and draft is None:
            self._check_published(save)
        elif not write:
            raise RecoveryNeeded(self.notice)
        elif installed:
            if _digest(draft) != save.body or not _generated(draft or b""):
                raise SettingsError(_DAMAGED)
            self._publish(save, save.markdown)
        else:
            self._restore_original(save)
        if write:
            self._finish(save)

    def _check_published(self, save: _Save) -> None:
        """Cleanup can stop after either Markdown was restored for an unchanged ledger."""
        note = self.read(save.note)
        expected = {save.body}
        if save.before == save.after:
            expected.add(save.original_body)
        if note is None or _generated(note) and _digest(note) not in expected:
            raise SettingsError(_DAMAGED)

    def _restore_original(self, save: _Save) -> None:
        if not save.before:
            for path in (save.plan, save.note):
                if self.read(path) == b"":
                    self._remove(path)
        elif self.read(save.original) is not None:
            self._publish(save, save.original)
        elif not save.original_body:
            self._keep_edit(save)
        elif _digest(self.read(save.note)) != save.original_body:
            raise SettingsError(_DAMAGED)

    def _installed(self, save: _Save) -> bool:
        original = self.read(save.original)
        if original is not None and _digest(original) != save.original_body:
            raise SettingsError(_DAMAGED)
        current = _digest(self.read(save.plan, private=True))
        draft = self.read(save.draft, private=True)
        if current == save.after and draft is None:
            return True
        if current != save.before or draft is not None and _digest(draft) != save.after:
            raise SettingsError(_DAMAGED)
        return False

    def _publish(self, save: _Save, source: str) -> None:
        self._keep_edit(save)
        self._rename(source, save.note)

    def _keep_edit(self, save: _Save) -> None:
        if self.read(save.note):
            self._archive(save.note, save.edited(secrets.token_hex(8)))

    def _archive(self, source: str, destination: str) -> None:
        if self.read(destination) is not None:
            raise SettingsError(_DAMAGED)
        with self._open(source, private=False) as fd:
            if fd is None:
                raise SettingsError(_DAMAGED)
            os.fchmod(fd, 0o600)
            self._rename(source, destination)

    def _finish(self, save: _Save) -> None:
        if not _generated(self.read(save.original) or b""):
            self._archive(save.original, save.edited())
        os.fsync(self._fd)
        self._cleanup(_PENDING, save.original, save.backup, save.markdown, save.draft)

    def _cleanup(self, marker: str, *paths: str) -> None:
        for path in paths:
            self._remove(path)
        os.fsync(self._fd)
        self._remove(marker)
        os.fsync(self._fd)

    def _rename(self, source: str, dest: str) -> None:
        os.rename(source, dest, src_dir_fd=self._fd, dst_dir_fd=self._fd)

    def _remove(self, path: str) -> None:
        try:
            os.unlink(path, dir_fd=self._fd)
        except FileNotFoundError:
            pass

    def _stage(self, draft: str, data: bytes, temps: set[str]) -> None:
        fd = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=self._fd)
        temps.add(draft)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)


@contextmanager
def plan_folder(*, create: bool = False, write: bool = False, root: Path = Path()) -> Iterator[PlanFolder]:
    """Open the folder in Workspace `root`. A writer holds its lock from the first read to the last write."""
    dot_fd = _open_dir(None, root / ".dokimos")
    try:
        fd = _open_dir(dot_fd, Path("plans"), create=create)
    finally:
        os.close(dot_fd)
    try:
        lock = fcntl.LOCK_EX if write else fcntl.LOCK_SH
        try:
            fcntl.flock(fd, lock | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SettingsError("Another command is saving a plan. Retry when it ends.") from None
        folder = PlanFolder(fd)
        folder.recover(write=write)
        yield folder
    finally:
        os.close(fd)
