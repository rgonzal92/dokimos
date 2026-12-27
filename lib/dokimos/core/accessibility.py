"""Verify the offline scanner and its notices before use (ADR 0021)."""

import re
from collections.abc import Iterator, Sequence
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, get_args

import msgspec

from dokimos.core.files import read_regular
from dokimos.core.sanitize import private

_ASSETS = {
    "LICENSE": "af175b9d96ee93c21a036152e1b905b0b95304d4ae8c2c921c7609100ba8df7e",
    "LICENSE-3RD-PARTY.txt": "cadf92d5df0bf94bb4d74f906d5207f6198923e4f96aff0b6793d793f5f80e77",
    "NOTICE.md": "f35e8a1f5115b3f7f673699d7e165b4b5f8ea5cc68aef67b8c4bbf12106e7d85",
    "axe.min.js": "29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c",
}


def scanner(folder: Path = Path(__file__).parents[1] / "axe") -> str:
    """Read and verify the exact bytes that will run in the isolated world."""
    files = {}
    for name, digest in _ASSETS.items():
        data = read_regular(folder / name, limit=700_000, private=False)
        if sha256(data).hexdigest() != digest:
            raise ValueError("Verify the bundled axe-core installation.")
        files[name] = data
    return files["axe.min.js"].decode()


Rule = Literal["button-name", "label", "image-alt", "color-contrast"]


class AccessibilityCheck(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    """A stable scope for a recorded UI Check, optionally with one binding rule."""

    required: Rule | None = None
    region: str = ""
    frames: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        selectors = self.frames if self.region in ("", "dialog") else (*self.frames, self.region)
        if len(self.frames) > 4 or any(
            not re.fullmatch(r"#[A-Za-z][A-Za-z0-9_-]{0,39}", s) or private(s) for s in selectors
        ):
            raise ValueError("Choose public #ids for up to four frames and a region, or use dialog.")

    def scope(self) -> str:
        return " > ".join((*self.frames, self.region or "document"))

    def label(self) -> str:
        return f"Accessibility {self.required or 'advisory'} in {self.scope()}"

    def confirmation(self) -> str:
        """The line a user must confirm, or nothing for advice."""
        return self.label() if self.required else ""

    def proof(self) -> str:
        """Say what a run of the planned case will record."""
        return f"{self.label()} · scan at a UI Check"

    def outcomes(self, scan: "ScanResult | None") -> Iterator[str]:
        """List what an audit counts. A partial scan adds a Gap to its rules."""
        if not scan or scan.gap:
            yield "gap"
        if scan:
            yield from (row.outcome for row in scan.rules)

    def verdict(self, scans: "Sequence[ScanResult | None]") -> Literal["PASS", "FAIL", "BLOCKED"]:
        """Grade the required rule in every scan. Pass None for a scan that earns no credit."""
        if not self.required:
            return "PASS"
        rules = [scan.rules for scan in scans if scan and not scan.gap]
        found = [{row.outcome for row in rows if row.rule == self.required} for rows in rules]
        if any("violation" in outcomes for outcomes in found):
            return "FAIL"
        proven = found and len(found) == len(scans) and all(outcomes == {"passed"} for outcomes in found)
        return "PASS" if proven else "BLOCKED"

    def report(self, scans: "Sequence[tuple[object, str, ScanResult | None]]") -> Iterator[str]:
        """Describe each scan as (state, source, result). A row repeats only in another state."""
        if self.required and not scans:
            yield f"{self.label()} · Gap · no scan recorded"
        shown = set[tuple[object, RuleResult]]()
        for state, source, scan in scans:
            rows = [row for row in scan.rules if (state, row) not in shown] if scan else []
            engine = [f"axe-core {scan.version}"] if scan else []
            gap = scan.gap if scan else "unavailable"
            missing = [f"Gap: {gap}"] if gap else []
            if rows or gap:
                reasons = (row.describe(self.required) for row in rows)
                yield " · ".join((source, self.label(), *engine, *reasons, *missing))
            shown.update((state, row) for row in rows)


class RuleResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    rule: Rule
    outcome: Literal["violation", "manual review", "passed", "inapplicable"]
    impact: Literal["critical", "serious", "moderate", "minor", "none"]
    count: Annotated[int, msgspec.Meta(ge=0, le=999)]
    hint: Annotated[str, msgspec.Meta(pattern=r"^(document|element [1-9][0-9]{0,4})$")]
    targets: Annotated[
        tuple[Annotated[int, msgspec.Meta(ge=1, le=99999)], ...], msgspec.Meta(max_length=32)
    ] = ()

    def describe(self, required: Rule | None) -> str:
        kind = "Required" if self.rule == required else "Advisory"
        hint = f"elements {', '.join(map(str, self.targets))}" if len(self.targets) > 1 else self.hint
        return f"{kind} {self.rule} {self.outcome} ({self.count}, {self.impact}, {hint})"


class ScanResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    gap: Literal["", "unavailable", "timeout", "changed state", "frames omitted", "truncated"]
    rules: tuple[RuleResult, ...] = ()
    version: Literal["4.14.1"] = "4.14.1"
    scope: str = "document"

    def __post_init__(self) -> None:
        keys = {(r.rule, r.outcome) for r in self.rules}
        if (
            len(keys) != len(self.rules)
            or any((r.outcome == "inapplicable") != (r.count == 0) for r in self.rules)
            or any((r.rule, "inapplicable") in keys for r in self.rules if r.count)
            or not self.gap
            and {r.rule for r in self.rules} != set(get_args(Rule))
        ):
            raise ValueError("Incomplete accessibility evidence.")
