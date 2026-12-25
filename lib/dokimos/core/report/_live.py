"""Live Prerequisites and the changes a preparation can make."""

import re
from typing import Literal

import msgspec

from dokimos.core import SettingsError
from dokimos.core.report._env import short_label
from dokimos.core.report._revisions import ID
from dokimos.core.sanitize import private

Marker = tuple[str, str]
SHARED_CONTROL = r"\b(?:On|Off)\s+v[0-9]+\b"
_RESTRICTED = re.compile(
    r"permis|secur|access|auth(?:entication|orization|\b)|admin|privilege|mfa|2fa|sso|role|"
    r"prod(?:uction)?\b|polic(?:y|ies)|grant|login|protect|firewall|encryption",
    re.I,
)


class SharedSetting(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    protection: str
    version: Marker
    receipt: Marker
    operation: str

    def __post_init__(self) -> None:
        if self.protection != "staging-display-cas" or not re.fullmatch(
            r"v(?:0|[1-9][0-9]{0,4})", self.version[1]
        ):
            raise SettingsError("Use protection staging-display-cas and version like v1 in prepare.shared.")
        if not ID.fullmatch(self.operation) or self.operation == self.receipt[1] or private(self.operation):
            raise SettingsError("Use a non-sensitive shared.operation ID distinct from the receipt.")

    def result(self) -> tuple[Marker, Marker]:
        return (self.version[0], f"v{int(self.version[1][1:]) + 1}"), (self.receipt[0], self.operation)


class Preparation(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    record: str
    designation: Literal["user", "rule"]
    button: str
    effects: tuple[Literal["save", "create", "edit", "send", "command", "delete"], ...]
    after: str
    cleanup: Literal["restore", "manual", "none"]
    restore: str = ""
    shared: SharedSetting | None = None

    def __post_init__(self) -> None:
        if not self.effects or len(self.effects) != len(set(self.effects)):
            raise SettingsError("List the approved prepare.effects once each. At least one is required.")
        if not ID.fullmatch(self.record) or private(self.record):
            raise SettingsError("Use a non-sensitive record ID in prepare.record.")
        for name in (self.button, self.after):
            if not short_label(name):
                raise SettingsError("Use short, safe prepare.button and prepare.after labels.")


class Live(msgspec.Struct, frozen=True, forbid_unknown_fields=True, omit_defaults=True):
    route: str
    account: Marker
    agency: Marker
    role: Marker
    ready: Marker
    identity: Marker | None = None
    state: Marker | None = None
    frame_origin: str = ""
    flags: tuple[Marker, ...] = ()
    settings: tuple[Marker, ...] = ()
    comparison: tuple[Marker, Marker, Marker] | None = None
    prepare: Preparation | None = None
    release: Marker | None = None

    def component(self) -> tuple[Marker, ...]:
        return (self.ready, *self.flags, *self.settings, *(self.comparison or ()))

    def row(self, *, result: bool = False) -> tuple[Marker, ...]:
        if not self.identity or not self.state:
            return ()
        change = self.prepare
        state = (self.state[0], change.after) if result and change else self.state
        if not change or not (shared := change.shared):
            return self.identity, state
        if result:
            return self.identity, state, *shared.result()
        return self.identity, state, shared.version, shared.receipt, ("button", change.button)

    def _check_change(self, change: Preparation) -> None:
        if not self.identity or not self.state or self.state[1] == change.after:
            raise SettingsError("Check live.identity and live.state. Stop if already prepared.")
        labels = (*self.ready, *self.identity, *self.state, change.record, change.button, change.after)
        if any(_RESTRICTED.search(x) for x in (*labels, self.route, self.frame_origin, self.agency[1])):
            raise SettingsError("Restricted live.prepare target. Stop without acting.")
        shared = change.shared
        if not shared:
            if re.search(r"shared|global|feature.?flag|" + SHARED_CONTROL, " ".join(labels), re.I):
                raise SettingsError("Stop. Shared controls require approved live.prepare.shared.")
            return
        if (
            not re.search(r"\bstaging\b", self.ready[1], re.I)
            or int(shared.version[1][1:]) > (99998 if change.restore else 99997)
            or change.designation != "user"
            or change.button != f"{self.identity[1]} {change.after} {shared.version[1]} {shared.operation}"
            or {self.state[1], change.after} != {"On", "Off"}
            or change.cleanup != ("none" if change.restore else "restore")
            or set(change.effects) - {"save", "edit"}
        ):
            raise SettingsError("Stop. Verify live.prepare.shared staging, version, change and cleanup.")

    def __post_init__(self) -> None:
        if self.prepare:
            self._check_change(self.prepare)
        if bool(self.identity) != bool(self.state):
            raise SettingsError("Supply live.identity and live.state together.")
        if private(self.route) or not re.fullmatch(r"/[\w./:-]*", self.route):
            raise SettingsError("Use a non-sensitive path beginning with / for live.route.")
        if self.frame_origin and not re.fullmatch(r"https?://[\w.-]+(?::\d+)?", self.frame_origin):
            raise SettingsError("Use only the HTTP or HTTPS origin and optional port in live.frame_origin.")
        if self.comparison and self.comparison[0][1] == self.comparison[1][1]:
            raise SettingsError("Use two distinct observed values in live.comparison.")
        pairs = [self.account, self.agency, self.role, *self.component(), *self.row()]
        if self.release:
            pairs.append(self.release)
        if len(pairs) > 20 or len({p[0] for p in pairs}) != len(pairs):
            raise SettingsError("Use at most 20 live markers with distinct names.")
        for pair in pairs:
            if (
                not re.fullmatch(r"[#.]?[a-zA-Z_][\w-]{0,79}", pair[0])
                or private(pair[0])
                or not short_label(pair[1], r"[\w .:/-]{1,80}")
            ):
                raise SettingsError("Use safe, distinct live marker names and short non-sensitive values.")
