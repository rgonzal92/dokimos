"""Render Playwright's accessible tree. Keep its live references for one snapshot."""

import re
from typing import Any

from playwright.async_api import Locator, Page

from dokimos.core.sanitize import fence


class Snapshot:
    def __init__(self, page: Page):
        self.page = page
        self.refs: dict[str, tuple[str, str]] = {}
        self.frames: dict[str, str] = {}
        page.on("framenavigated", lambda _: self.clear())

    def clear(self) -> None:
        self.refs.clear()
        self.frames.clear()

    def root(self, scope: str | None) -> Page | Locator:
        if scope is None:
            return self.page
        if scope in self.frames:
            return self.page.get_by_ref(self.frames[scope]).content_frame.locator("body")
        if scope not in self.refs:
            raise ValueError("Unknown reference. Take a new snapshot.")
        return self.page.get_by_ref(scope)

    async def capture(self, intents: list[str], scope: str | None, max_lines: int) -> str:
        if not 1 <= max_lines <= 200:
            raise ValueError("Use 1 to 200 snapshot lines.")
        tree = await self.root(scope).aria_snapshot_json(mode="ai")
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
                    self.refs[ref] = role, name
                if role == "iframe" and children and isinstance(children[0], dict):
                    if match := re.match(r"f\d+", children[0].get("ref", "")):
                        self.frames[match[0]] = ref
                        ref += " " + match[0]
                # Text on input nodes can include the current password.
                if role not in {"textbox", "searchbox", "combobox", "spinbutton"}:
                    name = name or node.get("text", "")
                label = " ".join(name.split())[:160]
                flags = ("checked", "selected", "disabled", "expanded", "pressed", "required")
                states = "".join(f" [{key}={node[key]}]" for key in flags if key in node)
                lines.append(f"{indent}{ref} {role} {label}{states}".rstrip())
                walk(children, depth + 1)

        walk(tree)
        if len(lines) > max_lines:
            hidden = lines[max_lines - 1 :]
            hint = next((m[0] for s in hidden if (m := re.search(r"\b(?:f\d+)?e\d+\b", s))), "<ref>")
            lines[max_lines - 1 :] = [f"... (+{len(hidden)} lines, pass scope='{hint}' to drill in)"]
        return fence("\n".join(lines), max_lines)
