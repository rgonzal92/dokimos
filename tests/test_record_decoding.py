"""Read untrusted `--record` JSON the same safe way for Run Reports and Test Plans."""

import json
from collections.abc import Callable

import pytest

from dokimos.core import SettingsError
from dokimos.core.plan import decode_confirmations, decode_update
from dokimos.core.report import decode_group, decode_record

SUPPLIED = "Dokimos supplies this field."
FROM_GITLAB = "Dokimos reads them from GitLab."


def refused(decode: Callable[[str], object], data: object) -> str:
    with pytest.raises(SettingsError) as error:
        decode(data if isinstance(data, str) else json.dumps(data))
    return str(error.value)


@pytest.mark.parametrize(
    ("decode", "limit"),
    [
        (decode_record, 65_536),
        (decode_group, 65_536),
        (decode_update, 1_048_576),
        (decode_confirmations, 1_048_576),
    ],
)
def test_every_record_is_read_with_the_same_input_checks(decode: Callable[[str], object], limit: int) -> None:
    assert f"Shorten --record to at most {limit} bytes." in refused(decode, "é" * (limit // 2) + " ")
    assert "Shorten" not in refused(decode, "é" * (limit // 2))
    for text, message in (
        ('[{"id":1,"moss":2,"moss":3}]', "Duplicate JSON field #3"),
        ('[{"id":{"moss\\u0007":1}}]', "Invalid JSON field #1"),
        ('{"moss":', "Invalid --record JSON at line 1, column 9."),
        ("9" * 5_000, "Invalid --record."),
    ):
        shown = refused(decode, text)
        assert message in shown and "moss" not in shown


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"kind": "start", "configured_revision": "moss"}, "Dokimos records the Workspace revision."),
        ({"kind": "start", "started_ms": 0}, SUPPLIED),
        ({"kind": "start", "scoped": False}, SUPPLIED),
        ({"kind": "start", "versions": ["moss"]}, SUPPLIED),
        ({"kind": "start", "unrecorded": {"moss": "moss"}}, SUPPLIED),
        ({"kind": "start", "jira": None}, "Dokimos reads the live ticket."),
        ({"kind": "start", "plan_link": "moss"}, "Dokimos links the run when starting a plan."),
        ({"kind": "refresh-jira", "jira": {}}, "Dokimos reads the live ticket."),
        ({"kind": "deployment", "environment": "moss"}, SUPPLIED),
        ({"kind": "deployment", "build": "moss"}, SUPPLIED),
        ({"kind": "deployment", "since": 1}, SUPPLIED),
        ({"kind": "deployment", "at": 1}, SUPPLIED),
        ({"kind": "deployment", "unrecorded": {}}, SUPPLIED),
        ({"kind": "batch", "batch": "moss"}, SUPPLIED),
        ({"kind": "batch", "build": 5}, SUPPLIED),
        ({"kind": "batch", "environment": ""}, SUPPLIED),
        ({"kind": "batch", "components": {"moss": "moss"}}, SUPPLIED),
        ({"kind": "batch", "grants": {}}, SUPPLIED),
        ({"kind": "batch", "revision_unconfigured": True}, SUPPLIED),
        ({"kind": "batch", "checks": []}, "Use kind checks for independent grouped checks."),
        ({"kind": "decision", "offset": 1}, "Dokimos records follow-up attempts."),
        ({"kind": "assessment", "require_same_record": True}, SUPPLIED),
    ],
)
def test_a_field_dokimos_supplies_is_refused_and_never_offered(data: dict[str, object], message: str) -> None:
    kind, name = data["kind"], list(data)[1]
    shown = refused(decode_record, data)
    assert shown == f"Omit {kind}.{name}. {message}"
    assert refused(decode_group, [data]) == f"Entry 1. {shown}"
    hint = refused(decode_record, {"kind": kind, "moss": 1})
    assert f"from {kind}. Use only kind" in hint and "moss" not in hint
    assert name not in hint.partition("Use only ")[2].rstrip(".").split(", ")


@pytest.mark.parametrize(
    ("data", "place", "message"),
    [
        (
            {"kind": "decision", "deployment": {"links": ["moss"]}},
            "decision.deployment.links",
            FROM_GITLAB,
        ),
        (
            {"kind": "deployment", "components": [{}, {"links": []}]},
            "deployment.components[1].links",
            FROM_GITLAB,
        ),
        ({"kind": "plan", "cases": [{"deployment": {"links": []}}]}, "plan.cases[0].deployment.links", ""),
        (
            {"kind": "batch", "visit": {"generation": 42}},
            "batch.visit.generation",
            "verifies the current map",
        ),
        ({"kind": "checks", "batch": {"build": "moss"}}, "checks.batch.build", SUPPLIED),
        (
            {"kind": "assessment", "confirmation": {"build": "moss"}},
            "assessment.confirmation.build",
            "Dokimos records the running build.",
        ),
    ],
)
def test_a_nested_supplied_field_is_refused_by_its_position(
    data: dict[str, object], place: str, message: str
) -> None:
    shown = refused(decode_record, data)
    assert shown.startswith(f"Omit {place}. ") and message in shown and "moss" not in shown


@pytest.mark.parametrize("change", [{"deferred": "moss"}, {"after_runs": 0}, {"edited": True}])
def test_a_plan_case_cannot_set_what_dokimos_supplies(change: dict[str, object]) -> None:
    (name,) = change
    shown = refused(decode_update, {"cases": [{"id": "C1"}, change]})
    assert f"Omit cases[1].{name}. {SUPPLIED}" in shown and "moss" not in shown
    hint = refused(decode_update, {"cases": [{"moss": 1}]})
    assert "Remove unknown field #1 from cases[0]. Use only id, obligation_ids," in hint
    assert name not in hint and "moss" not in hint


def test_deeply_nested_json_is_refused_plainly() -> None:
    nested = "[" * 500_000 + "]" * 500_000
    assert "Invalid --record. Supply one valid JSON value." in refused(decode_update, nested)


def test_plan_records_reach_their_models() -> None:
    (answer,) = decode_confirmations('[{"id":"C1","source":"Yes","expected":"Paid"}]')
    assert (answer.id, answer.expected) == ("C1", "Paid")
    assert decode_update('{"notes":["Seen"]}').notes == ("Seen",)
    assert "[1].source is required. Supply a string." in refused(
        decode_confirmations, [{"id": "C1", "source": "Yes"}, {"id": "moss"}]
    )
