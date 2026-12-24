"""Bind one local UI action to the exact reviewed frontend source and named control."""

import re
from typing import Literal

import msgspec

from dokimos.core.config import SourceLine, WorkspaceConfig
from dokimos.core.models import Act, opt_str
from dokimos.core.report._env import ReadOnlyAttempt

_WRITES = re.compile(
    "save|submit|edit|create|update|delete|remove|send|command|publish|dispatch|apply|confirm|approve|pay|start|stop|reset|unlock|invite|upload",
    re.I,
)
_ROLES = {
    "click": {"tab", "button"},
    "fill": {"searchbox"},
    "select": {"combobox"},
    "press": {"tab", "searchbox"},
}


class Navigation(msgspec.Struct, frozen=True, forbid_unknown_fields=True):
    path: str
    op: Literal["click", "fill", "select", "press"]
    target: str
    code: SourceLine

    def check(self, cmd: Act, cfg: WorkspaceConfig) -> None:
        prefix, _, rest = self.target.partition(":")
        role, _, name = rest.partition(":")
        if (
            prefix != "role"
            or role not in _ROLES[self.op]
            or not name.strip()
            or _WRITES.search(name)
            or not self.path.startswith("/")
            or len(cmd.steps) != 1
            or cmd.burst
        ):
            raise ReadOnlyAttempt
        step = cmd.steps[0]
        if (
            step.op != self.op
            or step.target != self.target
            or opt_str(step.scope) is not None
            or opt_str(step.save_as) is not None
            or self.op == "press"
            and step.value not in ("ArrowLeft", "ArrowRight", "Escape")
        ):
            raise ReadOnlyAttempt
        if not self._local(name) or not self.code.current(cfg.repos):
            raise ReadOnlyAttempt

    def _local(self, name: str) -> bool:
        text = self.code.text
        event = {"click": "Click", "fill": "Change", "select": "Change", "press": "KeyDown"}[self.op]
        return bool(
            name in text
            and text.startswith(("<button ", "<select ", "<input "))
            and len(re.findall(r"\bon[A-Z]\w*=", text)) == 1
            and not re.search(r"\.\.\.|fetch\(|axios|XMLHttpRequest|WebSocket|sendBeacon", text)
            and not _WRITES.search(text)
            and re.search(
                rf"on{event}=\{{\(?\w*\)?\s*=>\s*set"
                r"(?:Tab|Filter|Search|Query|Region|Modal|Dialog|Details)"
                r'\((?:[\w.]+|"[\w -]+"|\x27[\w -]+\x27)\)\}',
                text,
            )
        )
