"""Render Playwright's accessible tree. Keep live refs and field pins internal to one snapshot."""

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import suppress
from typing import Any, NamedTuple

from playwright.async_api import ElementHandle, Error, Frame, JSHandle, Locator, Page

from dokimos.browser import _refs as refs
from dokimos.browser._discovery import Discovery, panel
from dokimos.browser.field_state import FieldPin
from dokimos.core.config import FieldRule
from dokimos.core.models import Act, FieldState, MacroStep, opt_str
from dokimos.core.models import Snapshot as SnapshotRequest
from dokimos.core.sanitize import PRIVATE, evidence_text, fence, mask, private


class _Token(NamedTuple):
    ref: str
    role: str
    name: str
    frame: str


def _validate_find(find: str | None) -> None:
    if find is not None and not 1 <= len(find.strip()) <= 80:
        raise ValueError("Use 1 to 80 nonblank characters for find.")


def _matches(query: str, label: str) -> bool:
    return any(query in part for part in label.casefold().split("[masked]"))


_FILL_PROBE = r"""(el, [value, pattern]) => {
    const sensitive = new RegExp(pattern, 'i');
    const eligible = () => el.isConnected &&
        el.matches('textarea,input:is([type=text],[type=search],[type=number],:not([type]))') &&
        !el.closest('[data-private],[data-sensitive]') &&
        !sensitive.test([el.id, el.name, el.placeholder, el.getAttribute('aria-label'),
            el.getAttribute('data-testid'), ...Array.from(el.labels || [], label => label.textContent)]
            .join(' ')) &&
        ['', 'off'].includes(el.autocomplete);
    if (!eligible()) return null;
    return (target, check) => {
        if (target !== el || !eligible()) return null;
        if (check === 'retained') return el.value === value;
        const invalid = el.getAttribute('aria-invalid');
        if (invalid && invalid !== 'false' && invalid !== 'true') return check === 'invalid';
        const failed = invalid === 'true' || !el.validity.valid;
        return failed === (check === 'invalid');
    };
}"""


class RejectedReference(ValueError):
    pass


class Snapshot:
    def __init__(self, page: Page, generations: Iterator[int]):
        self.discovery = Discovery()
        self.page, self._generations = page, generations
        self._scrolls = 0
        self._fill_run: str | None = None
        self._fills: list[JSHandle] = []
        self._pin: FieldPin | None = None
        self._delivered: set[str] = set()
        self._cleanup: set[asyncio.Task[None]] = set()
        self._tokens: dict[int, _Token] = {}
        self._refs: dict[str, tuple[str, str]] = {}
        self._identity: dict[str, int] = {}
        self._frames: dict[str, str] = {}
        self._rows: list[str] = []
        self._cursor: str | None = None
        self._cancelled: str | None = None
        self._generation, self._previous, self._reason = "", "", "unknown"
        self._navigated_since_snapshot = False
        self._documents: dict[Frame, JSHandle] = {}
        self._navigated: set[Frame] = set()
        page.on("framenavigated", self._navigated.add)
        page.on("framedetached", self._detach)

    def _detach(self, frame: Frame) -> None:
        self._navigated.discard(frame)
        self._documents.pop(frame, None)
        self.clear_fills()
        self.clear()

    async def check_documents(self) -> None:
        """Keep Refs on history updates while rejecting replaced documents (ADR-0004)."""
        while self._navigated:
            self._navigated_since_snapshot = True
            frame = self._navigated.pop()
            if handle := self._documents.get(frame):
                try:
                    if await handle.evaluate("doc => doc === document"):
                        continue
                except asyncio.CancelledError:
                    self._navigated.add(frame)
                    raise
                except Error:
                    pass
            self._documents.pop(frame, None)
            self.clear_fills()
            if frame == self.page.main_frame:
                self._scrolls = 0
            self.clear()

    async def scroll(self, target: ElementHandle | str | None) -> None:
        if self._scrolls >= 5:
            raise ValueError("Five-scroll limit reached. Report remaining rows as unknown.")
        if isinstance(target, ElementHandle):
            await target.evaluate(
                "el => el.scrollIntoView({block:'center',inline:'center',behavior:'instant'})"
            )
        else:
            root = self.root(target, allow_iframe_owner=False)
            moved = await root.evaluate("""el => {
                const frame = el === document.body;
                const box = frame ? document.scrollingElement : el;
                if (!box || (!frame && !['auto','scroll'].includes(getComputedStyle(box).overflowY)))
                    return false;
                const prior = box.scrollTop;
                box.scrollBy({top: box.clientHeight, behavior: 'instant'});
                return box.scrollTop > prior;
            }""")
            if not moved:
                raise ValueError("No scroll movement. Check the region or end of content.")
            self.clear("scrolled")
        self._scrolls += 1

    def begin_fill_batch(self, run_id: str) -> None:
        if run_id == "local" or run_id != self._fill_run:
            self.clear_fills()
        self._fill_run = run_id

    async def fill(self, target: Locator, value: str) -> None:
        element = await target.element_handle(timeout=4000)
        try:
            await element.fill(value)
            if not private(value) and mask(value) == value and len(value) <= 1000:
                with suppress(Error):
                    frame = await element.owner_frame()
                    if frame is None:
                        return
                    if frame not in self._documents:
                        self._documents[frame] = await frame.evaluate_handle("document")
                    probe = await element.evaluate_handle(_FILL_PROBE, [value, PRIVATE.pattern])
                    if await probe.evaluate("probe => probe !== null"):
                        self._fills.append(probe)
                        if len(self._fills) > 20:
                            await self._fills.pop(0).dispose()
                    else:
                        await probe.dispose()
            else:
                self.clear_fills()
        finally:
            await element.dispose()

    async def check_fill(self, target: Locator, check: str) -> bool:
        with suppress(Error):
            element = await target.element_handle(timeout=500)
            try:
                for probe in reversed(self._fills):
                    with suppress(Error):
                        result = await element.evaluate(
                            "(el, [probe, check]) => probe(el, check)", [probe, check]
                        )
                        if result is not None:
                            return bool(result)
            finally:
                await element.dispose()
        raise ValueError("UI check unavailable. Fill this control in the current run first.")

    def clear_fills(self) -> None:
        for probe in self._fills:
            task = asyncio.create_task(self._dispose_fill(probe))
            self._cleanup.add(task)
            task.add_done_callback(self._cleanup.discard)
        self._fills.clear()

    @staticmethod
    async def _dispose_fill(probe: JSHandle) -> None:
        with suppress(Error):
            await probe.dispose()

    def describe_root(self, scope: str | None, target: str | None = None) -> str:
        if (target or "") in self._refs or ":" not in (target or ""):
            return "referenced or saved root"
        if scope in self._frames:
            return "frame"
        return "subtree" if scope else "main page"

    def cancel_cursor(self) -> None:
        self._cancelled, self._cursor = self._cursor, None

    def clear(self, reason: str = "frame navigated") -> None:
        if reason != "tree replaced":
            self.discovery = Discovery()
        self.release_pin()
        self._identity.clear()
        if self._generation:
            self._previous, self._reason = self._generation, reason
            self._generation = ""
        for box in (self._delivered, self._tokens, self._rows, self._refs, self._frames):
            box.clear()
        self._cursor = None

    def release_pin(self) -> None:
        if self._pin:
            task = asyncio.create_task(self._pin.dispose())
            self._cleanup.add(task)
            task.add_done_callback(self._cleanup.discard)
            self._pin = None

    async def close(self) -> None:
        with suppress(AttributeError, Error):
            self.page.remove_listener("framenavigated", self._navigated.add)
            self.page.remove_listener("framedetached", self._detach)
        for handle in self._documents.values():
            with suppress(Error):
                await handle.dispose()
        self._documents.clear()
        self.clear_fills()
        self.clear()
        if self._cleanup:
            await asyncio.gather(*self._cleanup)

    def _invalid(self, token: str, *, cursor: bool = False) -> ValueError:
        generation = refs.split(token)[0]
        current = generation == self._generation and bool(generation)
        reason = self._reason if generation and generation == self._previous else "unknown"
        if cursor:
            if current:
                reason = "cancelled by action" if token == self._cancelled else "consumed or unlisted"
            return ValueError(f"Invalid cursor ({reason}). Use newest cursor alone or take a new snapshot.")
        status = f"Current snapshot={self._generation or 'none'}."
        if current:
            return RejectedReference(f"Unlisted token. {status} Use a listed ref or the scope beside iframe.")
        return RejectedReference(f"Stale reference ({reason}). {status} Take a new snapshot.")

    async def qualify(self, cmd: Act) -> Act:
        cmd = refs.qualify(cmd)
        _validate_find(cmd.find)
        await self.check_documents()
        await self.validate(cmd.steps, cmd.scope)
        return cmd

    async def validate(self, steps: list[MacroStep], scope: str | None = None) -> None:
        required = set()
        optional: set[str] = set()
        if scope is not None:
            self.root(scope)
            required.add(scope)
        for step in steps:
            sub = opt_str(step.scope)
            if sub is not None:
                self.root(sub, allow_iframe_owner=step.op == "eval")
                required.add(sub)
            target = step.target or ""
            if step.op == "field_state" and target not in self._refs:
                raise self._invalid(target)
            if step.op not in ("goto", "eval", "field_state") and self.resolve_ref(target, sub):
                (optional if refs.absence(step) else required).add(target)
        if required or optional:
            await self._verify(required, optional)

    async def _verify(self, required: set[str], optional: set[str]) -> None:
        live = refs.identities(await self.page.aria_snapshot_json(mode="ai"))
        await self.check_documents()
        for ref in required | optional:
            raw = self._frames.get(ref, refs.split(ref)[1])
            if ref not in self._frames and ref not in self._refs:
                raise self._invalid(ref)
            if (raw in live or ref in required) and (raw not in live or live[raw] != self._identity.get(raw)):
                raise RejectedReference(
                    f"Stale reference (changed). Current snapshot={self._generation}. Take a new snapshot."
                )

    def main_ref(self, target: str) -> bool:
        return target in self._refs and refs.split(target)[1].startswith("e")

    async def live_root(self, snapshot_id: str, frame: str) -> Locator:
        if (
            not snapshot_id
            or snapshot_id != self._generation
            or self._navigated_since_snapshot
            or self._navigated
        ):
            raise self._invalid(snapshot_id)
        if not frame:
            return self.page.locator("body")
        await self.validate([], frame)
        owner = self._frames.get(frame)
        if not owner or not await self.page.get_by_ref(owner).is_visible():
            raise self._invalid(frame)
        return self.page.get_by_ref(owner).content_frame.locator("body")

    def resolve_ref(self, target: str, scope: str | None) -> tuple[Locator, str, str] | None:
        if target in self._refs:
            if scope is not None:
                raise ValueError("Use the reference alone. It already includes its scope.")
            role, name = self._refs[target]
            return self.page.get_by_ref(refs.split(target)[1]), role, name
        if refs.REF_TOKEN.fullmatch(target):
            if target in self._frames:
                raise ValueError("Put the frame in steps[i].scope and use an explicit selector.")
            raise self._invalid(target)
        return None

    def root(self, scope: str | None, *, allow_iframe_owner: bool = True) -> Page | Locator:
        if scope is None:
            return self.page
        if scope in self._frames:
            return self.page.get_by_ref(self._frames[scope]).content_frame.locator("body")
        if scope not in self._refs:
            if not scope.strip():
                raise ValueError("Omit scope for the main page or use a current frame or subtree.")
            if not refs.REF_TOKEN.fullmatch(scope):
                raise ValueError(
                    "Unsupported scope. Use a frame or subtree ref with snapshot_id, or omit scope."
                )
            raise self._invalid(scope)
        if not allow_iframe_owner and self._refs[scope][0] == "iframe":
            raise ValueError("Iframe owner. Use the separate frame scope beside iframe.")
        return self.page.get_by_ref(refs.split(scope)[1])

    async def observe_field(
        self,
        target: str,
        read_rule: Callable[[], FieldRule | None],
        *,
        check: Callable[[], Awaitable[None]],
    ) -> FieldState | None:
        self.cancel_cursor()
        pin = self._pin
        try:
            await check()
            if pin and target in self._delivered and read_rule() == pin.rule:
                async with asyncio.timeout(3):
                    observed = await pin.observe(refs.split(target)[1])
                await check()
                if pin is self._pin and read_rule() == pin.rule:
                    return observed
        except (Error, OSError, ValueError, TypeError, TimeoutError, KeyError):
            pass
        self.release_pin()
        return None

    async def capture(self, cmd: SnapshotRequest, intents: list[str], rule: FieldRule | None = None) -> str:
        scope, cursor, find = cmd.scope, cmd.cursor, cmd.find
        # A cursor already names its snapshot, so snapshot_id is ignored and the cursor rules apply.
        if cursor is None:
            scope = refs.qualify_ref(scope, cmd.snapshot_id)
        if not 1 <= cmd.max_lines <= 200:
            raise ValueError("Use 1 to 200 snapshot lines.")
        _validate_find(find)
        broaden = bool(cursor is None and not scope and find and self.discovery.dirty)
        if broaden:
            scope = find = None
        if cursor is None:
            await self._render(intents, scope, (find or "").strip().casefold(), rule)
            await self.discovery.describe(self.page, self._rows, not scope and not find)
        elif scope is not None or find is not None:
            raise ValueError("Invalid cursor combination. Use cursor alone.")
        elif cursor != self._cursor:
            raise self._invalid(cursor, cursor=True)
        result, rows = self._slice(cursor, cmd.max_lines)
        await self._deliver(rows)
        if broaden:
            result += "\nUnfiltered after view change. Recheck the target."
        result += "" if cursor else self.discovery.hint
        if cursor and not self._cursor and self.discovery.full:
            result += (
                "\nScan complete for mounted accessible rows. Check footers, portals and deferred content."
            )
        if (scope or find) and len(self.page.frames) > 1:
            result += "\nFiltered. Before acting, take an unfiltered browser_snapshot. Drop old scopes."
        return result

    def _slice(self, cursor: str | None, max_lines: int) -> tuple[str, range]:
        start = end = int(refs.split(cursor)[1]) if cursor else 0
        size = 0
        while end < len(self._rows) and end - start < max_lines:
            size += len(self._rows[end]) + 1
            if size > 5900:
                break
            end += 1
        body = self._rows[start:end]
        self._cursor = None
        if end < len(self._rows):
            if max_lines > 1 and len(body) == max_lines:
                body.pop()
                end -= 1
            self._cursor = f"{self._generation}:{end}"
            footer = f"next={self._cursor}"
            if max_lines == 1:
                body[0] += " … " + footer
            else:
                body.append(footer)
        result = f"snapshot={self._generation}\n" + fence("\n".join(body), max_lines)
        return result, range(start, end)

    async def _deliver(self, rows: range) -> None:
        numbers = []
        for index in rows:
            if token := self._tokens.pop(index, None):
                self._refs[token.ref] = token.role, token.name
                if token.frame:
                    self._frames[token.frame] = refs.split(token.ref)[1]
                if token.role == "spinbutton":
                    numbers.append(token.ref)
        if numbers and (pin := self._pin):
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(1):
                    if await pin.valid() and pin is self._pin:
                        self._delivered.update(numbers)
                        return
            self.release_pin()

    async def _render(
        self, intents: list[str], scope: str | None, query: str, rule: FieldRule | None
    ) -> None:
        generation = next(self._generations)
        if generation > 9_999_999_999_999:
            self.clear("exhausted")
            raise ValueError("Snapshot generations exhausted. Reconnect.")
        await self.validate([], scope)
        root = await panel(self.root(scope)) if scope in self._refs else self.root(scope)
        for frame in self.page.frames:
            if frame not in self._documents:
                self._documents[frame] = await frame.evaluate_handle("document")
        pin = await FieldPin.capture(self.page, rule) if rule else None
        try:
            tree = await root.aria_snapshot_json(mode="ai")
            identity = refs.identities(
                tree if scope is None else await self.page.aria_snapshot_json(mode="ai")
            )
        except BaseException:
            if pin:
                await pin.dispose()
            raise
        self.clear("tree replaced")
        self._generation = f"s{generation}"
        self._navigated_since_snapshot = False
        self._pin = pin
        self._identity = identity
        for node in tree:
            self._walk(node, 0, query)
        if query and not self._rows:
            self._rows.append(
                "No match in this accessible view. This never proves absence. Scan unfiltered to the end."
            )
        elif intents and not query:
            line = "Cached (effects unknown): " + ", ".join(intents[:25])
            self._rows.insert(1, evidence_text(" ".join(line.splitlines()))[:500])
            self._tokens = {i + int(i >= 1): token for i, token in self._tokens.items()}

    def _walk(self, node: Any, depth: int, query: str) -> None:
        indent = "  " * min(depth, 6)
        if isinstance(node, str):
            label = evidence_text(" ".join(node.split()))[:160]
            if _matches(query, label):
                self._rows.append(indent + label)
            return
        role, name = node["role"], node.get("name", "")
        children = node.get("children", [])
        field = role in {"textbox", "searchbox", "combobox", "spinbutton"}
        label = name if field else name or node.get("text", "")
        label = evidence_text(" ".join(label.split()))[:160]
        raw = node.get("ref", "")
        ref = f"{self._generation}:{raw}" if raw else ""
        frame = short = ""
        if ref and role == "iframe" and children and isinstance(children[0], dict):
            if match := re.match(r"f\d+", children[0].get("ref", "")):
                frame, short = f"{self._generation}:{match[0]}", match[0]
        flags = ("checked", "selected", "disabled", "expanded", "pressed", "required", "invalid")
        states = "".join(f" [{key}={node[key]}]" for key in flags if key in node)
        prefix = f"{raw} {short}" if short else raw
        index = len(self._rows)
        self._rows.append(f"{indent}{prefix} {role} {label}{states}".rstrip()[:500])
        for child in children:
            if not (field and isinstance(child, str)):
                self._walk(child, depth + 1, query)
        if len(self._rows) == index + 1 and query not in role.casefold() and not _matches(query, label):
            self._rows.pop()
        elif ref:
            self._tokens[index] = _Token(ref, role, name if mask(name) == name else "", frame)
