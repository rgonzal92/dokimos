"""Identify local, imported, setting and request calls using file bindings."""

import re
from collections.abc import Callable

from ast_grep_py import SgNode

from dokimos.codemap.ts import _requests
from dokimos.codemap.ts._behavior import READ, STORAGE_READ, STORAGE_WRITE, WRITE, expression, identifier, key
from dokimos.codemap.ts._modules import Bindings
from dokimos.codemap.ts._requests import arguments
from dokimos.core.models import Effect, Symbol, package_import

_SETTER = re.compile(r"set[A-Z]\w*")


def _setting(node: SgNode, name: str, guard: str) -> Effect | None:
    if name in STORAGE_WRITE and node.inside(pattern="$PAGE.addInitScript($$$)"):
        return None
    args = arguments(node)
    value = ""
    parent = node.parent()
    if name in WRITE:
        value = expression(args[1] if len(args) > 1 else None)
    elif parent and parent.kind() == "variable_declarator" and (decl := parent.field("name")):
        value = identifier(decl.text())
    area = name.rpartition(".")[0].removeprefix("window.") if name in STORAGE_READ | STORAGE_WRITE else ""
    action = "writes" if name in WRITE else "reads"
    return Effect(node.range().start.line + 1, action, key(node), value, guard, storage=area)


def called(
    node: SgNode,
    item: Symbol,
    bindings: Bindings,
    local: set[str],
    when: Callable[[], str],
    scoped: Callable[[str], str],
) -> Effect | None:
    fn = node.field("function")
    name = scoped(fn.text()) if fn else ""
    line = node.range().start.line + 1
    if name in READ | WRITE:
        return _setting(node, name, when())
    if name == "fetch" or name.startswith("axios."):
        args, inferred = arguments(node), "Request path inferred from store field, base URL unverified"

        def base_path(field: str) -> str:
            found = bindings.bases.get(field, "") if scoped(field.partition(".")[0]) else ""
            if found and inferred not in item.issues:
                item.issues.append(inferred)
            return found

        path = _requests.path(next(iter(args), None), base_path)
        item.refs.append(("api", path))
        return Effect(line, "requests", path, _requests.verb(name, args), when())
    base, dot, member = name.partition(".")
    imported = bindings.imports.get(base, "")
    if package_import(imported):
        return None
    if name in local or imported:
        args = arguments(node)
        ref = "member#" + identifier(member) if dot else bindings.imports.get(name, name)
        item.refs.append(("call", ref))
        values = ", ".join(expression(a, issues=item.issues) for a in args[:6])
        # Retain the actual arguments and guard on each individual call site.
        return Effect(line, "calls", identifier(ref.rpartition("#")[-1]), values, when())
    if _SETTER.fullmatch(name) and name not in {"setTimeout", "setInterval", "setImmediate"}:
        value = expression(next(iter(arguments(node)), None), issues=item.issues)
        return Effect(line, "sets", identifier(name), value, when())
    return None
