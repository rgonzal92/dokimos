"""Fixed text values declared by TypeScript enums, literal unions, constant lists and offered choices."""

import re
from collections import Counter
from collections.abc import Iterable, Iterator, Set
from typing import NamedTuple

from ast_grep_py import SgNode

from dokimos.codemap.ts._behavior import properties, unwrap
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import Symbol
from dokimos.core.sanitize import contact, private, readable

type Rules = list[tuple[str, str, str]]

_TYPEOF = re.compile(r"""\(?\s*typeof\s+(\w+)\s*\)?\s*\[number\](?:\s*\[['"](\w+)['"]\])?""")
_TYPES = frozenset({"type_alias_declaration", "interface_declaration", "enum_declaration"})
_ANNOTATIONS = frozenset({"union_type", "parenthesized_type", "type_annotation", "type_arguments"})
_GROUPS = frozenset({"group", "radiogroup", "listbox", "tablist", "menu", "toolbar"})
_CHOICE_TAG = re.compile(r"option|button|input|[A-Z]\w*(?:Option|Item|Button|Radio|Tab|Chip)")
_LABEL = re.compile(r"\w[\w ]{0,39}")


class FileValues(NamedTuple):
    """What one file declares. `types` maps a name to its rules, `mentions` to the types inside it."""

    lists: dict[str, str]
    types: dict[str, Rules]
    lines: dict[str, int]
    mentions: dict[str, set[str]]


def joined(values: Iterable[str | None]) -> str:
    """Two or more plain values as one Constraint value, with `?` for those that are not safe to show."""
    kept = list(dict.fromkeys(values))
    if len(kept) < 2 or not all(kept):
        return ""
    texts = list(dict.fromkeys(value if value and _shows(value) else "?" for value in kept))
    text = "|".join(texts)
    return text if texts != ["?"] and readable(text) else ""


def _shows(value: str) -> bool:
    plain = value.strip() == value and len(value) <= 200 and not {"|", '"'} & set(value)
    return plain and bool(readable(value)) and not contact(value)


def _string(node: SgNode) -> str | None:
    text = node.text()[1:-1]
    return text if node.kind() == "string" and "\\" not in text else None


def items(node: SgNode) -> list[SgNode]:
    return [c for c in node.children() if c.is_named() and c.kind() != "comment"]


def _plain(node: SgNode) -> SgNode:
    while node.kind() in {"parenthesized_expression", "as_expression", "satisfies_expression"}:
        node = items(node)[0]
    return node


def _union(node: SgNode) -> str:
    """The values of a union that holds only strings. `null` and `undefined` mean the value is absent."""
    return joined(_string(item) for item in _members(node) if item.text() not in {"null", "undefined"})


def _members(node: SgNode) -> Iterator[SgNode]:
    waiting = [node]
    while waiting:
        node = waiting.pop()
        if node.kind() in {"union_type", "parenthesized_type", "literal_type"}:
            waiting.extend(reversed(items(node)))
        else:
            yield node


def _indexed(node: SgNode, arrays: dict[str, SgNode]) -> str:
    """The values of `typeof list[number]`, or of one field in a constant list of records."""
    match = _TYPEOF.fullmatch(node.text())
    if not match or not (array := arrays.get(match[1])):
        return ""
    if not match[2]:
        return joined(_string(item) for item in items(array))
    records = [properties(item).get(match[2]) for item in items(array)]
    return joined(_string(value) if value else None for value in records)


def _enum(node: SgNode) -> str:
    """The text an enum stores, or its member names when it stores numbers."""
    names, values = list[str | None](), list[str | None]()
    for member in items(body) if (body := node.field("body")) else ():
        name, value = member.field("name") or member, member.field("value")
        names.append(name.text().strip("'\""))
        values.append(_string(value) if value else None)
    return joined(values if all(values) else names)


def _type_rules(node: SgNode, name: str, arrays: dict[str, SgNode]) -> Rules:
    if node.kind() == "enum_declaration":
        found = [(name, "enum", _enum(node))]
    else:
        value = node.field("value")
        found = [(name, "enum", _union(value) or _indexed(value, arrays))] if value else []
        found += [(_field(u), "enum", _union(u)) for u in node.find_all(kind="union_type") if _outer(u)]
    return list(dict.fromkeys(rule for rule in found if rule[0] and rule[2]))


def _outer(node: SgNode) -> bool:
    parent = node.parent()
    while parent and parent.kind() == "parenthesized_type":
        parent = parent.parent()
    return bool(parent and parent.kind() != "union_type")


def _field(node: SgNode) -> str:
    """The property, parameter or state a type annotation belongs to."""
    for parent in node.ancestors():
        if parent.kind() in {"property_signature", "required_parameter", "optional_parameter"}:
            name = parent.field("name") or parent.field("pattern")
            text = name.text() if name else ""
            return text if text.isidentifier() else ""
        if parent.kind() == "variable_declarator" and (name := parent.field("name")):
            first = items(name)[0] if name.kind() == "array_pattern" and items(name) else name
            return first.text() if first.kind() == "identifier" else ""
        state = parent.kind() == "call_expression" and parent.text().startswith(
            ("useState", "React.useState")
        )
        if not state and parent.kind() not in _ANNOTATIONS:
            break
    return ""


def _declared(root: SgNode) -> Iterator[tuple[SgNode, bool]]:
    for item in root.children():
        exported = item.kind() == "export_statement"
        yield (item.field("declaration") or item) if exported else item, exported


def read(root: SgNode) -> FileValues:
    """The value lists one file declares. A type that shares its name with a value is left out."""
    names, arrays = _arrays(root)
    lists = {name: text for name, node in arrays.items() if (text := joined(map(_string, items(node))))}
    found = FileValues(lists, {}, {}, {})
    for decl, exported in _declared(root):
        if decl.kind() not in _TYPES or not (ident := decl.field("name")) or names[ident.text()]:
            continue
        text = ident.text()
        found.mentions[text] = {t.text() for t in decl.find_all(kind="type_identifier")} - {text}
        if rules := _type_rules(decl, text, arrays):
            found.types[text] = rules
            if exported:
                found.lines[text] = ident.range().start.line + 1
    return found


def _arrays(root: SgNode) -> tuple[Counter[str], dict[str, SgNode]]:
    """How often the file declares each variable, and the constants that hold one array."""
    names, arrays = Counter[str](), dict[str, SgNode]()
    for decl in root.find_all(kind="variable_declarator"):
        if name := decl.field("name"):
            names[name.text()] += 1
            value = decl.field("value")
            if value and (array := _plain(value)).kind() == "array" and _constant(array):
                arrays[name.text()] = array
    return names, {name: node for name, node in arrays.items() if names[name] == 1}


def _constant(array: SgNode) -> bool:
    declaration = next((p for p in array.ancestors() if p.kind() == "lexical_declaration"), None)
    return bool(declaration and declaration.children()[0].kind() == "const")


def _choice(element: SgNode) -> bool:
    name = element.field("name")
    return bool(name and _CHOICE_TAG.fullmatch(name.text()))


def _group(node: SgNode) -> str:
    """The name of the control group around a choice, such as a select or a labelled button group."""
    for parent in node.ancestors():
        if parent.kind() == "jsx_element":
            opening = parent.children()[0]
            tag, props = opening.field("name"), properties(opening)
            role = _string(props["role"]) if "role" in props else ""
            if tag and (tag.text() in {"select", "fieldset"} or role in _GROUPS):
                return _control_name(props)
    return ""


def _control_name(props: dict[str, SgNode]) -> str:
    found = [_string(props[key]) or "" for key in ("name", "aria-label", "id") if key in props]
    if (value := props.get("value")) and value.kind() == "identifier":
        found.append(value.text())
    return next((text for text in found if _LABEL.fullmatch(text) and not private(text)), "")


def _offered(call: SgNode, lists: dict[str, str]) -> tuple[str, str]:
    """The field and values of a constant list whose items each become an option or a button."""
    fn, args = call.field("function"), arguments(call)
    source = fn.field("object") if fn and fn.text().endswith(".map") else None
    if not source or not args or args[0].kind() != "arrow_function":
        return "", ""
    source = _plain(source)
    values = joined(map(_string, items(source))) if source.kind() == "array" else lists.get(source.text(), "")
    tags = args[0].find_all(any=[{"kind": "jsx_opening_element"}, {"kind": "jsx_self_closing_element"}])
    if not values or not any(map(_choice, tags)):
        return "", ""
    params = args[0].field("parameter") or args[0].field("parameters")
    first = re.match(r"\(?\s*(\w+)", params.text()) if params else None
    return _group(call) or (first[1] if first else ""), values


def _options(opening: SgNode) -> tuple[str, str]:
    """The field and labels of a select whose options are all written out. An empty value is a placeholder."""
    parent, select = opening.parent(), opening.field("name")
    if not parent or not select or select.text() != "select":
        return "", ""
    labels = list[str | None]()
    for item in parent.children()[1:-1]:
        if item.kind() == "jsx_text" and not item.text().strip():
            continue
        tag = item.children()[0].field("name") if item.kind() == "jsx_element" else None
        texts = item.children()[1:-1]
        if not tag or tag.text() != "option" or len(texts) != 1 or texts[0].kind() != "jsx_text":
            return "", ""
        value = properties(item.children()[0]).get("value")
        if not value or unwrap(value).text() not in {'""', "''"}:
            labels.append(" ".join(texts[0].text().split()))
    return _control_name(properties(opening)), joined(labels)


class Uses:
    """Give each component or function the fixed values of the types, lists and choices it uses."""

    def __init__(self, file: FileValues, types: dict[str, str], lists: dict[str, str]) -> None:
        self._file, self._types, self._lists = file, types, lists | file.lists

    def rules(self, name: str) -> Rules:
        return [*self._file.types.get(name, ())]

    def declared(self, values: Set[str]) -> Iterator[Symbol]:
        """Exported types with fixed values, apart from the enums and classes that are also `values`."""
        for name, line in self._file.lines.items():
            if name not in values:
                yield Symbol("ts_enum", name, line, rules=self.rules(name))

    def visit(self, owner: Symbol, node: SgNode, kind: str, *, in_jsx: bool) -> None:
        if kind in {"identifier", "type_identifier"}:
            self._typed(owner, node.text())
            return
        found = "", ""
        if kind == "union_type" and _outer(node):
            found = _field(node), _union(node)
        elif kind == "call_expression" and in_jsx:
            found = _offered(node, self._lists)
        elif kind == "jsx_opening_element":
            found = _options(node)
        field, values = found
        if field and values and (field, "enum", values) not in owner.rules:
            owner.rules.append((field, "enum", values))

    def _typed(self, owner: Symbol, text: str) -> None:
        """Link a use of a type to its fixed values, or copy them when only this file can see the type."""
        for name in sorted({text, *self._file.mentions.get(text, ())}):
            if name in self._file.lines or name in self._types:
                owner.refs.append(("import", self._types.get(name, "./#" + name)))
            else:
                owner.rules.extend(r for r in self.rules(name) if r not in owner.rules)
