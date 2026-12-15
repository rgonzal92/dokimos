"""Check the numeric observations on a synthetic Chrome profile."""

from pathlib import Path

import pytest

from diagnostics import ProfileProbe


@pytest.mark.parametrize("phase", ["before", "during", "neither"])
def test_close_measurements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], phase: str
) -> None:
    output = tmp_path / "metrics"
    monkeypatch.setenv("DOKIMOS_TEST_METRICS", str(output))
    default = tmp_path / "Default"
    db = default / "Local Storage/leveldb"
    db.mkdir(parents=True)
    log = db / "000003.log"
    log.write_text("private")
    prefs = default / "Preferences"
    prefs.write_text('{"profile":{"exit_type":"Crashed"}}')
    probe = ProfileProbe(tmp_path)
    probe.before_write()
    if phase == "before":
        log.write_text("private first")
    with probe.measure_close("first_batch_fresh"):
        if phase == "during":
            log.write_text("private second")
        prefs.write_text('{"profile":{"exit_type":"Normal"},"other":"private"}')

    expected = (
        f"first_batch_fresh_storage grew_before_close={int(phase == 'before')} "
        f"grew_during_close={int(phase == 'during')} normal_exit=1\n"
    )
    assert output.read_text() == capsys.readouterr().out == expected


def test_unavailable_and_replaced_measurements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DOKIMOS_TEST_METRICS", raising=False)
    probe = ProfileProbe(tmp_path)
    probe.before_write()
    with probe.measure_close("missing"):
        pass
    db = tmp_path / "Default/Local Storage/leveldb"
    db.mkdir(parents=True)
    log = db / "000003.log"
    log.write_text("first")
    probe.before_write()
    with probe.measure_close("rotated"):
        log.rename(db / "old")
        log.write_text("replacement")
        (tmp_path / "Default/Preferences").write_text("invalid private data")
    assert capsys.readouterr().out == (
        "missing_storage grew_before_close=-1 grew_during_close=-1 normal_exit=-1\n"
        "rotated_storage grew_before_close=0 grew_during_close=-1 normal_exit=-1\n"
    )


def test_close_ignores_links_and_preserves_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DOKIMOS_TEST_METRICS", raising=False)
    default = tmp_path / "Default"
    db = default / "Local Storage/leveldb"
    db.mkdir(parents=True)
    prefs = default / "Preferences"
    prefs.write_text('{"profile":{"exit_type":"Crashed"}}')
    (db / "000003.log").symlink_to(prefs)
    probe = ProfileProbe(tmp_path)
    probe.before_write()
    with probe.measure_close("crash"):
        pass
    with probe.measure_close("linked"):
        private = prefs.rename(tmp_path / "private")
        prefs.symlink_to(private)
    with pytest.raises(OSError, match="close failed"), probe.measure_close("failed"):
        raise OSError("close failed")
    assert capsys.readouterr().out == (
        "crash_storage grew_before_close=-1 grew_during_close=-1 normal_exit=0\n"
        "linked_storage grew_before_close=-1 grew_during_close=-1 normal_exit=-1\n"
    )
