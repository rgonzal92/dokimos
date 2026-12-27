"""Record protection decided in process, with a fake page behind the guard."""

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any

import pytest

from dokimos.browser.record_guard import PageError, PreparedStep, RecordGuard, StepHooks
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

    focused, select = True, False
    problem: Exception | None = None

    async def has_focus(self) -> bool:
        if self.problem:
            raise self.problem
        return self.focused

    async def is_connected(self) -> bool:
        return True

    async def is_select(self) -> bool:
        return self.select

    async def takes_entries(self) -> bool:
        return True

    async def wait_editable(self) -> None:
        pass


class FakePage:
    """The seven things the guard asks of a page. `on_send` changes it as a real handler would."""

    def __init__(self, tree: list[Any] | None = None) -> None:
        self.tree = FORM if tree is None else tree
        self.calls = list[str]()
        self.field, self.pinned = FakeElement(), list[bool]()
        self.on_send: Callable[[], None] = lambda: None
        self.stale = False
        self.guard = RecordGuard(self)
        self.guard.sync(self.tree, True)

    async def settle(self) -> None:
        self.calls.append("settle")

    async def read(self) -> list[Any]:
        return self.tree

    def refs_in(self, steps: list[Step]) -> dict[str, bool]:
        return {step.target or "": True for step in steps}

    async def confirm(self, refs: dict[str, bool]) -> None:
        self.calls.append("validate")
        if self.stale:
            raise ValueError("Stale reference")

    async def find(self, step: Step, limit: int) -> None:
        """Refs come from the tree. A named target that needs a lookup is missing."""
        if (step.target or "").startswith("role:"):
            raise ValueError("No match")

    async def pin(self, ref: str, value: str | None) -> FakeElement:
        return self.field

    async def prepare(self, step: Step, *, pin: bool) -> PreparedStep:
        element = self.field if step.op in ("fill", "press") and step.target else None
        return PreparedStep(partial(self.send, step, pin), element)

    async def send(self, step: Step, pin: bool) -> None:
        self.calls.append(f"{step.op} {step.target or 'focus'}")
        self.pinned.append(pin)
        self.on_send()

    async def before(self, step: Step) -> None:
        self.calls.append("before")

    async def after(self, step: Step) -> None:
        self.done += 1

    async def run(self, *steps: Step) -> int:
        """Run a batch and return its completed steps. `done` still counts them after a refusal."""
        self.done = 0
        await self.guard.run(list(steps), hooks=StepHooks(self.before, self.after))
        return self.done

    @property
    def sent(self) -> list[str]:
        return [call for call in self.calls if call not in ("settle", "validate", "before")]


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


async def test_a_failed_ref_check_still_remembers_a_repeated_control() -> None:
    page = FakePage([*FORM[:3], node("button", "Save", "e7")])
    save = Step("click", "s1:e7")
    assert await page.run(Step("fill", ORDER, "9"), save) == 2
    single = page.tree

    def repeat() -> None:
        page.tree, page.stale = [*single, node("button", "Save", "e8")], True

    page.on_send = repeat
    with pytest.raises(ValueError, match="Stale reference"):
        await page.run(Step("wait", NOTE), Step("wait", NOTE))
    page.tree, page.stale = single, False
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(save)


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
    assert page.calls[hover + 1 : fill] == ["validate", "before"]
    assert page.calls[fill + 1 : late] == ["before", "settle", "validate"]


async def test_only_an_entry_after_another_one_is_sent_to_the_checked_element() -> None:
    """An ordinary fill keeps the browser's native input, which a field may require."""
    page = FakePage()
    await page.run(Step("fill", ORDER, "9"), Step("fill", NOTE, "7"))
    assert page.pinned == [False, True]


FILL = Step("fill", ORDER, "pump")
SAVE = Step("click", SEND)
BUTTON = node("button", "Save", "e6")
KIND = node("combobox", "Kind", "e7")
CHOOSE = Step("select", "s1:e7", "Early")
SCRIPT = Step("eval", value="el => el.click()", scope=SEND)


@pytest.mark.parametrize("role", ["row", "listitem", "article", "group", "generic", "region"])
async def test_even_distinct_controls_inside_repeated_records_are_locked(role: str) -> None:
    first = node(role, "A", "e8", FORM[1], BUTTON)
    second = node(role, "B", "e9", FORM[2], node("button", "Other", "e10"))
    page = FakePage([first, second])
    for action in (SAVE, Step("fill", NOTE, "7")):
        with pytest.raises(ValueError, match="moved the records"):
            await page.run(FILL, action)
    assert page.sent == []


@pytest.mark.parametrize(
    "action",
    [
        SAVE,
        Step("hover", SEND),
        Step("fill", NOTE, "7"),
        CHOOSE,
        SCRIPT,
        Step("press", ORDER, "Enter"),
        Step("press", ORDER, "Tab"),
        Step("press", value="Shift+Tab"),
        Step("click", "css:button"),
    ],
)
async def test_a_locked_row_refuses_changes_in_one_or_two_calls(action: Step) -> None:
    page = FakePage([node("row", "", "e8", node("cell", "", "e9", *FORM[1:3], KIND, BUTTON))])
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(Step("hover", SEND), FILL, action)
    assert page.sent == []
    await page.run(FILL, Step("wait", ORDER), Step("check", SEND, "visible"))
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(action)
    assert page.done == 0


@pytest.mark.parametrize(
    "entry",
    [
        CHOOSE,
        SCRIPT,
        KEY,
        *(
            Step("press", ORDER, key)
            for key in (
                "9",
                "KeyA",
                "Digit7",
                "Minus",
                "Shift+KeyA",
                "Control+KeyV",
                "Space",
                "ArrowUp",
                "Home",
                "F2",
            )
        ),
    ],
)
async def test_keys_choices_and_scripts_on_an_element_lock_records(entry: Step) -> None:
    page = FakePage([*FORM, KIND])
    await page.run(entry)
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(SAVE)


async def test_escape_and_a_script_without_an_element_leave_rows_available() -> None:
    page = FakePage()
    assert (
        await page.run(
            Step("press", ORDER, "Escape"), Step("eval", value="() => 1", scope=ORDER), Step("hover", SEND)
        )
        == 3
    )


async def test_a_distinct_form_beside_a_list_can_be_completed() -> None:
    page = FakePage([*FORM, KIND, node("button", "Submit", "e8")])
    assert await page.run(FILL, Step("fill", NOTE, "7"), CHOOSE, Step("click", "s1:e8")) == 4


@pytest.mark.parametrize("label", ["Save now", "Savenow", " Save   now "])
async def test_a_duplicate_in_button_markup_stays_locked_until_a_snapshot(label: str) -> None:
    tree = [FORM[1], node("button", label, "e6")]
    page = FakePage([*tree, node("button", "", "e7", "Save", node("strong", "now", "e8"))])
    page.tree = tree
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(FILL, SAVE)
    assert page.sent == []
    page.guard.sync(tree, True)
    assert await page.run(FILL, SAVE) == 2


@pytest.mark.parametrize(
    "target",
    [
        node("textbox", "", "e6", "Value"),
        node("button", "", "e6"),
        node("group", "", "e7", node("heading", "A", "e8"), BUTTON),
    ],
)
async def test_unnamed_controls_and_repeated_sections_are_unsafe(target: dict[str, Any]) -> None:
    page = FakePage([FORM[1], target, node("region", "", "e9", node("heading", "B", "e10"))])
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(FILL, SAVE)
    assert page.sent == []


@pytest.mark.parametrize("action", [FILL, Step("press", ORDER, "Tab"), Step("press", ORDER, "Enter")])
async def test_only_a_search_can_repeat_under_a_heading(action: Step) -> None:
    page = FakePage()
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(FILL, action)
    assert page.sent == []
    search = FakePage([FORM[0], node("searchbox", "Search", "e2")])
    assert await search.run(FILL, action) == 2


@pytest.mark.parametrize("move", [SAVE, CHOOSE, Step("press", ORDER, "Tab"), Step("eval", value="() => 1")])
async def test_a_key_alone_cannot_follow_a_step_that_moves_focus(move: Step) -> None:
    page = FakePage([*FORM[1:3], BUTTON, KIND])
    with pytest.raises(ValueError, match="may move the focus"):
        await page.run(FILL, move, KEY)
    assert page.sent == []
    assert (
        await page.run(FILL, Step("hover", SEND), Step("check", ORDER, "visible"), Step("wait", NOTE), KEY)
        == 5
    )


async def test_a_key_cannot_change_fields_until_a_snapshot() -> None:
    page = FakePage()
    key = Step("press", NOTE, "2")
    with pytest.raises(ValueError, match="different control"):
        await page.run(FILL, key)
    assert page.sent == []
    await page.run(FILL)
    page.guard.sync(FORM, True)
    assert await page.run(key) == 1


async def test_tab_on_an_unnamed_widget_must_stay_in_its_section() -> None:
    page = FakePage()
    key = Step("press", "css:input", "x", scope=ORDER)
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(key, Step("press", "css:input", "Tab", scope=NOTE))
    assert page.sent == []
    await page.run(key, Step("press", "css:input", "Tab", scope=ORDER))
    assert page.sent == ["press css:input", "press focus"]


@pytest.mark.parametrize("visit", [Step("goto", "/"), Step("back"), Step("reload")])
async def test_visiting_does_not_clear_an_entry_and_replans_before_one(visit: Step) -> None:
    page = FakePage()
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(visit, FILL, SAVE)
    assert page.done == 1
    await page.run(FILL)
    with pytest.raises(ValueError, match="even after a goto"):
        await page.run(visit, FILL)
    assert page.done == 0


async def test_a_combobox_only_allows_new_options() -> None:
    page = FakePage([*FORM, KIND, node("option", "Red", "e8"), node("option", "Red", "e9")])
    open_list = Step("click", "s1:e7")
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(FILL, open_list, Step("click", "s1:e8"))
    with pytest.raises(ValueError, match="does not show yet"):
        await page.run(FILL, open_list, Step("click", "role:button:New"))
    option = Step("click", "role:option:New")
    with pytest.raises(ValueError, match="does not show yet"):
        await page.run(FILL, option)
    assert page.sent == []
    await page.guard.plan([FILL, open_list, option])


@pytest.mark.parametrize(
    "replacement",
    [
        node("article", "B", "e7", BUTTON),
        node("article", "A", "e8", BUTTON),
        node("article", "A", "e7", node("button", "Other", "e6")),
    ],
)
async def test_a_control_cannot_change_its_label_or_card_during_entry(replacement: dict[str, Any]) -> None:
    page = FakePage([FORM[1], node("article", "A", "e7", BUTTON)])
    page.on_send = lambda: setattr(page, "tree", [FORM[1], replacement])
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(FILL, SAVE)
    assert page.sent == ["fill " + ORDER]


async def test_a_key_alone_rechecks_the_heading_after_entry() -> None:
    page = FakePage()
    page.on_send = lambda: setattr(page, "tree", [node("heading", "Pump B", "e1"), *FORM[1:]])
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(FILL, KEY)
    assert page.sent == ["fill " + ORDER]


async def test_a_field_that_becomes_ambiguous_is_not_filled() -> None:
    page = FakePage()
    page.on_send = lambda: setattr(page, "tree", [FORM[0], FORM[1], FORM[2], node("textbox", "Note", "e7")])
    with pytest.raises(ValueError, match="moved the records"):
        await page.run(FILL, Step("fill", NOTE, "7"))
    assert page.sent == ["fill " + ORDER]


@pytest.mark.parametrize(("move", "kept"), [(Step("hover", NOTE), True), (CHOOSE, True), (SAVE, False)])
async def test_only_a_click_forgets_a_field_that_lost_the_focus(move: Step, kept: bool) -> None:
    page = FakePage([*FORM, KIND])
    await page.run(FILL)
    page.field.focused = False
    page.guard.sync(page.tree, True)
    await page.run(move)
    page.guard.sync(page.tree, True)
    if kept:
        with pytest.raises(ValueError, match="no longer has the focus"):
            await page.run(KEY)
    else:
        assert await page.run(KEY) == 1


@pytest.mark.parametrize(("key", "select", "sent"), [("Tab", True, 1), ("Tab", False, 0), ("Enter", True, 0)])
async def test_only_tab_may_leave_a_choice_that_does_not_have_the_focus(
    key: str, select: bool, sent: int
) -> None:
    page = FakePage([*FORM, KIND])
    await page.run(FILL)
    page.field.focused, page.field.select = False, select
    press = Step("press", "s1:e7", key)
    if sent:
        assert await page.run(press) == 1
    else:
        with pytest.raises(ValueError, match="no longer has the focus"):
            await page.run(press)
    assert len(page.sent) == 1 + sent


@pytest.mark.parametrize("problem", [TimeoutError("Slow"), PageError("Closed")], ids=type)
async def test_a_failed_focus_read_refuses_a_key_alone_once_and_stops_a_targeted_one(
    problem: Exception,
) -> None:
    page = FakePage()
    await page.run(FILL)
    page.field.problem = problem
    with pytest.raises(type(problem)):
        await page.run(Step("press", ORDER, "Enter"))
    page.guard.sync(FORM, True)
    with pytest.raises(ValueError, match="no longer has the focus"):
        await page.run(KEY)
    assert len(page.sent) == 1
    assert await page.run(KEY) == 1
