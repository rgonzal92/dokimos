"""Track filled fields and collect fixed observations for the configured private number field."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import ElementHandle, Error, Frame, JSHandle, Locator, Page

from dokimos.browser._handles import disposed
from dokimos.browser._refs import MOVED
from dokimos.core.config import FieldRule
from dokimos.core.models import FieldState, split_ref
from dokimos.core.sanitize import PRIVATE, mask, private

_INPUT_PATH = """el => {
    const path = [];
    while (el && path.length <= 128) {
        if (el.parentNode) {
            path.push(Array.prototype.indexOf.call(el.parentNode.children,el));
            el = el.parentNode;
        } else if (el.host) {
            path.push(-1);
            el = el.host;
        } else if (el.defaultView?.frameElement) {
            path.push(-2);
            el = el.defaultView.frameElement;
        } else break;
    }
    return path.reverse();
}"""
_LISTENS = """path => {
    let el = document;
    for (const i of path) {
        el = i === -1 ? el.shadowRoot : i === -2 ? el.contentDocument : el.children[i];
        if (!el) return true;
    }
    for (let n=0; el && n<=128; n++) {
        if (getEventListeners(el).beforeinput) return true;
        el = el.parentNode || el.host || el.defaultView;
    }
    return false;
}"""
_REJECTED = "The field did not accept the edit. Check the value before continuing."


async def _listens(element: ElementHandle) -> bool:
    """Ask Chrome about input validation without triggering a page event or reading handler code."""
    path = msgspec.convert(await element.evaluate(_INPUT_PATH), list[int])
    frame = await element.owner_frame()
    for _ in range(path.count(-2)):
        frame = frame.parent_frame if frame else None
    if not frame or len(path) > 128:
        raise ValueError(MOVED)
    session = await frame.page.context.new_cdp_session(frame)
    try:
        query = dict(expression=f"({_LISTENS})({path})", returnByValue=True, includeCommandLineAPI=True)
        result = await session.send("Runtime.evaluate", query)
        return result["result"].get("value") is not False
    finally:
        await session.detach()


_MOVE = r"""async (el, [value, planning]) => {
    const root = el.getRootNode(), parent = el.parentNode, previous = el.previousElementSibling;
    const headings = () => {
        const seen = [];
        for (let node=el; node && seen.length<=128; node=node.parentElement) {
            const title = node.parentElement?.querySelector(':scope > :is(h1,h2,h3,h4,h5,h6,[role=heading])');
            seen.push([node.getAttribute('aria-label'), title?.textContent]);
        }
        return seen;
    };
    const identity = () => JSON.stringify([
        headings(),
        ...['role','type','id','name','aria-label','aria-labelledby','placeholder','title']
            .map(key => el.getAttribute(key)),
        ...Array.from(el.labels || [], label => label.textContent),
        ...(el.getAttribute('aria-labelledby') || '').split(/\s+/)
            .map(id => root.getElementById(id)?.textContent)
    ]);
    const editable = () => el.isConnected && !el.matches(':disabled,[readonly]') &&
        !el.closest('[inert],[aria-disabled=true],[aria-readonly=true]') &&
        el.checkVisibility({visibilityProperty:true}) && el.getClientRects().length;
    const before = identity();
    const same = () => editable() && root.activeElement === el && el.parentNode === parent &&
        el.previousElementSibling === previous && identity() === before;
    const direct = ['color','date','time','datetime-local','month','range','week'].includes(el.type);
    const text = ['email','number','password','search','tel','text','url','textarea'].includes(el.type);
    if (!direct && !text && !el.isContentEditable) return "rejected";
    if (el.type === "number" && isNaN(Number(value))) return "rejected";
    if (direct) {
        const probe = el.cloneNode(false);
        probe.value = value.trim();
        if (probe.value !== value.trim()) return "rejected";
    }
    if (planning) return true;
    if (!editable()) return false;
    el.focus();
    await Promise.resolve();
    if (!same()) return false;
    if (direct) {
        el.value = value.trim();
        if (el.value !== value.trim()) return "rejected";
        el.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
        el.dispatchEvent(new Event('change', {bubbles:true}));
        return true;
    }
    if (el.isContentEditable) document.getSelection().selectAllChildren(el);
    else el.select();
    const allowed = el.dispatchEvent(new InputEvent("beforeinput", {
        bubbles:true, composed:true, cancelable:true, data:value || null,
        inputType:value ? 'insertText' : 'deleteContentForward'
    }));
    if (!allowed) return "rejected";
    if (!same()) return false;
    return document.execCommand('insertText', false, value) || "rejected";
}"""


@asynccontextmanager
async def _filled(target: Locator | ElementHandle, value: str, wait: float) -> AsyncIterator[ElementHandle]:
    """A pinned field follows an entry. Check and fill it before a picker can take focus."""
    if isinstance(target, Locator):
        async with disposed(await target.element_handle(timeout=wait * 1000)) as element:
            await element.fill(value)
            yield element
        return
    async with asyncio.timeout(wait):
        result = await target.evaluate(_MOVE, [value, False])
    if result == "rejected":
        raise ValueError(_REJECTED)
    if result is not True:
        raise ValueError(MOVED)
    yield target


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


async def _check_probes(element: ElementHandle, probes: list[JSHandle], check: str) -> bool | None:
    if len(probes) > 1:
        with suppress(Error):
            result: bool | None = await element.evaluate(
                """(el, [probes, key]) => probes.reduce((result, probe) => {
                    try { return result ?? probe(el, key); }
                    catch { return null; }
                }, null)""",
                [probes, check],
            )
            return result
    for probe in probes:
        with suppress(Error):
            result = await element.evaluate("(el, [probe, key]) => probe(el, key)", [probe, check])
            if result is not None:
                return result
    return None


# The handle stays in the frame. Only booleans and fixed categories may cross back.
_PIN = r"""
rule => {
    const all = (root, id) => Array.from(root.querySelectorAll('[data-testid="' + id + '"]'));
    const unique = (root, id) => {
        const matches = root && id ? all(root, id) : [];
        return matches.length === 1 ? matches[0] : null;
    };
    const group = unique(document, rule.group);
    if (!group) return null;
    const rows = all(group, rule.row);
    const row = rows[rule.position - 1];
    const field = unique(row, rule.field);
    if (!(field instanceof HTMLInputElement)) return null;
    let slot = unique(group, rule.error_slot);
    const tracked = [group, ...rows, field];
    let intact = true;
    const observer = new MutationObserver(changes => {
        for (const change of changes) for (const node of change.removedNodes) {
            if (tracked.some(item => node.contains(item))) intact = false;
            if (slot && node.contains(slot)) slot = null;
        }
    });
    observer.observe(document, {subtree:true, childList:true});
    const rendered = node => node.checkVisibility({visibilityProperty:true, opacityProperty:true})
        && node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0;
    const valid = () => {
        const current = all(group, rule.row);
        const hints = ['id','name','autocomplete','aria-label','data-testid','placeholder']
            .map(k => field.getAttribute(k)).concat(Array.from(field.labels || [], l => l.textContent));
        const sensitive = /password|secret|token|one.time|cc-|card|security.code|passcode|pin|otp|ssn/i;
        return intact && field.type === 'number' && rendered(field) && !sensitive.test(hints.join(' '))
            && unique(document, rule.group) === group && current.length === rows.length
            && current.every((node,i) => node === rows[i]) && unique(row, rule.field) === field;
    };
    const sample = () => {
        if (!valid()) return null;
        if (slot !== unique(group, rule.error_slot)) slot = null;
        const flag = field.getAttribute('aria-invalid');
        return {
            type:'number', editable:!field.matches(':disabled') && !field.readOnly,
            required:field.required, focused:document.activeElement === field,
            min_present:field.hasAttribute('min'), max_present:field.hasAttribute('max'),
            aria_invalid:flag === null ? 'absent' : ['true','false'].includes(flag) ? flag : 'other',
            group_end:!slot ? 'unknown' : rendered(slot) && !!slot.innerText.trim() ? 'visible' : 'inactive'
        };
    };
    return {field, valid, sample, close: () => observer.disconnect()};
}
"""


def _frame_may_match(frame: Frame, origin: str) -> bool:
    parsed = urlsplit(frame.url)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        host = parsed.netloc.removesuffix(":80" if parsed.scheme == "http" else ":443")
        return f"{parsed.scheme}://{host}" == origin
    # about:blank, srcdoc, and blob frames inherit origin dynamically; verify via JS.
    return True


async def _unique_frame(page: Page, rule: FieldRule) -> Frame | None:
    url = urlsplit(page.url)
    if url.path != rule.route or url.query or url.fragment:
        return None
    candidates = [frame for frame in page.frames if _frame_may_match(frame, rule.frame_origin)]

    async def count_in(frame: Frame) -> int:
        if await frame.evaluate("self.origin") != rule.frame_origin:
            return 0
        return await frame.get_by_test_id(rule.group).count()

    counts = await asyncio.gather(*(count_in(frame) for frame in candidates))
    return candidates[counts.index(1)] if sum(counts) == 1 else None


_SAMPLE_RAF = (
    "pin => new Promise(done => requestAnimationFrame(() => {"
    " const a = pin.sample(); requestAnimationFrame(() => {"
    " const b = pin.sample();"
    " if (a && b && a.group_end !== b.group_end) b.group_end = 'unknown';"
    " done(a && b); }); }))"
)


class _FieldPin:
    def __init__(self, page: Page, rule: FieldRule, frame: Frame, handle: JSHandle):
        self.page, self.rule, self.frame, self.handle = page, rule, frame, handle

    @classmethod
    async def capture(cls, page: Page, rule: FieldRule) -> "_FieldPin | None":
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(1):
                if frame := await _unique_frame(page, rule):
                    handle = await frame.evaluate_handle(_PIN, msgspec.structs.asdict(rule))
                    return cls(page, rule, frame, handle)
        return None

    async def dispose(self) -> None:
        for op in (lambda: self.handle.evaluate("pin => pin?.close()"), self.handle.dispose):
            with suppress(Error):
                await op()

    async def valid(self) -> bool:
        return await _unique_frame(self.page, self.rule) is self.frame and bool(
            await self.handle.evaluate("pin => pin && pin.valid()")
        )

    async def observe(self, raw_ref: str) -> FieldState:
        if await _unique_frame(self.page, self.rule) is not self.frame:
            raise ValueError
        control = self.page.get_by_ref(raw_ref)
        state = await control.evaluate(
            "(el,pin) => pin && el === pin.field && pin.sample()", self.handle, timeout=500
        )
        if not state:
            raise ValueError
        first = state["group_end"]
        if first != "unknown":
            await asyncio.sleep(2)
            state = await self.handle.evaluate(_SAMPLE_RAF)
            if not state or await _unique_frame(self.page, self.rule) is not self.frame:
                raise ValueError
        state["group_start"] = first
        return msgspec.convert(state, type=FieldState)


class FieldTracker:
    """Fill fields on one page, answer fill checks and observe the configured number field."""

    def __init__(
        self,
        page: Page,
        load_rule: Callable[[], FieldRule | None],
        watch_frame: Callable[[Frame], Awaitable[None]],
        wait_seconds: float = 4.0,
        has_beforeinput: Callable[[ElementHandle], Awaitable[bool]] = _listens,
    ) -> None:
        self._page, self._load_rule = page, load_rule
        self._wait_seconds = wait_seconds
        self._watch_frame, self._has_beforeinput = watch_frame, has_beforeinput
        self._run: str | None = None
        self._fills: list[tuple[Frame, JSHandle]] = []
        self._pin: _FieldPin | None = None
        self._delivered: set[str] = set()
        self._cleanup: set[asyncio.Task[None]] = set()

    def begin_batch(self, run_id: str) -> None:
        """Keep fill checks only within one Run Report batch."""
        if run_id == "local" or run_id != self._run:
            self.reset()
        self._run = run_id

    async def check_input(self, element: ElementHandle, value: str) -> None:
        """A field with its own beforeinput handler needs the browser's ordinary native fill."""
        async with asyncio.timeout(2):
            if await self._has_beforeinput(element):
                raise ValueError("This field checks input. Take a fresh Snapshot before filling it.")
            if await element.evaluate(_MOVE, [value, True]) == "rejected":
                raise ValueError(_REJECTED)

    async def fill(self, target: Locator | ElementHandle, value: str) -> None:
        async with _filled(target, value, self._wait_seconds) as element:
            if private(value) or mask(value) != value or len(value) > 1000:
                self.reset()
                return
            with suppress(Error):
                if frame := await element.owner_frame():
                    await self._watch_frame(frame)
                    probe = await element.evaluate_handle(_FILL_PROBE, [value, PRIVATE.pattern])
                    if await probe.evaluate("probe => probe !== null"):
                        self._fills.append((frame, probe))
                        if len(self._fills) > 20:
                            await self._fills.pop(0)[1].dispose()
                    else:
                        await probe.dispose()

    async def check(self, target: Locator, check: str) -> bool:
        if self._fills:
            with suppress(Error):
                async with disposed(await target.element_handle(timeout=500)) as element:
                    recent = [probe for _, probe in self._fills[-1:]]
                    result = await _check_probes(element, recent, check)
                    if result is None and len(self._fills) > 1:
                        frame = await element.owner_frame()
                        older = [probe for owner, probe in reversed(self._fills[:-1]) if owner is frame]
                        result = await _check_probes(element, older, check)
                    if result is not None:
                        return bool(result)
        raise ValueError("UI check unavailable. Fill this control in the current run first.")

    @asynccontextmanager
    async def pin_on_snapshot(self) -> AsyncIterator[None]:
        """Pin the configured field before the page is read, and keep it only if that read succeeds."""
        rule = self._load_rule()
        pin = await _FieldPin.capture(self._page, rule) if rule else None
        try:
            yield
        except BaseException:
            if pin:
                await pin.dispose()
            raise
        self.clear_pin()
        self._pin = pin

    async def deliver(self, refs: list[str]) -> None:
        """Allow an observation of number fields that a Snapshot listed while the pin still holds."""
        if refs and (pin := self._pin):
            with suppress(Error, TimeoutError):
                async with asyncio.timeout(1):
                    if await pin.valid() and pin is self._pin:
                        self._delivered.update(refs)
                        return
            self.clear_pin()

    async def observe(self, target: str, *, check: Callable[[], Awaitable[None]]) -> FieldState | None:
        pin = self._pin
        try:
            await check()
            if pin and target in self._delivered and self._load_rule() == pin.rule:
                async with asyncio.timeout(3):
                    observed = await pin.observe(split_ref(target)[1])
                await check()
                if pin is self._pin and self._load_rule() == pin.rule:
                    return observed
        except (Error, OSError, ValueError, TypeError, TimeoutError, KeyError):
            pass
        self.clear_pin()
        return None

    def clear_pin(self) -> None:
        self._delivered.clear()
        if self._pin:
            self._schedule_dispose(self._pin)
            self._pin = None

    async def close(self) -> None:
        self.reset()
        self.clear_pin()
        await asyncio.gather(*self._cleanup)

    def reset(self) -> None:
        """Drop every fill check. `clear_pin` ends the field observation."""
        for _, probe in self._fills:
            self._schedule_dispose(probe)
        self._fills.clear()

    def _schedule_dispose(self, handle: JSHandle | _FieldPin) -> None:
        async def dispose() -> None:
            with suppress(Error):
                await handle.dispose()

        task = asyncio.create_task(dispose())
        self._cleanup.add(task)
        task.add_done_callback(self._cleanup.discard)
