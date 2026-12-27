"""Render Playwright's accessible tree. Keep live refs internal to one snapshot."""

import re
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, NamedTuple

from playwright.async_api import ElementHandle, Frame, Locator, Page

from dokimos.browser._discovery import Discovery, panel
from dokimos.browser._documents import DocumentWatch
from dokimos.browser._field_state import FieldTracker
from dokimos.browser._refs import FIELDS, PASSIVE, Identities, first_ref, ref_hint
from dokimos.core.models import (
    ABSENCE_REF_HINT,
    REF_TOKEN,
    Act,
    MacroStep,
    absence,
    opt_str,
    qualify,
    qualify_ref,
    split_ref,
)
from dokimos.core.models import Snapshot as SnapshotRequest
from dokimos.core.sanitize import evidence_text, fence, mask


class _Token(NamedTuple):
    ref: str
    role: str
    name: str
    frame: str
    label: str


class _Query(NamedTuple):
    """What one capture reads, after a broad view change may have dropped its filters."""

    generation: str
    scope: str | None
    find: str
    broadened: bool


def _validate_find(find: str | None) -> None:
    if find is not None and not 1 <= len(find.strip()) <= 80:
        raise ValueError("Use 1 to 80 nonblank characters for find.")


def _matches(query: str, label: str) -> bool:
    return any(query in part for part in label.casefold().split("[masked]"))


class Snapshot:
    def __init__(
        self, page: Page, generations: Iterator[int], fields: FieldTracker, documents: DocumentWatch
    ) -> None:
        self._discovery = Discovery()
        self.page, self._generations = page, generations
        self._fields, self.documents = fields, documents
        self._scrolls = 0
        self._tokens: dict[int, _Token] = {}
        self._refs: dict[str, _Token] = {}
        self._tree: list[Any] = []
        self._identity = self._live = Identities([])
        self._frames: dict[str, str] = {}
        self._rows: list[str] = []
        self._cursors: dict[str, int] = {}
        self._cancelled: set[str] = set()
        self._generation, self._previous, self._reason = "", "", "unknown"
        documents.on_replaced = self._forget

    def _forget(self, frame: Frame) -> None:
        if frame == self.page.main_frame:
            self._scrolls = 0
        self.reset()

    def _require_scroll(self) -> None:
        if self._scrolls >= 5:
            raise ValueError("Five-scroll limit reached. Report remaining rows as unknown.")

    async def scroll_region(self, scope: str | None) -> None:
        """Scroll one region down a page. Its rows may change, so its Refs end."""
        self._require_scroll()
        moved = await self.root(scope, allow_iframe_owner=False).evaluate("""el => {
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

    async def reveal_element(self, target: ElementHandle) -> None:
        """Center a checkpoint's control and keep the current Refs."""
        self._require_scroll()
        await target.evaluate("el => el.scrollIntoView({block:'center',inline:'center',behavior:'instant'})")
        self._scrolls += 1

    def begin_batch(self, steps: list[MacroStep]) -> None:
        """Cancel cursors unless every step only reads."""
        if any(step.op not in PASSIVE for step in steps):
            self.cancel_cursors()

    def note_steps(self, steps: list[MacroStep]) -> None:
        self._discovery.dirty |= any(step.op not in PASSIVE for step in steps)

    async def enter(self, target: str, value: str, write: Callable[[], Awaitable[str | None]]) -> None:
        raw = split_ref(target)[1] if target in self._refs else ""
        await self._identity.enter(raw, value, self._tree, write)

    async def read(self) -> list[Any]:
        """Return the page's tree, which the record guard must see whether or not a Ref still holds."""
        tree: list[Any] = await self.page.aria_snapshot_json(mode="ai")
        self._live, self._tree = Identities(tree), tree
        return tree

    def describe_root(self, scope: str | None, target: str | None = None) -> str:
        if (target or "") in self._refs or ":" not in (target or ""):
            return "referenced or saved root"
        if scope in self._frames:
            return "frame"
        return "subtree" if scope else "main page"

    @property
    def has_refs(self) -> bool:
        return bool(self._refs)

    def is_current(self, text: str) -> bool:
        return bool(self._generation) and text.startswith(f"snapshot={self._generation}\n")

    def ref_hint(self, role: str | None, name: str) -> str:
        return ref_hint(
            {ref: t.label for ref, t in self._refs.items() if role is None or t.role == role}, name
        )

    def cancel_cursors(self) -> None:
        self._cancelled.update(self._cursors)
        self._cursors.clear()

    def reset(self, reason: str = "frame navigated") -> None:
        """Drop fill checks and Refs."""
        self._fields.reset()
        self.clear(reason)

    def clear(self, reason: str = "frame navigated") -> None:
        """Drop Refs but keep fill checks."""
        if reason != "tree replaced":
            self._discovery = Discovery()
        self._fields.clear_pin()
        self._identity = Identities([])
        if self._generation:
            self._previous, self._reason = self._generation, reason
            self._generation = ""
        for box in (self._tokens, self._rows, self._refs, self._frames, self._cursors):
            box.clear()
        self._cancelled.clear()

    def _invalid(
        self, token: str, *, cursor: bool = False, reason: str = "", absent: bool = False
    ) -> ValueError:
        generation = split_ref(token)[0]
        current = generation == self._generation and bool(generation)
        known = bool(generation) and generation == self._previous
        reason = reason or (self._reason if known else "unknown")
        newest = max(self._cursors, key=self._cursors.__getitem__, default="")
        if cursor:
            if current:
                reason = "cancelled by action" if token in self._cancelled else "never issued"
            hint = f"Newest cursor={newest}. Use it alone or take" if newest else "Take"
            return ValueError(f"Invalid cursor ({reason}). {hint} a new snapshot.")
        status = f"Current snapshot={self._generation or 'none'}."
        if current:
            hint = "Use a listed ref or the scope beside iframe."
            if any(token in (row.ref, row.frame) for row in self._tokens.values()):
                hint = f"Past the listed lines. Read {f'cursor={newest}' if newest else 'a new snapshot'}."
            return ValueError(f"Unlisted token. {status} {ABSENCE_REF_HINT if absent else hint}")
        hint = ABSENCE_REF_HINT if absent else "Take a new snapshot."
        return ValueError(f"Stale reference ({reason}). {status} {hint}")

    async def qualify(self, cmd: Act) -> Act:
        cmd = qualify(cmd)
        _validate_find(cmd.find)
        await self.documents.check()
        return cmd

    def refs_in(self, steps: list[MacroStep], scope: str | None = None) -> dict[str, bool]:
        """Return each Ref to recheck on a fresh read, and whether its control must still be there."""
        refs = dict[str, bool]()
        if scope is not None:
            self.root(scope)
            refs[scope] = True
        for step in steps:
            sub = opt_str(step.scope)
            if sub is not None:
                self.root(sub, allow_iframe_owner=step.op == "eval")
                refs[sub] = True
            target = step.target or ""
            if step.op == "field_state" and target not in self._refs:
                raise self._invalid(target)
            absent = absence(step)
            if step.op not in ("goto", "eval", "field_state") and self.resolve_ref(
                target, sub, absent=absent
            ):
                refs[target] = refs.get(target, False) or not absent
        return refs

    async def confirm(self, refs: dict[str, bool]) -> None:
        """Compare each Ref with the page that `read` returned last."""
        tree, live = self._tree, self._live
        await self.documents.check()
        self._identity.confirm(tree, live)
        for ref, required in refs.items():
            raw = self._frames.get(ref, split_ref(ref)[1])
            if ref not in self._frames and ref not in self._refs:
                raise self._invalid(ref, absent=not required)
            if (raw in live or required) and not self._identity.same(raw, live):
                raise self._invalid("", reason="changed", absent=not required)

    def main_ref(self, target: str) -> bool:
        """Tell a main-frame Ref by its prefix, which changes when that frame navigates."""
        prefix = first_ref(self._tree).partition("e")[0]
        return target in self._refs and split_ref(target)[1].startswith(prefix + "e")

    def require_current(self, snapshot_id: str) -> None:
        if not snapshot_id or snapshot_id != self._generation or self.documents.navigated:
            raise self._invalid(snapshot_id)

    async def frame_body(self, frame: str) -> Locator:
        owner = self._frames.get(frame)
        if not owner or not await self.page.get_by_ref(owner).is_visible():
            raise self._invalid(frame)
        return self.page.get_by_ref(owner).content_frame.locator("body")

    def resolve_ref(
        self, target: str, scope: str | None, *, absent: bool = False
    ) -> tuple[Locator, str, str] | None:
        if target in self._refs:
            if scope is not None:
                raise ValueError("Use the reference alone. It already includes its scope.")
            token = self._refs[target]
            return self.page.get_by_ref(split_ref(target)[1]), token.role, token.name
        if REF_TOKEN.fullmatch(target):
            if target in self._frames:
                raise ValueError("Put the frame in steps[i].scope and use an explicit selector.")
            raise self._invalid(target, absent=absent)
        return None

    def root(self, scope: str | None, *, allow_iframe_owner: bool = True) -> Page | Locator:
        if scope is None:
            return self.page
        if scope in self._frames:
            return self.page.get_by_ref(self._frames[scope]).content_frame.locator("body")
        if scope not in self._refs:
            if not scope.strip():
                raise ValueError("Omit scope for the main page or use a current frame or subtree.")
            if not REF_TOKEN.fullmatch(scope):
                raise ValueError(
                    "Unsupported scope. Use a frame or subtree ref with snapshot_id, or omit scope."
                )
            raise self._invalid(scope)
        if not allow_iframe_owner and self._refs[scope].role == "iframe":
            raise ValueError("Iframe owner. Use the separate frame scope beside iframe.")
        return self.page.get_by_ref(split_ref(scope)[1])

    async def search_root(self, scope: str | None, *, allow_iframe_owner: bool = False) -> Page | Locator:
        """Return the scope to search. A Ref that opens a panel stands for that panel."""
        root = self.root(scope, allow_iframe_owner=allow_iframe_owner)
        return await panel(root) if isinstance(root, Locator) and scope in self._refs else root

    def query(self, cmd: SnapshotRequest) -> _Query:
        """Check a request and choose what it reads. A cursor reads nothing new."""
        scope, cursor, find = cmd.scope, cmd.cursor, cmd.find
        # A cursor already names its snapshot, so snapshot_id is ignored and the cursor rules apply.
        if cursor is None:
            scope = qualify_ref(scope, cmd.snapshot_id)
        if not 1 <= cmd.max_lines <= 200:
            raise ValueError("Use 1 to 200 snapshot lines.")
        _validate_find(find)
        if cursor is not None:
            if scope is not None or find is not None:
                raise ValueError("Invalid cursor combination. Use cursor alone.")
            if cursor not in self._cursors:
                raise self._invalid(cursor, cursor=True)
            return _Query(self._generation, None, "", False)
        broadened = bool(not scope and find and self._discovery.dirty)
        generation = next(self._generations)
        if generation > 9_999_999_999_999:
            self.clear("exhausted")
            raise ValueError("Snapshot generations exhausted. Reconnect.")
        if broadened:
            scope = find = None
        return _Query(f"s{generation}", scope, (find or "").strip().casefold(), broadened)

    async def page_of(self, cmd: SnapshotRequest, query: _Query) -> str:
        """Deliver the Refs of one page of the rendered rows."""
        if cmd.cursor is None:
            await self._discovery.describe(self.page, self._rows, not query.scope and not query.find)
        result, rows = self._slice(cmd.cursor, cmd.max_lines)
        await self._deliver(rows)
        if query.broadened:
            result += "\nUnfiltered after view change. Recheck the target."
        result += "" if cmd.cursor else self._discovery.hint
        if cmd.cursor and rows.stop == len(self._rows) and self._discovery.full:
            result += (
                "\nScan complete for mounted accessible rows. Check footers, portals and deferred content."
            )
        if (query.scope or query.find) and len(self.page.frames) > 1:
            result += "\nFiltered. Before acting, take an unfiltered browser_snapshot. Drop old scopes."
        return result

    def _slice(self, cursor: str | None, max_lines: int) -> tuple[str, range]:
        start = end = int(split_ref(cursor)[1]) if cursor else 0
        size = 0
        separator = " … " if max_lines == 1 else "\n"
        while end < len(self._rows) and end - start < max_lines:
            size += len(self._rows[end].encode()) + int(end > start)
            footer = ""
            if end + 1 < len(self._rows):
                if max_lines > 1 and end - start + 1 == max_lines:
                    break
                footer = f"{separator}next={self._generation}:{end + 1}"
            if size + len(footer.encode()) > 5900:
                break
            end += 1
        body = "\n".join(self._rows[start:end])
        if end < len(self._rows):
            following = f"{self._generation}:{end}"
            self._cursors[following] = end
            body += f"{separator}next={following}"
        result = f"snapshot={self._generation}\n" + fence(body, max_lines)
        return result, range(start, end)

    async def _deliver(self, rows: range) -> None:
        numbers = []
        for index in rows:
            if token := self._tokens.pop(index, None):
                self._refs[token.ref] = token
                if token.frame:
                    self._frames[token.frame] = split_ref(token.ref)[1]
                if token.role == "spinbutton":
                    numbers.append(token.ref)
        await self._fields.deliver(numbers)

    async def render(self, query: _Query, intents: list[str]) -> list[Any]:
        """Replace the current Snapshot and return the whole page's tree."""
        root = await self.search_root(query.scope, allow_iframe_owner=True)
        for frame in self.page.frames:
            await self.documents.watch(frame)
        async with self._fields.pin_on_snapshot():
            tree: list[Any] = await root.aria_snapshot_json(mode="ai")
            whole = tree if query.scope is None else await self.page.aria_snapshot_json(mode="ai")
            self._live, self._tree = Identities(whole), whole
            self.clear("tree replaced")
        self._generation = query.generation
        self.documents.settled()
        self._identity = self._live
        for node in tree:
            self._walk(node, 0, query.find)
        if query.find and not self._rows:
            self._rows.append(
                "No match in this accessible view. This never proves absence. Scan unfiltered to the end."
            )
        elif intents and not query.find:
            line = "Cached (effects unknown): " + ", ".join(intents[:25])
            self._rows.insert(1, evidence_text(" ".join(line.splitlines()))[:500])
            self._tokens = {i + int(i >= 1): token for i, token in self._tokens.items()}
        return whole

    def _walk(self, node: Any, depth: int, query: str) -> None:
        indent = "  " * min(depth, 6)
        if isinstance(node, str):
            label = evidence_text(" ".join(node.split()))[:160]
            if _matches(query, label):
                self._rows.append(indent + label)
            return
        role, name = node["role"], node.get("name", "")
        children = node.get("children", [])
        field = role in FIELDS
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
            self._tokens[index] = _Token(ref, role, name if mask(name) == name else "", frame, label)
