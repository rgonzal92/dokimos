"""Carry a configured revision from context and plan start into a report."""

import json
from pathlib import Path

import pytest
from msgspec.structs import replace

from dokimos.core.config import load_config
from dokimos.core.report import DEFAULT_ENV, load_run
from dokimos.store.db import now_ms
from dokimos.surface.cli import main
from recorded_checks import clock, run_check
from test_inventory import shop
from test_plan_commands import REST, TICKET, case, ledger, plans, save

REVISION = "app-2.4.0"


@pytest.mark.parametrize("value", ["pending", "UNKNOWN", "with spaces", "password-example", "a" * 65, 3])
def test_configured_revision_errors_name_the_setting_without_its_value(
    tmp_path: Path, value: str | int
) -> None:
    settings = tmp_path / "config.toml"
    settings.write_text(f'[app]\nbase_url="https://app.example.test"\nrevision={json.dumps(value)}\n')
    with pytest.raises(ValueError, match=r"Set app\.revision to a known, non-sensitive") as invalid:
        load_config(settings)
    assert json.dumps(value) not in str(invalid.value)


def test_configured_revision_flows_from_context_and_saved_plan_into_a_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    shop(tmp_path)
    monkeypatch.chdir(tmp_path)
    settings = Path(".dokimos/config.toml")
    settings.write_text(settings.read_text().replace("[app]\n", f'[app]\nrevision="{REVISION}"\n'))
    Path("ticket.md").write_text(TICKET)
    assert main(argv=["context", "PROJ-7", "--paste", "@ticket.md", "--seed", "pay"]) == 0
    context = capsys.readouterr().out
    footer = next(line for line in context.splitlines() if line.startswith("map "))
    assert f"app_revision={REVISION}" in footer

    save(
        capsys,
        obligations=[{"id": "AC1", "text": "A clerk can pay on /checkout", "origin": "jira"}],
        cases=[case("C1", "AC1", intent="VERIFY FIX")],
        rest=REST,
        gaps=[{"text": row["text"], "advisory": "mapping"} for row in ledger()["gaps"]],
        final=True,
    )
    start = plans(capsys, "start", "pay", "--run", "one", "--command", "test")
    assert f'"configured_revision":"{REVISION}"' in start
    assert f"Application revision {REVISION} from config." in start
    assert load_run("one").start.configured_revision == REVISION
    settings.write_text(settings.read_text().replace(REVISION, "app-3.0.0"))

    def record(**event: object) -> str:
        assert main(argv=["report", "one", "--record", json.dumps(event)]) == 0
        return capsys.readouterr().out.strip()

    key = dict(case="C1", attempt=1)
    record(
        kind="decision",
        **key,
        note="Verify total",
        rule="Current",
        expected="C1 is shown",
        source="User this run",
        authorized=True,
        verified=True,
    )
    issued = record(kind="batch", **key, revision=REVISION, record="basket")
    env = replace(clock(now_ms()), build=DEFAULT_ENV.build)
    evidence = run_check(issued, "C1", "/checkout", env)
    assert evidence.began.binding.revision_source == "config"
    record(kind="assessment", **key, batch=issued, actual="total shown", conclusion="match", decisive=True)
    assert main(argv=["report", "one"]) == 0
    report = capsys.readouterr().out
    assert "Ticket verdict PASS" in report and f"Deployment Evidence from config · {REVISION}" in report
