"""Static control identities within a JSX component."""

import re
from collections import defaultdict

from ast_grep_py import SgNode

from dokimos.codemap.ts import _behavior as behavior
from dokimos.core.models import Locator, Symbol
from dokimos.core.obligations import DYNAMIC_CONTROL
from dokimos.core.sanitize import mask, private, shown, source_locator

_ROLES = {
    "button": "button",
    "textarea": "textbox",
    "select": "combobox",
    "nav": "navigation",
    "main": "main",
    "form": "form",
    "aside": "complementary",
    "header": "banner",
    "footer": "contentinfo",
    "section": "region",
    "dialog": "dialog",
    "article": "article",
    **dict.fromkeys(("h1", "h2", "h3", "h4", "h5", "h6"), "heading"),
}
_INPUT = {
    "text": "textbox",
    "email": "textbox",
    "tel": "textbox",
    "url": "textbox",
    "checkbox": "checkbox",
    "radio": "radio",
    "range": "slider",
    "number": "spinbutton",
    "submit": "button",
    "reset": "button",
    "button": "button",
    "search": "searchbox",
}
_LABELLED = frozenset({"button", "link", "tab", "menuitem", "switch", "checkbox", "radio"})
_NAMED_CONTROL = re.compile(r"[A-Z]\w*(?:Button|Link|Tab|Item|Switch)|Button|Link|NavLink|Tab")
_LABEL_ATTRS = frozenset({"aria-label", "placeholder", "title", "label"})
MESSAGE_SINK = re.compile(
    r"(?:\w+\.)*(?:toast|notify|message|notification|snackbar|enqueueSnackbar)(?:\.\w+)?"
    r"|alert|confirm|set\w*(?:Error|Message|Notice|Status|Toast)"
)
_CHOICE = re.compile(r"[\w .?!,&/-]{1,80}")
type Props = dict[str, SgNode]


def public_text(text: str) -> str:
    return "" if private(text) or mask(text) != text else " ".join(text.split())


def describe(element: SgNode) -> str:
    """A control's tag and its id, name, label or own text, such as `button (Save changes)`."""
    props = behavior.properties(element)
    label = next((val for k in ("id", "name", "aria-label") if (val := _literal(props, k))), "")
    if not label and (parent := element.parent()) and parent.kind() == "jsx_element":
        label = " ".join(c.text() for c in parent.children() if c.kind() == "jsx_text")
    label = public_text(label)[:40]
    tag = element.field("name")
    return (tag.text() if tag else "?") + (f" ({label})" if label else "")


def _choice_text(node: SgNode | None) -> str:
    plain = node and (node.kind() == "string" or node.kind() == "template_string" and "${" not in node.text())
    text = public_text(node.text()[1:-1]).rstrip(" …") if node and plain else ""
    return text if _CHOICE.fullmatch(text) else ""


def chosen_label(element: SgNode, value: SgNode, attr: str = "") -> str:
    """A control's label that depends on a condition, with the texts the source states for it."""
    tag, choice = element.field("name"), behavior.unwrap(value)
    name = tag.text() if tag else ""
    control = _NAMED_CONTROL.fullmatch(name) or _role(name, behavior.properties(element)) in _LABELLED
    test = choice.field("condition")
    if choice.kind() != "ternary_expression" or not test or not (attr in _LABEL_ATTRS if attr else control):
        return ""
    kept, other = (_choice_text(choice.field(side)) for side in ("consequence", "alternative"))
    if not kept and not other:
        return ""
    shown_texts = (f"then ({kept})" if kept else "", f"else ({other})" if other else "")
    condition = " ".join(behavior.unwrap(test).text().split())
    return " ".join(filter(None, (describe(element), "label if", condition, *shown_texts)))


def _literal(props: Props, key: str) -> str:
    item = props.get(key)
    return item.text()[1:-1] if item and item.kind() == "string" else ""


def _role(tag: str, props: Props) -> str:
    if "role" in props:
        return _literal(props, "role")
    if tag == "input":
        return _INPUT.get(_literal(props, "type") if "type" in props else "text", "")
    if tag == "a" and "href" in props:
        return "link"
    if tag == "select" and "multiple" in props:
        return "listbox"
    return _ROLES.get(tag, "")


def _ancestor(node: SgNode, tag: str) -> SgNode | None:
    for parent in node.ancestors():
        if parent.kind() == "jsx_element":
            opening = parent.children()[0]
            if (name := opening.field("name")) and name.text() == tag:
                return opening
    return None


def _has_spread(node: SgNode) -> bool:
    return any(child.kind() == "jsx_expression" for child in node.children())


def form_id(node: SgNode, props: Props) -> str:
    """A literal form reference takes precedence over the enclosing form."""
    if _has_spread(node):
        return ""
    if "form" in props:
        value = _literal(props, "form")
    elif (form := _ancestor(node, "form")) and not _has_spread(form):
        value = _literal(behavior.properties(form), "id")
    else:
        return ""
    return value if shown(value) == value and mask(value) == value else ""


def handler(value: SgNode | None) -> str:
    if value and value.kind() == "arrow_function" and (body := value.field("body")):
        if fn := body.field("function"):
            return behavior.identifier(fn.text())
    return behavior.expression(value)


def _event(owner: Symbol, node: SgNode, tag: str, props: Props) -> str:
    event = "onClick" if "onClick" in props else "onSubmit"
    if event not in props and (tag == "button" or tag == "input" and _literal(props, "type") == "submit"):
        if _literal(props, "type") in {"reset", "button"} or not (form := _ancestor(node, "form")):
            return ""
        props = behavior.properties(form)
    target = handler(props.get(event))
    if target == "?" or shown(target) != target or shown(owner.name) != owner.name:
        return ""
    return f"{owner.name}.{event} → {target}"


def _text(opening: SgNode, skip: SgNode | None = None) -> str | None:
    parent = opening.parent()
    if opening.kind() != "jsx_opening_element" or not parent:
        return ""
    parts = []
    for child in parent.children()[1:-1]:
        if child == skip:
            continue
        if child.kind() == "jsx_text":
            parts.append(child.text())
        elif child.kind() == "jsx_expression" and (value := behavior.unwrap(child)).kind() == "string":
            parts.append(value.text()[1:-1])
        else:
            return None
    return " ".join("".join(parts).split())


def _locator(tag: str, props: Props, name: str | None) -> Locator | None:
    test_id, dom_id, role = _literal(props, "data-testid"), _literal(props, "id"), _role(tag, props)
    selector = "#" + dom_id if re.fullmatch(r"[a-zA-Z_][\w-]*", dom_id) else None
    if name is None or private(dom_id):
        return None
    return source_locator(test_id, role, name, selector or "")


def _frame(props: Props) -> str:
    for key in ("id", "data-testid", "name", "title"):
        value = _literal(props, key)
        if value and not private(value) and mask(value) == value and re.fullmatch(r"[\w .:-]{1,180}", value):
            if key == "id" and re.fullmatch(r"[a-zA-Z_][\w-]*", value):
                return "#" + value
            return f'iframe[{key}="{value}"]'
    return ""


def name_pages(owner: Symbol, node: SgNode, tag: str) -> None:
    """Save a link's text and address, or a page heading. The address is "?" when it cannot be read."""
    props = behavior.properties(node)
    key = next((k for k in ("to", "href") if k in props), "")
    if not key and tag != "h1":
        return
    text = public_text((_literal(props, "aria-label") if "aria-label" in props else _text(node)) or "")
    if not text or len(text) > 80:
        return
    if not key:
        owner.headings.append(text)
        return
    address = _literal(props, key)
    owner.links.append((text, address if address.startswith("/") and public_text(address) else "?"))


class Controls:
    def __init__(self) -> None:
        self.labels: dict[tuple[int, str], list[str | None]] = defaultdict(list)
        self.items: list[tuple[Symbol, SgNode, str, Props]] = []

    def add(self, owner: Symbol, node: SgNode, tag: str) -> None:
        if owner.kind != "component" or not tag or not tag[0].islower():
            return
        props = behavior.properties(node)
        if tag == "iframe":
            owner.frames.append(_frame(props))
            if not owner.frames[-1]:
                owner.issues.append("dynamic frame")
        elif tag == "label" and (label := _literal(props, "htmlFor")):
            self.labels[id(owner), label].append(_text(node))
        elif _role(tag, props) or props.keys() & {"id", "data-testid", "role", "onClick"} or tag == "input":
            self.items.append((owner, node, tag, props))

    def name(self, owner: Symbol, node: SgNode, tag: str, props: Props) -> str | None:
        if "aria-labelledby" in props or _has_spread(node):
            return None
        if "aria-label" in props:
            return _literal(props, "aria-label") or None
        labels = self.labels.get((id(owner), _literal(props, "id")))
        if labels:
            return labels[0] if len(labels) == 1 else None
        if tag in ("input", "textarea", "select") and (label := _ancestor(node, "label")):
            return _text(label, node if node.kind() == "jsx_self_closing_element" else node.parent())
        if _role(tag, props) in {
            "button",
            "link",
            "heading",
            "switch",
            "checkbox",
            "radio",
            "tab",
            "menuitem",
        }:
            return _text(node)
        return ""

    def finish(self) -> None:
        for owner, node, tag, props in self.items:
            name = self.name(owner, node, tag, props)
            if item := _locator(tag, props, name):
                owner.controls.append((item, _event(owner, node, tag, props)))
            elif (
                name is None
                or name
                or any(k in props and not _literal(props, k) for k in ("data-testid", "id", "role"))
            ):
                if DYNAMIC_CONTROL not in owner.issues:
                    owner.issues.append(DYNAMIC_CONTROL)


class Labels:
    def __init__(self, issues: list[str]):
        self.texts: list[Symbol] = []
        self.issues = issues

    def add(self, text: str, found: SgNode) -> None:
        text = public_text(text)
        if not re.search(r"[^\W\d_]", text):
            return
        if len(self.texts) >= 60:
            if "limit: UI text truncated at 60" not in self.issues:
                self.issues.append("limit: UI text truncated at 60")
            return
        if len(text) > 80:
            text = text[:80].rpartition(" ")[0] or text[:80]
            if "limit: UI text shortened at 80" not in self.issues:
                self.issues.append("limit: UI text shortened at 80")
        self.texts.append(Symbol("ui_text", text, found.range().start.line + 1))
