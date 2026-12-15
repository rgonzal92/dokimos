"""Keep the approved number control bound to the snapshot that introduced it."""

import asyncio
from contextlib import suppress
from time import monotonic
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import Error, Frame, JSHandle, Page

from dokimos.core.config import FieldRule
from dokimos.core.models import FieldState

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


async def _unique_frame(page: Page, rule: FieldRule) -> Frame | None:
    url = urlsplit(page.url)
    if url.path != rule.route or url.query or url.fragment:
        return None
    matched: Frame | None = None
    for frame in page.frames:
        if await frame.evaluate("self.origin") != rule.frame_origin:
            continue
        count = await frame.get_by_test_id(rule.group).count()
        if count:
            if matched or count != 1:
                return None
            matched = frame
    return matched


class FieldPin:
    def __init__(self, page: Page, rule: FieldRule, frame: Frame, handle: JSHandle):
        self.page, self.rule, self.frame, self.handle = page, rule, frame, handle
        self.delivered: set[str] = set()

    @classmethod
    async def capture(cls, page: Page, rule: FieldRule) -> "FieldPin | None":
        with suppress(Error, TimeoutError):
            async with asyncio.timeout(1):
                if frame := await _unique_frame(page, rule):
                    handle = await frame.evaluate_handle(_PIN, msgspec.structs.asdict(rule))
                    return cls(page, rule, frame, handle)
        return None

    async def dispose(self) -> None:
        with suppress(Error):
            await self.handle.evaluate("pin => pin?.close()")
        with suppress(Error):
            await self.handle.dispose()

    async def valid(self) -> bool:
        return await _unique_frame(self.page, self.rule) is self.frame and bool(
            await self.handle.evaluate("pin => pin && pin.valid()")
        )

    async def observe(self, ref: str) -> FieldState:
        if ref not in self.delivered or not await self.valid():
            raise ValueError
        control = self.page.get_by_ref(ref.partition(":")[2])
        if not await control.evaluate("(el,pin) => el === pin.field", self.handle, timeout=500):
            raise ValueError
        state = await self.handle.evaluate("pin => pin.sample()")
        if not state:
            raise ValueError
        first = state["group_end"]
        if first != "unknown":
            deadline = monotonic() + 2
            while True:
                state = await self.handle.evaluate(
                    """pin => new Promise(done => requestAnimationFrame(() => {
                        const a = pin.sample();
                        requestAnimationFrame(() => {
                            const b = pin.sample();
                            if (a && b && a.group_end !== b.group_end) b.group_end = 'unknown';
                            done(a && b);
                        });
                    }))"""
                )
                if not state or await _unique_frame(self.page, self.rule) is not self.frame:
                    raise ValueError
                if monotonic() >= deadline:
                    break
        state["group_start"] = first
        return msgspec.convert(state, type=FieldState)
