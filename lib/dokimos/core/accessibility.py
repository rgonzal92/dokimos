"""Verify the offline scanner and its notices before use (ADR 0021)."""

from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal, get_args

import msgspec

from dokimos.core.files import read_regular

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


class AccessibilityCheck(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    """An explicit request to examine the main document at a recorded UI Check."""


Rule = Literal["button-name", "label", "image-alt", "color-contrast"]


class RuleResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    rule: Rule
    outcome: Literal["violation", "manual review", "passed", "inapplicable"]
    impact: Literal["critical", "serious", "moderate", "minor", "none"]
    count: Annotated[int, msgspec.Meta(ge=0, le=999)]
    hint: Annotated[str, msgspec.Meta(pattern=r"^(document|element [1-9][0-9]{0,4})$")]


class ScanResult(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    gap: Literal["", "unavailable", "timeout", "changed state", "frames omitted", "truncated"]
    rules: tuple[RuleResult, ...] = ()
    version: Literal["4.14.1"] = "4.14.1"
    scope: Literal["document"] = "document"

    def __post_init__(self) -> None:
        keys = {(r.rule, r.outcome) for r in self.rules}
        if (
            len(keys) != len(self.rules)
            or not self.gap
            and {r.rule for r in self.rules} != set(get_args(Rule))
        ):
            raise ValueError("Incomplete accessibility evidence.")

    def summary(self) -> str:
        reasons = [f"{r.rule} {r.outcome} ({r.count}, {r.impact}, {r.hint})" for r in self.rules]
        if self.gap:
            reasons.append(f"Gap: {self.gap}")
        return f"Accessibility · axe-core {self.version} · {self.scope} · " + " · ".join(reasons)
