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
            or re.search(r"[<>{}]", name)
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
        if not self._local(role, name) or not self.code.current(cfg.repos):
            raise ReadOnlyAttempt

    def _local(self, role: str, name: str) -> bool:
        text = self.code.text
        event = {"click": "Click", "fill": "Change", "select": "Change", "press": "KeyDown"}[self.op]
        handler = (
            rf"on{event}=\{{(?:\(\w*\)|\w+)\s*=>\s*set"
            r"(?:Tab|Filter|Search|Query|Region|Modal|Dialog|Details)"
            r'\((?:[\w.]+|"[\w -]+"|\x27[\w -]+\x27)\)\}'
        )
        attr = r"""(?: [\w-]+=(?:"[\w -]*"|'[\w -]*'))*"""
        tag = {"tab": "button", "button": "button", "searchbox": "input", "combobox": "select"}[role]
        body = {
            "button": rf">{re.escape(name)}</button>",
            "input": r" ?/?>",
            "select": r">(?:<option>[^<>{}]*</option>)*</select>",
        }[tag]
        if _WRITES.search(text) or not re.fullmatch(rf"<{tag}{attr} {handler}{attr}{body}", text):
            return False
        attrs = re.findall(r""" ([\w-]+)=["']([^"']*)["']""", text)
        values = dict(attrs)
        return (
            len(values) == len(attrs)
            and values.keys() <= {"type", "role", "aria-label", "aria-haspopup", "id", "className"}
            and values.get("role", "button" if tag == "button" else role) == role
            and values.get("aria-label", name if tag == "button" else "") == name
        )
