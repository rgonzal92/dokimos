"""Render Playwright's accessible tree. Keep its live references for one snapshot."""

import re
from itertools import count
from typing import Any

from playwright.async_api import Locator, Page

from dokimos.core.sanitize import evidence_text, fence, mask

_GENERATION = count(1)


class Snapshot:
    def __init__(self, page: Page):
        self.page = page
        self.refs: dict[str, tuple[str, str]] = {}
        self.frames: dict[str, str] = {}
        self.rows: list[str] = []
        self.cursor: str | None = None
        page.on("framenavigated", lambda _: self.clear())

    def clear(self) -> None:
        self.rows.clear()
        self.cursor = None
        self.refs.clear()
        self.frames.clear()

    def root(self, scope: str | None) -> Page | Locator:
        if scope is None:
            return self.page
        if scope in self.frames:
            return self.page.get_by_ref(self.frames[scope]).content_frame.locator("body")
        if scope not in self.refs:
            raise ValueError("Stale reference. Take a new snapshot.")
        return self.page.get_by_ref(scope.split(":")[1])

    async def capture(self, intents: list[str], scope: str | None, max_lines: int, cursor: str | None) -> str:
        if not 1 <= max_lines <= 200:
            raise ValueError("Use 1 to 200 snapshot lines.")
        start = 0
        if cursor is not None:
            if scope is not None or cursor != self.cursor:
                raise ValueError("Invalid cursor. Take a new snapshot.")
            start = int(cursor.split(":")[1])
        else:
            await self._render(intents, scope)
        end = start
        size = 0
        while end < len(self.rows) and end - start < max_lines:
            size += len(self.rows[end]) + 1
            if size > 5900:
                break
            end += 1
        body = self.rows[start:end]
        self.cursor = None
        if end < len(self.rows):
            if max_lines > 1 and len(body) == max_lines:
                body.pop()
                end -= 1
            self.cursor = f"{self.generation}:{end}"
            hint = re.search(r"s\d+:(?:f\d+)?e\d+\b", self.rows[end])
            footer = (f"pass scope='{hint[0]}' or " if hint else "") + f"next={self.cursor}"
            if max_lines == 1:
                body[0] += " … " + footer
            else:
                body.append(footer)
        return fence("\n".join(body), max_lines)

    async def _render(self, intents: list[str], scope: str | None) -> None:
        tree = await self.root(scope).aria_snapshot_json(mode="ai")
        self.generation = f"s{next(_GENERATION)}"
        self.clear()
        lines = ["Cached: " + ", ".join(intents[:25])] if intents else []

        def walk(nodes: list[Any], depth: int = 0) -> None:
            for node in nodes:
                indent = "  " * min(depth, 6)
                if isinstance(node, str):
                    lines.append(indent + " ".join(node.split())[:160])
                    continue
                ref, role, name = node.get("ref", ""), node["role"], node.get("name", "")
                children = node.get("children", [])
                if ref:
                    raw = ref
                    ref = f"{self.generation}:{raw}"
                    self.refs[ref] = role, name if mask(name) == name else ""
                if ref and role == "iframe" and children and isinstance(children[0], dict):
                    if match := re.match(r"f\d+", children[0].get("ref", "")):
                        token = f"{self.generation}:{match[0]}"
                        self.frames[token] = raw
                        ref += " " + token
                # Text on input nodes can include the current password.
                if role not in {"textbox", "searchbox", "combobox", "spinbutton"}:
                    name = name or node.get("text", "")
                label = " ".join(name.split())[:160]
                flags = ("checked", "selected", "disabled", "expanded", "pressed", "required")
                states = "".join(f" [{key}={node[key]}]" for key in flags if key in node)
                lines.append(f"{indent}{ref} {role} {label}{states}".rstrip())
                walk(children, depth + 1)

        walk(tree)
        self.rows = [evidence_text(" ".join(line.splitlines()))[:500] for line in lines]
