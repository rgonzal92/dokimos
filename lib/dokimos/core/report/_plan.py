"""Read-only risk selection before writing a Test Plan or starting a run."""

from collections.abc import Callable
from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._env import DEFAULT_ENV, LIMIT, ReportEnv, unique
from dokimos.core.report._events import ID, UNKNOWN_REVISIONS, Deployment, Intent
from dokimos.core.report._validation import check_id
from dokimos.core.sanitize import fence, shown

_INTENT = {
    "rule": "CHECK BEHAVIOR",
    "symptom": "REPRODUCE",
    "unknown": "UNCONFIRMED",
}

CITED_FILE_CAP = 20


class _Check(msgspec.Struct, forbid_unknown_fields=True):
    page: str
    risk: str
    conditions: str
    checkpoint: str

    def key(self) -> tuple[str, ...]:
        return self.page, self.risk, self.conditions, self.checkpoint


class _Assertion(_Check):
    file: str
    line: int
    revision: str
    declaration: int = 0
    check: str = ""


class _Candidate(_Check):
    id: str
    priority: Literal["P0", "P1", "P2", "P3"]
    source: str
    basis: Literal["rule", "symptom", "unknown"]
    deployment: Deployment | None = None
    deployment_fix: str = ""
    goal: Intent | None = None
    assertion: _Assertion | None = None
    outside: Literal["unit", "API", "manual"] | None = None
    expand: str = ""
    required: bool = False

    def coverage(self, verified: dict[str, bool | None]) -> str:
        proof = self.assertion
        if (
            not proof
            or not verified.get(self.id)
            or not proof.file.strip()
            or proof.line < 1
            or proof.revision.strip().lower() in {"", *UNKNOWN_REVISIONS}
        ):
            return "unknown"
        if proof.page != self.page or proof.risk != self.risk:
            return "unrelated"
        return "full" if proof.key() == self.key() else "partial"

    def reason(self, verified: dict[str, bool | None]) -> str:
        if not self.assertion or verified.get(self.id):
            return ""
        if self.id in verified:
            if verified[self.id] is None:
                return " | Citation not checked"
            return " | No direct assertion in cited test"
        return " | Unverified citation"


class Plan(msgspec.Struct, forbid_unknown_fields=True, tag="plan", tag_field="kind"):
    mode: Literal["regression", "smoke", "bug-hunt"]
    cases: list[_Candidate]
    progress: dict[str, str] = {}
    stop: Literal["equivalent", "unrelated", "limit", "safety"] | None = None

    def slot(self, c: _Candidate, slots: dict[str, str], progress: bool) -> str:
        hunt = self.mode == "bug-hunt"
        key = c.page if hunt else c.id
        if key in slots:
            return slots[key]
        if self.mode == "smoke" and c.priority > "P1":
            return "Gap smoke priority"
        initial, maximum = {"bug-hunt": (10, 15), "regression": (20, 24), "smoke": (7, 7)}[self.mode]
        if len(slots) >= maximum:
            return "Gap cap"
        if len(slots) < initial:
            slots[key] = "selected"
        elif self.stop:
            return f"Gap {self.stop}"
        elif not progress:
            return "Gap no progress"
        elif not c.expand.strip():
            return "Gap reason"
        else:
            slots[key] = "expanded"
        return slots[key]

    def select(self, env: ReportEnv, verified: dict[str, bool | None]) -> str:
        at = env.now_ms()
        target = env.target() if any(c.deployment for c in self.cases) else ""
        revision = env.optional_revision()
        configured = bool(revision and revision != env.build())
        lines = []
        slots: dict[str, str] = {}
        progress = False
        seen: dict[tuple[str, ...], str] = {}
        for c in sorted(
            self.cases, key=lambda c: (c.priority, not c.required, c.coverage(verified) == "full")
        ):
            if not ID.fullmatch(c.id) or shown(c.id) != c.id:
                raise SettingsError("Use a non-sensitive ID in plan.cases[].id.")
            if not all(item.strip() for item in (*c.key(), c.source)):
                raise SettingsError(
                    "Supply page, risk, conditions, checkpoint and source for each plan.cases entry."
                )
            deployed = c.deployment and c.deployment.matches(target, c.deployment_fix, env.build(), at)
            intent = c.goal or ("VERIFY FIX" if deployed else _INTENT[c.basis])
            blocked = intent == "VERIFY FIX" and not (deployed or configured and not c.deployment)
            key = intent, *c.key(), c.outside or ""
            first = seen.setdefault(key, c.id)
            if first != c.id:
                disposition = f"duplicate {first}"
            elif c.outside:
                disposition = f"outside {c.outside}"
            else:
                disposition = self.slot(c, slots, progress)
                if disposition == "selected" and self.progress.get(c.id, "").strip():
                    progress = True
            line = f"{c.id} | {intent} | {c.coverage(verified)} | {disposition}"
            lines.append(line + (" | BLOCKED deployment" if blocked else "") + c.reason(verified))
        if self.mode == "smoke" and len(slots) < 3:
            lines.append("Gap fewer than 3 distinct smoke checks")
        return "\n".join(lines)


def preview_plan(
    run: str,
    plan: Plan,
    *,
    verify: Callable[[Plan], dict[str, bool | None]] | None = None,
    env: ReportEnv = DEFAULT_ENV,
) -> str:
    """Rank the proposed cases without a journal.

    `verify` confirms their cited assertions, and gives None for a case it could not check.
    """
    check_id(run, "run")
    unique([c.id for c in plan.cases], "plan.cases[].id")
    verified = verify(plan) if verify else {}
    lines = [plan.select(env, verified)]
    if unchecked := sum(found is None for found in verified.values()):
        lines.append(
            f"Gap citations not checked: {unchecked}. One preview opens at most {CITED_FILE_CAP} test files."
        )
    return fence("\n".join(lines), LIMIT, LIMIT)
