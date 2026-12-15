"""Render Playwright's accessible tree. Keep its live references for one snapshot."""

import asyncio
import re
from collections.abc import Iterator
from typing import Any, NamedTuple

from playwright.async_api import Error, Locator, Page

from dokimos.browser.fields import FieldPin
from dokimos.core.config import FieldRule
from dokimos.core.sanitize import evidence_text, fence, mask


class _Token(NamedTuple):
    ref: str
    role: str
    name: str
    frame: str


def _matches(query: str, label: str) -> bool:
    return any(query in part for part in label.casefold().split("[masked]"))


class Snapshot:
    def __init__(self, page: Page, generations: Iterator[int], rule: FieldRule | None = None):
        self.generations = generations
        self.rule = rule
        self.pin: FieldPin | None = None
        self.numbers: dict[int, str] = {}
        self.cleanup: set[asyncio.Task[None]] = set()
        self.tokens: dict[int, _Token] = {}
        self.page = page
        self.refs: dict[str, tuple[str, str]] = {}
        self.frames: dict[str, str] = {}
        self.rows: list[str] = []
        self.cursor: str | None = None
        self.generation = ""
        self.previous = ""
        self.reason = "unknown"
        self.cancelled: str | None = None
        page.on("framenavigated", lambda _: self.clear())

    def clear(self, reason: str = "frame navigated") -> None:
        self.release()
        self.numbers.clear()
        if self.generation:
            self.previous, self.reason = self.generation, reason
            self.generation = ""
        self.tokens.clear()
        self.rows.clear()
        self.cursor = None
        self.refs.clear()
        self.frames.clear()

    def release(self) -> None:
        if self.pin:
            task = asyncio.create_task(self.pin.dispose())
            self.cleanup.add(task)
            task.add_done_callback(self.cleanup.discard)
            self.pin = None

    async def close(self) -> None:
        self.clear()
        if self.cleanup:
            await asyncio.gather(*self.cleanup)

    def invalid(self, token: str, *, cursor: bool = False) -> ValueError:
        generation = token.partition(":")[0]
        current = generation == self.generation and bool(generation)
        reason = self.reason if generation and generation == self.previous else "unknown"
        if cursor:
            if current:
                reason = "cancelled by action" if token == self.cancelled else "consumed or unlisted"
            return ValueError(f"Invalid cursor ({reason}). Use newest cursor alone or take a new snapshot.")
        if current:
            return ValueError("Unlisted token. Use an emitted ref or the separate scope beside iframe.")
        return ValueError(f"Stale reference ({reason}). Take a new snapshot.")

    def root(self, scope: str | None) -> Page | Locator:
        if scope is None:
            return self.page
        if scope in self.frames:
            return self.page.get_by_ref(self.frames[scope]).content_frame.locator("body")
        if scope not in self.refs:
            if not scope.strip():
                raise ValueError("Omit scope for the main page or use a current frame or subtree.")
            raise self.invalid(scope)
        return self.page.get_by_ref(scope.split(":")[1])

    async def capture(
        self,
        intents: list[str],
        scope: str | None,
        max_lines: int,
        cursor: str | None,
        find: str | None = None,
    ) -> str:
        if not 1 <= max_lines <= 200:
            raise ValueError("Use 1 to 200 snapshot lines.")
        if find is not None and not 1 <= len(find.strip()) <= 80:
            raise ValueError("Use 1 to 80 nonblank characters for find.")
        if cursor is None:
            await self._render(intents, scope, (find or "").strip().casefold())
        elif scope is not None or find is not None:
            raise ValueError("Invalid cursor combination. Use cursor alone.")
        elif cursor != self.cursor:
            raise self.invalid(cursor, cursor=True)
        start = int(cursor.split(":")[1]) if cursor else 0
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
            footer = f"next={self.cursor}"
            if max_lines == 1:
                body[0] += " … " + footer
            else:
                body.append(footer)
        for index in range(start, end):
            if token := self.tokens.pop(index, None):
                self._register(token)
        result = fence("\n".join(body), max_lines)
        if pin := self.pin:
            try:
                async with asyncio.timeout(1):
                    if not await pin.valid() or pin is not self.pin:
                        self.release()
                    else:
                        pin.delivered.update(self.numbers[i] for i in range(start, end) if i in self.numbers)
            except (Error, TimeoutError):
                self.release()
        return result

    def _register(self, token: _Token) -> None:
        self.refs[token.ref] = token.role, token.name
        if token.frame:
            self.frames[token.frame] = token.ref.partition(":")[2]

    async def _render(self, intents: list[str], scope: str | None, query: str) -> None:
        generation = next(self.generations)
        if generation > 9_999_999_999_999:
            self.clear("exhausted")
            raise ValueError("Snapshot generations exhausted. Reconnect.")
        root = self.root(scope)
        pin = await FieldPin.capture(self.page, self.rule) if self.rule else None
        try:
            tree = await root.aria_snapshot_json(mode="ai")
        except BaseException:
            if pin:
                await pin.dispose()
            raise
        self.clear("tree replaced")
        self.generation = f"s{generation}"
        self.pin = pin
        for node in tree:
            self._walk(node, 0, query)
        if query and not self.rows:
            self.rows.append("No match in this accessible view. Check scope or try an unfiltered snapshot.")
        elif intents and not query:
            line = "Cached (effects unknown): " + ", ".join(intents[:25])
            self.rows.insert(1, evidence_text(" ".join(line.splitlines()))[:500])
            self.numbers = {i + int(i >= 1): ref for i, ref in self.numbers.items()}

    def _walk(self, node: Any, depth: int, query: str) -> None:
        indent = "  " * min(depth, 6)
        if isinstance(node, str):
            label = evidence_text(" ".join(node.split()))[:160]
            if _matches(query, label):
                self.rows.append(indent + label)
            return
        role, name = node["role"], node.get("name", "")
        children = node.get("children", [])
        field = role in {"textbox", "searchbox", "combobox", "spinbutton"}
        label = name if field else name or node.get("text", "")
        label = evidence_text(" ".join(label.split()))[:160]
        raw = node.get("ref", "")
        ref = f"{self.generation}:{raw}" if raw else ""
        frame = ""
        if ref and role == "iframe" and children and isinstance(children[0], dict):
            if match := re.match(r"f\d+", children[0].get("ref", "")):
                frame = f"{self.generation}:{match[0]}"
        flags = ("checked", "selected", "disabled", "expanded", "pressed", "required")
        states = "".join(f" [{key}={node[key]}]" for key in flags if key in node)
        prefix = f"{ref} {frame}" if frame else ref
        index = len(self.rows)
        self.rows.append(f"{indent}{prefix} {role} {label}{states}".rstrip()[:500])
        for child in children:
            if not (field and isinstance(child, str)):
                self._walk(child, depth + 1, query)
        if len(self.rows) == index + 1 and query not in role.casefold() and not _matches(query, label):
            self.rows.pop()
        elif ref:
            if self.pin and role == "spinbutton":
                self.numbers[index] = ref
            token = _Token(ref, role, name if mask(name) == name else "", frame)
            if query:
                # Only make a filtered token usable when its row is delivered.
                self.tokens[index] = token
            else:
                self._register(token)
