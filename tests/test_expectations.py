import pytest

from dokimos.surface.cli import main
from report_helpers import record, start
from report_helpers import workspace as workspace

pytestmark = pytest.mark.usefixtures("workspace")


@pytest.mark.parametrize("command", ["test", "run", "bug-hunt"])
def test_stale_expectations(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert record(start(command)) == 0
    key = dict(case="C0", attempt=1)
    decision = dict(
        kind="decision",
        **key,
        note="Limit now 20. Propose 21.",
        expected="Reject 11",
        source="AC1",
        authorized=True,
        verified=True,
    )
    assert record(decision | dict(rule="Stale Case")) == 0
    batch = dict(kind="batch", **key, revision="abc", record="name")
    assert record(batch) == 1
    assert record(decision | dict(attempt=2, rule="Gap", note="Revoked or edited attribution")) == 0
    assert record(batch | dict(attempt=2)) == 1
    assert main(argv=["report", "trial"]) == 0
    text = capsys.readouterr().out
    assert all(s in text for s in ("Stale Case", "Reject 11", "Propose 21", "Gap", "Revoked"))


@pytest.mark.parametrize("missing", ["rule", "source", "expected", "authorized", "verified"])
def test_rule_does_not_authorize_action(missing: str) -> None:
    assert record(start()) == 0
    key = dict(case="C0", attempt=1)
    decision = dict(
        kind="decision",
        **key,
        note="Save item",
        source="User",
        rule="Current",
        expected="Saved",
        authorized=True,
        verified=True,
    )
    decision.pop(missing)
    assert record(decision) == 0
    assert record(dict(kind="batch", **key, revision="abc", record="item")) == 1
