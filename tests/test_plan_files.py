"""Saved plan files through `dokimos.store.plan_files`, in a Workspace that is never the current folder."""

import json
import os
import stat
from pathlib import Path

import msgspec
import pytest

import interrupted_saves
from dokimos.core import SettingsError
from dokimos.core.plan import BatchRequest, CoverageLedger, select_batch
from dokimos.store.plan_files import MissingPlanFolder, RecoveryNeeded, plan_folder
from test_plan_ledger import planned

# Saves the ledger in the last argument, starts a batch from the saved one, or only recovers.
PROGRAM = """
import sys
from pathlib import Path
import msgspec
from dokimos.core import SettingsError
from dokimos.core.plan import BatchRequest, CoverageLedger, select_batch
from dokimos.store.plan_files import plan_folder
def run(args):
    root, action, *record = args
    try:
        with plan_folder(write=True, root=Path(root)) as folder:
            if action == "start":
                picked = select_batch(folder.load("pay"), BatchRequest(cases=("C2",)))
                with folder.saving(picked.ledger.linked("one", "1" * 32), selection=picked):
                    pass
            elif action != "recover":
                ledger = msgspec.json.decode(record[0], type=CoverageLedger)
                folder.save(ledger, create=action == "create")
    except (OSError, SettingsError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0
"""


class Saved:
    """A Workspace holding one final plan with two cases."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.folder = root / ".dokimos/plans"
        self.plan, self.note = self.folder / "pay.plan.json", self.folder / "pay.md"
        self.ledger = msgspec.structs.replace(planned(2), plan_id="pay")
        (root / ".dokimos").mkdir(mode=0o700)

    def files(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in self.folder.iterdir()}

    def noted(self, *notes: str) -> CoverageLedger:
        return msgspec.structs.replace(self.ledger, notes=notes)

    def load(self) -> CoverageLedger:
        return msgspec.json.decode(self.plan.read_bytes(), type=CoverageLedger)

    def save(self, ledger: CoverageLedger, *, create: bool = False) -> str:
        with plan_folder(create=create, write=True, root=self.root) as folder:
            return folder.save(ledger, create=create)

    def recover(self) -> None:
        with plan_folder(write=True, root=self.root):
            pass

    def arguments(self, action: str, *notes: str) -> tuple[str, ...]:
        return str(self.root), action, msgspec.json.encode(self.noted(*notes)).decode()

    def crash(self, event: str, target: str, action: str = "recover", *notes: str) -> None:
        interrupted_saves.crash(PROGRAM, event, target, *self.arguments(action, *notes))

    def interrupted(self, target: str, action: str, *notes: str) -> str:
        return interrupted_saves.interrupted(PROGRAM, target, *self.arguments(action, *notes))


@pytest.fixture
def empty(tmp_path: Path) -> Saved:
    return Saved(tmp_path)


@pytest.fixture
def saved(empty: Saved) -> Saved:
    empty.save(empty.ledger, create=True)
    return empty


def test_a_new_plan_is_private_and_stays_in_its_workspace(empty: Saved) -> None:
    with pytest.raises(MissingPlanFolder, match="Missing plans directory"), plan_folder(root=empty.root):
        pass
    empty.save(empty.ledger, create=True)
    assert set(empty.files()) == {"pay.plan.json", "pay.md"}
    assert stat.S_IMODE(empty.folder.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in empty.folder.iterdir())
    with plan_folder(root=empty.root) as folder:
        assert folder.load("pay") == empty.ledger
        assert folder.recent() == ["pay.md"]


def test_a_name_in_use_and_an_edited_note_are_never_overwritten(saved: Saved) -> None:
    before = saved.files()
    with plan_folder(write=True, root=saved.root) as folder:
        with pytest.raises(SettingsError, match="name is in use"):
            folder.check_free("pay")
        with pytest.raises(SettingsError, match="name is in use"):
            folder.save(saved.noted("lost"), create=True)
    assert saved.files() == before
    edited = saved.note.read_text() + "\nMy remark\n"
    saved.note.write_text(edited)
    kept = saved.save(saved.noted("first"))
    assert (saved.folder / kept).read_text() == edited and "first" in saved.note.read_text()
    assert saved.save(saved.noted("again")) == ""
    assert set(saved.files()) == {"pay.plan.json", "pay.md", kept}


def test_a_save_that_is_too_large_leaves_the_edited_note_in_place(saved: Saved) -> None:
    saved.note.write_text("My remark\n")
    before = saved.files()
    with pytest.raises(SettingsError, match="too large"):
        saved.save(saved.noted("n" * 8 * 1024 * 1024))
    assert saved.files() == before


@pytest.mark.parametrize("change", ["link", "hardlink", "mode", "damaged", "newer", "folder", "shared"])
def test_an_unsafe_or_damaged_ledger_is_refused_untouched(change: str, saved: Saved) -> None:
    plan, kept = saved.plan, saved.root / "kept.json"
    if change == "link":
        plan.rename(kept)
        plan.symlink_to(kept)
    elif change == "hardlink":
        os.link(plan, kept)
    elif change == "mode":
        plan.chmod(0o644)
    elif change == "damaged":
        plan.write_text('{"schema_version":1')
    elif change == "newer":
        plan.write_text(plan.read_text().replace('"schema_version": 1', '"schema_version": 2'))
    elif change == "shared":
        saved.folder.chmod(0o770)
    else:
        saved.folder.rename(saved.root / "moved")
        saved.folder.symlink_to(saved.root / "moved")
    before = saved.files()
    with (
        pytest.raises(SettingsError, match=r"linked|owner-only|damaged|Unsafe"),
        plan_folder(write=True, root=saved.root) as folder,
    ):
        folder.load("pay")
    assert saved.files() == before


def test_a_linked_note_is_never_followed(saved: Saved) -> None:
    outside = saved.root / "outside.md"
    outside.write_text("mine\n")
    saved.note.unlink()
    saved.note.symlink_to(outside)
    before = saved.files()
    with pytest.raises(SettingsError, match="linked"):
        saved.save(saved.noted("x"))
    assert outside.read_text() == "mine\n" and saved.files() == before


def test_a_writer_locks_out_every_other_command(saved: Saved) -> None:
    with plan_folder(root=saved.root), plan_folder(root=saved.root):
        with pytest.raises(SettingsError, match="Another command"):
            saved.recover()
    with plan_folder(write=True, root=saved.root):
        with pytest.raises(SettingsError, match="Another command"), plan_folder(root=saved.root):
            pass


@pytest.mark.parametrize("cleanup", ["", ",readonly"])
def test_a_failed_recovery_warns_and_keeps_the_previous_files(saved: Saved, cleanup: str) -> None:
    saved.note.write_text("My own line\n")
    before = saved.plan.read_bytes()
    error = saved.interrupted("pay.md,pay.plan.json" + cleanup, "save", "new")
    assert "could not restore" in error
    assert saved.note.read_text() == "My own line\n"
    assert before in saved.files().values()


@pytest.mark.parametrize(
    "target", ["stage", "pay.plan.json", "pay.md", "after:pay.plan.json", "after:pay.md"]
)
@pytest.mark.parametrize("action", ["save", "start"])
def test_a_failed_replacement_keeps_both_plan_files(saved: Saved, target: str, action: str) -> None:
    saved.note.write_text("My own line\n")
    before = saved.files()
    saved.interrupted(target, action, "new")
    assert saved.files() == before


@pytest.mark.parametrize("target", ["pay.plan.json", "pay.md"])
def test_a_crash_while_saving_keeps_a_whole_plan(target: str, saved: Saved) -> None:
    saved.crash("os.rename", target, "save", "kept")
    installed = target == "pay.md"
    assert saved.load() == (saved.noted("kept") if installed else saved.ledger)
    assert not saved.note.exists()
    saved.recover()
    assert ("kept" in saved.note.read_text()) == installed
    assert set(saved.files()) == {"pay.plan.json", "pay.md"}


@pytest.mark.parametrize(
    ("event", "target"),
    [
        ("created", ".dokimos-staging.tmp"),
        ("short", ".dokimos-staging"),
        ("os.rename", ".dokimos-staging"),
        ("created", ".note"),
        ("os.rename", ".dokimos-save"),
    ],
)
def test_abandoned_drafts_are_removed_without_touching_other_files(
    saved: Saved, event: str, target: str
) -> None:
    saved.note.write_text("my edits\n")
    unrelated = saved.folder / ".0123456789abcdef.ledger"
    unrelated.write_bytes(saved.plan.read_bytes())
    unrelated.chmod(0o600)
    before = saved.files()
    saved.crash(event, target, "save", "private")
    if event == "created":
        assert next(saved.folder.glob(f"*{target}")).read_bytes() == b""
    if event == "short":
        assert next(saved.folder.glob(f"{target}*")).stat().st_size == 20
    saved.recover()
    assert saved.files() == before


def test_abandoned_drafts_can_wait_for_writable_access_and_survive_another_stop(saved: Saved) -> None:
    ledger_before = saved.plan.read_bytes()
    saved.crash("os.rename", ".dokimos-save", "save", "private")
    saved.note.write_text("edited during recovery\n")
    before = saved.files()
    with plan_folder(root=saved.root) as folder:
        assert "dokimos plans" in folder.notice and folder.load("pay") == saved.ledger
    assert saved.files() == before
    saved.crash("os.remove", ".note")
    saved.recover()
    assert saved.files() == {"pay.plan.json": ledger_before, "pay.md": b"edited during recovery\n"}


@pytest.mark.parametrize("damage", ["link", "empty", "malformed", "multiple"])
def test_unverified_staging_keeps_all_drafts_for_inspection(saved: Saved, damage: str) -> None:
    saved.crash("os.rename", ".dokimos-save", "save", "private")
    if damage == "link":
        (draft,) = saved.folder.glob("*.note")
        draft.rename(saved.root / "outside")
        draft.symlink_to(saved.root / "outside")
    elif damage == "multiple":
        (saved.folder / ".dokimos-staging.tmp").touch(mode=0o600)
    else:
        (saved.folder / ".dokimos-staging").write_bytes(b"" if damage == "empty" else b"{")
    before = saved.files()
    with pytest.raises(SettingsError, match="linked" if damage == "link" else "Cannot recover"):
        saved.recover()
    assert saved.files() == before


def test_recovery_can_be_interrupted_and_keeps_both_edits(saved: Saved) -> None:
    saved.note.write_text("before save\n")
    saved.crash("os.rename", "pay.md", "start")
    assert saved.load().run_ids == ("one",) and not saved.note.exists()
    saved.note.write_text("after crash\n")
    saved.crash("os.rename", "pay.md")
    saved.recover()
    assert "## Latest batch\n- Selected: C2\n" in saved.note.read_text()
    copies = list(saved.folder.glob("pay-edited-*.md"))
    assert sorted(copy.read_text() for copy in copies) == ["after crash\n", "before save\n"]
    assert all(stat.S_IMODE(copy.stat().st_mode) == 0o600 for copy in copies)


def test_recovery_before_ledger_replacement_restores_the_edit(saved: Saved) -> None:
    saved.note.write_bytes(b"keep exactly\r\n")
    before = saved.files()
    saved.crash("os.rename", "pay.plan.json", "save", "lost")
    saved.recover()
    assert saved.files() == before


def test_a_reader_reports_an_interrupted_save_without_repairing_it(saved: Saved) -> None:
    saved.crash("os.rename", "pay.md", "save", "kept")
    before = saved.files()
    with pytest.raises(RecoveryNeeded, match="dokimos plans"), plan_folder(root=saved.root):
        pass
    assert saved.files() == before


@pytest.mark.parametrize("target", ["pay.plan.json", "pay.md"])
def test_an_interrupted_new_plan_is_finished_or_its_name_is_freed(target: str, empty: Saved) -> None:
    empty.folder.mkdir(mode=0o700)
    empty.crash("os.rename", target, "create")
    assert not empty.note.exists()
    empty.recover()
    if target == "pay.plan.json":
        assert empty.files() == {}
        empty.save(empty.ledger, create=True)
    assert set(empty.files()) == {"pay.plan.json", "pay.md"}
    assert empty.load() == empty.ledger and "Claim 1" in empty.note.read_text()


@pytest.mark.parametrize("damage", ["link", "changed", "missing", "ledger", "path"])
def test_recovery_refuses_untrusted_files(damage: str, saved: Saved) -> None:
    saved.crash("os.rename", "pay.md", "save", "recover me")
    (draft,) = saved.folder.glob(".*.note")
    if damage == "link":
        draft.rename(saved.root / "outside")
        draft.symlink_to(saved.root / "outside")
    elif damage == "changed":
        draft.write_text("something else")
    elif damage == "missing":
        draft.unlink()
    elif damage == "path":
        marker = saved.folder / ".dokimos-save"
        marker.write_text(json.dumps(json.loads(marker.read_text()) | {"name": "../escape"}))
    else:
        saved.plan.write_text("{}")
    before = saved.files()
    with pytest.raises(SettingsError, match="linked" if damage == "link" else "Cannot recover"):
        saved.recover()
    assert saved.files() == before
    assert not (saved.root / ".dokimos/escape.md").exists()


def test_retrying_cleanup_keeps_the_batch_when_ledgers_match(saved: Saved) -> None:
    with plan_folder(write=True, root=saved.root) as folder:
        picked = select_batch(folder.load("pay"), BatchRequest(cases=("C2",)))
        with folder.saving(picked.ledger, selection=picked) as kept:
            assert kept == ""
    before = saved.files()
    assert b"- Selected: C2\n" in before["pay.md"]
    saved.ledger = picked.ledger
    saved.crash("os.rename", "pay.plan.json", "save")
    saved.crash("os.remove", ".dokimos-save")
    saved.recover()
    assert saved.files() == before


@pytest.mark.parametrize("missing", [True, False])
def test_recovery_checks_the_original_note_before_restoring_it(saved: Saved, missing: bool) -> None:
    saved.note.write_text("my edits")
    saved.crash("os.rename", "pay.plan.json", "save", "new")
    (original,) = (path for path in saved.folder.iterdir() if path.read_bytes() == b"my edits")
    if missing:
        original.unlink()
    else:
        original.write_text("changed")
    before = saved.files()
    with pytest.raises(SettingsError, match="Cannot recover"):
        saved.recover()
    assert saved.files() == before
