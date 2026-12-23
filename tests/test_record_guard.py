"""Record protection decided in process, with a fake page behind the guard."""

import asyncio
from collections.abc import Callable
from typing import Any, cast

import pytest
from playwright.async_api import ElementHandle, Locator

from dokimos.browser.record_guard import RecordGuard
from dokimos.core.models import MacroStep as Step

pytestmark = pytest.mark.asyncio
ORDER, NOTE, SEND, KEY = "s1:e2", "s1:e3", "s1:e6", Step("press", value="Enter")


def node(role: str, name: str, ref: str, *children: Any) -> dict[str, Any]:
    return dict(role=role, name=name, ref=ref, children=list(children))


FORM = [
    node("heading", "Pump A", "e1"),
    node("textbox", "Order", "e2"),
    node("textbox", "Note", "e3"),
    node("table", "", "e4", node("row", "", "e5", node("button", "Send", "e6"))),
]


class FakeElement:
    """Stand for a field that has the focus until a page takes it away."""

    focused = True

    async def evaluate(self, script: str, given: Any = None) -> bool:
        return self.focused

    async def wait_for_element_state(self, state: str) -> None:
        pass


class FakeLocator:
    def __init__(self, field: FakeElement) -> None:
        self.field = field

    async def element_handle(self) -> FakeElement:
        return self.field


class FakePage:
    """The six things the guard asks of a page. `on_send` changes it as a real handler would."""

    def __init__(self) -> None:
        self.tree, self.calls = FORM, list[str]()
        self.field, self.pinned = FakeElement(), list[bool]()
        self.on_send: Callable[[], None] = lambda: None
        self.guard = RecordGuard(self)
        self.guard.sync(self.tree, True)

    async def settle(self) -> None:
        self.calls.append("settle")

    async def read(self) -> None:
        self.guard.sync(self.tree, False)

    async def validate(self, steps: list[Step]) -> None:
        self.calls.append("validate")
        await self.read()

    async def find(self, step: Step, page_id: int, limit: int) -> None:
        """Every test uses Refs, which the guard names from the tree."""

    async def pin(self, ref: str, value: str | None) -> ElementHandle:
        return cast(ElementHandle, self.field)

    async def send(self, step: Step, element: Locator | ElementHandle | None) -> None:
        self.calls.append(f"{step.op} {step.target or 'focus'}")
        self.pinned.append(isinstance(element, FakeElement))
        self.on_send()

    async def run(self, *steps: Step) -> int:
        """Run a batch as the page host does. Return the completed steps and keep any refusal raised."""
        self.done = 0
        await self.guard.plan(list(steps), 0)
        for position in range(len(steps)):
            if position:
                await self.guard.recheck(steps[position])
            async with self.guard.step(list(steps[position:]), 0, first=position == 0) as step:
                if step.op == "press" and not step.target:
                    await self.guard.press_key(step)
                else:
                    await self.guard.dispatch(cast(Locator, FakeLocator(self.field)), step)
            self.done += 1
        return self.done

    @property
    def sent(self) -> list[str]:
        return [call for call in self.calls if call not in ("settle", "validate")]


async def test_a_row_control_after_an_entry_is_refused_before_the_entry() -> None:
    page = FakePage()
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(Step("fill", ORDER, "9"), Step("click", SEND))
    assert page.done == 0 and page.sent == []


async def test_an_entry_locks_a_row_until_a_fresh_snapshot() -> None:
    page = FakePage()
    assert await page.run(Step("fill", ORDER, "9")) == 1
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(Step("click", SEND))
    page.guard.sync(FORM, False)
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(Step("click", SEND))
    page.guard.sync(FORM, True)
    assert await page.run(Step("click", SEND)) == 1


@pytest.mark.parametrize(("before", "locked"), [((), False), ((Step("hover", NOTE),), True)])
async def test_only_a_refused_first_step_leaves_the_record_unlocked(
    before: tuple[Step, ...], locked: bool
) -> None:
    """The key is refused because its field from before the Snapshot lost the focus."""
    page = FakePage()
    await page.run(Step("fill", ORDER, "9"))
    page.field.focused = False
    page.guard.sync(FORM, True)
    with pytest.raises(ValueError, match="no longer has the focus"):
        await page.run(*before, KEY)
    if locked:
        with pytest.raises(ValueError, match="moved the records"):
            await page.run(Step("click", SEND))
    else:
        assert await page.run(Step("click", SEND)) == 1


@pytest.mark.parametrize("problem", [ValueError("Uncertain"), asyncio.CancelledError()], ids=type)
async def test_an_entry_that_may_have_run_locks_the_record(problem: BaseException) -> None:
    page = FakePage()

    def stop() -> None:
        raise problem

    page.on_send = stop
    with pytest.raises(type(problem)):
        await page.run(Step("fill", ORDER, "9"))
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(Step("click", SEND))


async def test_a_refused_step_keeps_the_lock_of_an_earlier_entry() -> None:
    page = FakePage()
    await page.run(Step("fill", ORDER, "9"))
    page.field.focused = False
    with pytest.raises(ValueError, match="no longer has the focus"):
        await page.run(Step("press", ORDER, "Enter"))
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(Step("click", SEND))
    assert page.sent == ["fill " + ORDER]


async def test_a_field_under_another_heading_is_refused_after_the_first_entry() -> None:
    page = FakePage()

    def reuse() -> None:
        page.tree = [node("heading", "Pump B", "e1"), *FORM[1:]]

    page.on_send = reuse
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(Step("fill", ORDER, "9"), Step("fill", NOTE, "7"))
    assert page.done == 1 and page.sent == ["fill " + ORDER]


@pytest.mark.parametrize("kept", [True, False])
async def test_a_key_alone_reaches_only_the_entered_field(kept: bool) -> None:
    page = FakePage()
    page.on_send = lambda: setattr(page.field, "focused", kept)
    fill = Step("fill", ORDER, "9")
    if kept:
        assert await page.run(fill, KEY) == 2 and page.sent == ["fill " + ORDER, "press focus"]
    else:
        with pytest.raises(ValueError, match="no longer has the focus"):
            await page.run(fill, KEY)
        assert page.done == 1 and page.sent == ["fill " + ORDER]


async def test_a_left_field_blocks_a_key_alone_until_the_page_is_cleared() -> None:
    page = FakePage()
    await page.run(Step("fill", ORDER, "9"))
    page.field.focused = False
    page.guard.sync(FORM, True)
    with pytest.raises(ValueError, match="no longer has the focus"):
        await page.run(KEY)
    page.guard.forget_focus()
    assert await page.run(KEY) == 1 and page.sent[1:] == ["press focus"]


async def test_a_one_character_field_may_pass_the_focus_on() -> None:
    page = FakePage()
    with pytest.raises(ValueError, match="may move the focus"):
        await page.run(Step("fill", ORDER, "9"), Step("press", value="7"))
    assert page.done == 0 and page.sent == []


async def test_a_later_change_waits_for_the_page_and_an_unguarded_one_checks_its_refs() -> None:
    page = FakePage()
    await page.run(Step("hover", ORDER), Step("fill", ORDER, "9"), Step("fill", NOTE, "7"))
    hover, fill, late = (page.calls.index(call) for call in page.sent)
    assert page.calls[hover:fill] == [page.calls[hover], "validate"]
    assert page.calls[fill + 1 : late] == ["settle", "validate"]


async def test_only_an_entry_after_another_one_is_sent_to_the_checked_element() -> None:
    """An ordinary fill keeps the browser's native input, which a field may require."""
    page = FakePage()
    await page.run(Step("fill", ORDER, "9"), Step("fill", NOTE, "7"))
    assert page.pinned == [False, True]
