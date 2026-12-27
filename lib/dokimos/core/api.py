"""Confirmed response expectations and bounded passive evidence."""

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.config import SIGN_IN_PATH
from dokimos.core.models import Act, qualify
from dokimos.core.sanitize import private


def reports_http_error(status: int, *, first_party: bool) -> bool:
    return status >= 500 or (first_party and status >= 400)


class ApiCheck(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    method: Literal["POST", "PUT", "PATCH", "DELETE"]
    path: str
    status: int
    requires: Literal["status", "json", "graphql", "readback"] = "status"

    def __post_init__(self) -> None:
        if (
            not re.fullmatch(
                r"/[a-zA-Z][a-zA-Z_-]{0,39}(?:/(?:[a-zA-Z][a-zA-Z_-]{0,39}|:id)){0,5}", self.path
            )
            or self.path.count(":id") > 1
            or private(self.path)
            or SIGN_IN_PATH.search(self.path)
            or not 200 <= self.status <= 599
            or 300 <= self.status < 400
        ):
            raise SettingsError("Use a public API path with at most one :id and a non-redirect HTTP status.")

    def label(self) -> str:
        return f"API {self.method} {self.path} {self.status}"

    def gap(self) -> str:
        if self.requires == "status":
            if reports_http_error(self.status, first_party=True):
                return (
                    f"HTTP {self.status} counts as an error even when expected. "
                    "This response alone cannot earn PASS. Use an Outside-Browser Check."
                )
            return ""
        if self.requires == "readback":
            return "Independent API reads are disabled. The saved value remains unverified."
        target = "JSON values" if self.requires == "json" else "GraphQL outcomes"
        return f"{target} require a separate check. Only HTTP status can be verified here."

    def proof(self) -> str:
        """Say what a run of the planned case will record."""
        return f"{self.label()} · {self.gap() or 'one response to the click'}"

    def outcome(self, result: "ApiResult | None") -> Literal["matched", "mismatched", "gap"]:
        if not result or result.gap:
            return "gap"
        return "matched" if result.status == self.status else "mismatched"

    def verdict(self, results: "Sequence[ApiResult | None]") -> Literal["PASS", "FAIL", "BLOCKED"]:
        """Grade the one selected click. Pass None for a result that earns no credit."""
        found = self.outcome(results[0]) if len(results) == 1 else "gap"
        return "BLOCKED" if found == "gap" else "PASS" if found == "matched" else "FAIL"

    def report(self, results: "Mapping[str, ApiResult | None]") -> Iterator[str]:
        """Describe the result of each selected batch, or the Gap when there is none."""
        if not results:
            yield f"{self.label()} · Gap · {self.gap() or 'no selected action'}"
        for batch, result in results.items():
            yield f"{self.label()} · {result.summary() if result else 'Gap · no evidence'} · batch {batch}"

    def check_click(self, cmd: Act, snapshot: str) -> None:
        step = qualify(cmd).steps[0]
        if (
            len(cmd.steps) != 1
            or step.op != "click"
            or not re.fullmatch(re.escape(snapshot) + r":(?:f[0-9]+)?e[0-9]+", step.target or "")
        ):
            raise SettingsError("Use one top-level click with a Ref from the selected Snapshot.")


class ApiResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    status: int | None = None
    gap: Literal["", "unavailable", "incomplete", "ambiguous", "unattributed", "redirect"] = ""

    def __post_init__(self) -> None:
        if (
            bool(self.gap) != (self.status is None)
            or self.status is not None
            and (not 200 <= self.status <= 599 or 300 <= self.status < 400)
        ):
            raise ValueError("Invalid API evidence.")

    def summary(self) -> str:
        return f"Gap · {self.gap}" if self.gap else f"observed {self.status}"
