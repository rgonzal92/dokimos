"""Trace controller actions and resolver calls to requests, handlers and validators."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from ast_grep_py import SgNode, SgRoot

from dokimos.codemap import _files
from dokimos.codemap._csharp_limits import REFUSAL, input_limits
from dokimos.core.models import Effect, Symbol

type _Facts = list[tuple[str, str, bool]]
type Declarations = dict[str, _Facts]

_FORKS = frozenset({"if_statement", "switch_statement", "lambda_expression", "local_function_statement"})


def _attributes(node: SgNode) -> str:
    return " ".join(c.text() for c in node.children() if c.kind() == "attribute_list")


def _chain(statement: SgNode) -> list[tuple[str, str]]:
    """Each `.Rule(arguments)` after `RuleFor(...)`, in source order, nested parentheses included."""
    found = []
    node = next((c for c in statement.children() if c.is_named()), None)
    while node and node.kind() == "invocation_expression" and (fn := node.field("function")):
        if fn.kind() != "member_access_expression" or not (rule := fn.field("name")):
            break
        value = " ".join((args.text()[1:-1] if (args := node.field("arguments")) else "").split())
        plain = len(value) > 1 and value[0] == value[-1] == '"' and '"' not in value[1:-1]
        found.append((rule.text(), value[1:-1] if plain else value))
        node = fn.field("expression")
    return found[::-1]


def _annotation_arguments(attr: SgNode) -> tuple[list[str], dict[str, str]]:
    given, named = [], {}
    for arg in attr.find_all(kind="attribute_argument"):
        parts = arg.children()
        if (name := arg.field("name")) and any(part.kind() == "=" for part in parts):
            named[name.text()] = parts[-1].text()
        else:
            given.append(arg.text())
    return given, named


def _annotations(fields: list[SgNode]) -> list[tuple[str, str, str]]:
    """DataAnnotations Constraints on properties, such as `[Range(1, 10)]`."""
    found = []
    for prop in fields:
        field = (prop.field("name") or prop).text()
        for attr in prop.find_all(kind="attribute"):
            given, named = _annotation_arguments(attr)
            match (attr.field("name") or attr).text(), given:
                case "RegularExpression", [pattern]:
                    found.append((field, "regex", pattern.strip('"')))
                case "Required", _:
                    found.append((field, "required", ""))
                case "Range", [low, high]:
                    lower = "GreaterThan" if named.get("MinimumIsExclusive") == "true" else "min"
                    upper = "LessThan" if named.get("MaximumIsExclusive") == "true" else "max"
                    found.extend([(field, lower, low), (field, upper, high)])
                case "StringLength" | "MaxLength", [high]:
                    found.append((field, "max", high))
                case "MinLength", [low]:
                    found.append((field, "min", low))
            if "MinimumLength" in named:
                found.append((field, "min", named["MinimumLength"]))
    return found


def _templates(attrs: str) -> list[str]:
    return re.findall(r'\bRoute\s*\(\s*"([^"]*)"', attrs) or [""]


_MARKER = re.compile(
    r'ExtendObjectType\s*(?:<\s*|\(\s*(?:OperationTypeNames\.|"|typeof\(\s*))(Query|Mutation|Subscription)\s*(?:>|"?\s*\)+)'
)
_RULES = {
    "NotNull": "required",
    "NotEmpty": "required",
    "MinimumLength": "min",
    "MaximumLength": "max",
    "Matches": "regex",
    "GreaterThanOrEqualTo": "min",
    "LessThanOrEqualTo": "max",
    "Must": "must",
    "When": "when",
}
_ACCESS = re.compile(r"(?:Check|Authorize|Require)\w*(?:Access|Permission|Policy|Role)\w*|Authorize[A-Z]\w*")


_HTTP = re.compile(r'[\[,]\s*(?:\w+\.)*Http(Get|Post|Put|Patch|Delete)\b(?:\s*\(\s*"([^"]*)")?')
_ACTION_NAME = re.compile(
    r'[\[,]\s*(?:\w+\.)*ActionName(?:Attribute)?\s*\(\s*(?:name\s*:\s*)?@?"([^"]+)"\s*\)'
)


def _modifiers(node: SgNode) -> set[str]:
    return {a.text() for a in node.children() if a.kind() == "modifier"}


def _type_name(node: SgNode) -> str:
    name = (node.field("name") or node).text()
    for group in node.children():
        if group.kind() == "type_parameter_list":
            return name + "#" + str(sum(c.kind() == "type_parameter" for c in group.children()))
    return name


def _types(root: SgNode) -> Iterator[tuple[SgNode, str]]:
    scope = root.find(kind="file_scoped_namespace_declaration")
    prefix = [_type_name(scope)] if scope else []
    for cls in root.find_all(any=[{"kind": "class_declaration"}, {"kind": "record_declaration"}]):
        parents = [
            _type_name(p)
            for p in cls.ancestors()
            if p.kind()
            in ("namespace_declaration", "class_declaration", "record_declaration", "struct_declaration")
        ]
        yield cls, ".".join([*prefix, *reversed(parents), _type_name(cls)])


def _registrations(root: SgNode) -> Iterator[tuple[str, int]]:
    for call in root.find_all(kind="invocation_expression"):
        if fn := call.field("function"):
            if match := re.search(r"\bAddType\s*<\s*((?:\w+\.)*\w+)\s*>$", fn.text()):
                yield match[1], call.range().start.line + 1


def _roots(files: Declarations) -> dict[str, str]:
    markers: dict[str, set[str]] = defaultdict(set)
    owners: dict[str, set[str]] = defaultdict(set)
    partials: dict[str, list[bool]] = defaultdict(list)
    registered = set()
    for facts in files.values():
        for name, category, partial in facts:
            if category == "registration":
                registered.add(name)
            else:
                markers[name].add(category)
                partials[name].append(partial)
                owners[name.split(".")[-1]].add(name)
    roots = {}
    for key, options in markers.items():
        options.discard("")
        short = key.split(".")[-1]
        bound = key in registered if "." in key else False
        if len(owners[short]) == 1 and short in registered:
            bound = True
        if not options and not bound:
            continue
        if len(options) > 1 or (len(partials[key]) > 1 and not all(partials[key])):
            roots[key] = "conflict"
        else:
            roots[key] = next(iter(options), "registered")
    return roots


def _validation(item: Symbol, cls: SgNode) -> None:
    for call in cls.find_all(kind="expression_statement"):
        if not call.text().startswith("RuleFor"):
            continue
        match = re.match(r"RuleFor(?:Each)?\s*\(\s*(\w+)\s*=>\s*\1(?:\.([\w.]+))?\s*\)", call.text())
        if not match:
            continue
        field = match[2] or "(object)"
        for rule, value in _chain(call):
            item.rules.append((field, _RULES.get(rule, rule), value))
        for parent in call.ancestors():
            if parent == cls:
                break
            fn = parent.field("function")
            if fn and fn.text() == "When" and (args := parent.field("arguments")):
                condition = next((a.text() for a in args.children() if a.kind() == "argument"), "")
                if condition:
                    item.rules.append((field, "when", " ".join(condition.split())))


def _service(cls: SgNode, name: str, line: int) -> Symbol | None:
    bases = next((c.text() for c in cls.children() if c.kind() == "base_list"), "")
    parent = re.search(r"\b(AbstractValidator|\w*(?:Handler|Consumer)\w*)\s*<\s*([\w.]+)", bases)
    if parent:
        role, request = parent[1], parent[2].split(".")[-1]
        if role not in ("AbstractValidator", "IRequestHandler", "INotificationHandler"):
            return Symbol("consumer", name, line, aliases=[request])
        if role != "AbstractValidator":
            return Symbol("handler", name, line, aliases=[request], refs=[("validator", request)])
    elif re.search(r"\b(?:BackgroundService|IHostedService|I(?:Scheduled)?Job)\b", bases):
        return Symbol("worker", name, line)
    elif name.endswith("Validator"):
        request = name.removesuffix("Validator")
    else:
        return None
    item = Symbol("validator", name, line, aliases=[request])
    _validation(item, cls)
    return item


def _endpoints(
    class_attrs: str, controller: str, method: str, line: int, endpoints: list[tuple[str, str]], attrs: str
) -> list[Symbol]:
    action = alias[1] if (alias := _ACTION_NAME.search(attrs)) else method.removesuffix("Async")

    def expand(template: str) -> str:
        return template.replace("[controller]", controller).replace("[action]", action)

    prefixes = sorted({expand(t).strip("/") for t in _templates(class_attrs)})
    alternatives = sorted(set(_templates(attrs)))
    combinations = (
        (verb.upper(), prefix, expand(suffix))
        for verb, template in dict.fromkeys(endpoints)
        for suffix in ([template] if template else alternatives)
        for prefix in prefixes
    )
    owners: dict[tuple[str, str], set[str]] = defaultdict(set)
    partial = False
    for index, (verb, prefix, suffix) in enumerate(combinations):
        if index == 128:
            partial = True
            break
        if suffix.startswith(("/", "~/")):
            path = suffix.removeprefix("~").strip("/")
        else:
            path = "/".join(filter(None, (prefix, suffix.strip("/"))))
        owners[verb, "/" + path].add("/" + prefix if prefix else "")
    nodes = []
    for (verb, path), routes in owners.items():
        node = Symbol("api", path, line, aliases=[method], category=verb)
        node.owner = next(iter(routes)) if len(routes) == 1 else tuple(sorted(routes))
        node.effects.append(Effect(line, "handles", method, verb))
        nodes.append(node)
    if partial:
        nodes[0].issues.append("limit: route combinations exceed 128")
    return nodes


def _actions(class_attrs: str, method: SgNode, attrs: str, name: str, category: str) -> list[Symbol]:
    if "public" not in _modifiers(method) or re.search(
        r"\b(?:NonAction|GraphQLIgnore|GraphQLNonAction)(?:Attribute)?\b", attrs
    ):
        return []
    method_name = (method.field("name") or method).text()
    line = method.range().start.line + 1
    if endpoints := _HTTP.findall(attrs):
        return _endpoints(class_attrs, name.removesuffix("Controller"), method_name, line, endpoints, attrs)
    if category and category != "conflict":
        action = method_name.removesuffix("Async")
        alias = re.search(r'GraphQLName\("(\w+)"', attrs)
        if re.search(r"\bSubscribe\b", attrs):
            if category not in ("registered", "subscription"):
                return []
            category = "subscription"
        return [
            Symbol(
                "resolver",
                action,
                line,
                owner=name,
                category=category,
                aliases=[alias[1] if alias else action.removeprefix("Get")],
            )
        ]
    return []


def _refuses(branch: SgNode | None) -> bool:
    """Whether a branch itself refuses. An `if` inside it answers for its own condition."""
    if not branch:
        return False
    waiting = [branch]
    while waiting:
        node = waiting.pop()
        kind = node.kind()
        if kind == "throw_statement" or kind == "return_statement" and REFUSAL.match(node.text()):
            return True
        if kind not in _FORKS:
            waiting += node.children()
    return False


def _guards(method: SgNode) -> Iterator[Symbol]:
    for guard in method.find_all(kind="if_statement"):
        if not (condition := guard.field("condition")):
            continue
        text = " ".join(condition.text().split())
        if _refuses(guard.field("consequence")):
            yield Symbol("guard", "blocks if " + text, guard.range().start.line + 1)
        elif _refuses(guard.field("alternative")):
            yield Symbol("guard", f"blocks if !({text})", guard.range().start.line + 1)
    for awaited in method.find_all(kind="await_expression"):
        call = awaited.find(kind="invocation_expression")
        if call and (fn := call.field("function")):
            name = fn.text().split(".")[-1]
            if _ACCESS.fullmatch(name):
                yield Symbol("guard", "tentative authorization call " + name, awaited.range().start.line + 1)


def _references(method: SgNode, nodes: list[Symbol], attrs: str) -> list[Symbol]:
    if "Authorize" in attrs and "AllowAnonymous" not in attrs:
        access = next(iter(re.findall(r"Authorize\((.*?)\)", attrs)), "required")
        for node in nodes:
            node.rules.append(("access", "authorize", access))
    guards = list(_guards(method))
    params = method.field("parameters")
    used = _named_types(params.children() if params else [])
    limits = input_limits(method)
    for node in nodes:
        node.rules.extend(limits)
    refs = [("guard", guard.name) for guard in guards]
    args = (
        ",".join(
            p.text()
            for p in (method.field("parameters") or method).children()
            if p.kind() == "parameter" and not re.search(r"\[\s*(?:Service|FromServices)\b", p.text())
        )
        + ","
    )
    for ref in re.findall(r"\b(\w+)\s+\w+[,)= ]", args) + re.findall(r"\bnew\s+(\w+)", method.text()):
        refs.extend([("handler", ref), ("consumer", ref), ("validator", ref), ("input", ref)])
    refs.extend(("enum", name) for name in used)
    for node in nodes:
        node.refs.extend(refs)
    return guards


def _named_types(fields: list[SgNode]) -> list[str]:
    """The types of these properties or parameters that source can declare, inside `?`, `[]` and `<>` too."""
    types = (t.text() for f in fields if (t := f.field("type")))
    return sorted({name for text in types for name in re.findall(r"\b[A-Z]\w*", text)})


def _members(cls: SgNode, kind: str) -> list[SgNode]:
    body = cls.field("body")
    return [c for c in body.children() if c.kind() == kind] if body else []


def _enums(root: SgNode) -> Iterator[Symbol]:
    for item in root.find_all(kind="enum_declaration"):
        name, body = item.field("name"), item.field("body")
        members = (
            [m.field("name") for m in body.children() if m.kind() == "enum_member_declaration"]
            if body
            else []
        )
        values = "|".join(member.text() for member in members if member)
        if name and "|" in values:
            text = name.text()
            yield Symbol("enum", text, item.range().start.line + 1, rules=[(text, "enum", values)])


def _type_symbols(cls: SgNode, category: str, attrs: str) -> Iterator[Symbol]:
    name = (cls.field("name") or cls).text()
    line = cls.range().start.line + 1
    if category == "conflict":
        yield Symbol("conflict", name, line, issues=["limit: conflicting partial roots"])
    item = _service(cls, name, line)
    if item:
        yield item
    fields = _members(cls, "property_declaration")
    positional = [
        p
        for c in cls.children()
        if c.kind() == "parameter_list"
        for p in c.children()
        if p.kind() == "parameter"
    ]
    annotations = _annotations(fields + positional)
    named = _named_types(fields + positional)
    if annotations or cls.kind() == "record_declaration" or named and not item:
        data = item or Symbol("input", name, line)
        data.rules.extend(annotations)
        data.refs.extend(("enum", used) for used in named)
        data.parameters = tuple(n.text() for p in positional if (n := p.field("name")))
        if not item:
            yield data
    for method in _members(cls, "method_declaration"):
        method_attrs = _attributes(method)
        nodes = _actions(attrs, method, method_attrs, name, category)
        yield from nodes
        if targets := nodes or ([item] if item else []):
            yield from _references(method, targets, attrs + " " + method_attrs)


def _scan(root: SgNode, roots: dict[str, str] | None = None) -> tuple[_Facts, dict[str, str], list[Symbol]]:
    registrations = list(_registrations(root))
    types = [(cls, key, _attributes(cls)) for cls, key in _types(root)]
    facts = [(name, "registration", False) for name, _ in registrations]
    if roots is None:
        for cls, key, attrs in types:
            partial = "partial" in _modifiers(cls)
            for marker in _MARKER.findall(attrs) or [""]:
                facts.append((key, marker.lower(), partial))
        roots = _roots({"": facts})
    symbols = [Symbol("registration", key.split(".")[-1], line) for key, line in registrations]
    for cls, key, attrs in types:
        symbols.extend(_type_symbols(cls, roots.get(key, ""), attrs))
    symbols.extend(_enums(root))
    paths = Counter(s.name for s in symbols if s.kind == "api")
    for node in symbols:
        if node.kind == "api" and paths[node.name] > 1:
            node.aliases.append(node.name)
            node.name += " " + node.category
    return facts, roots, symbols


def extract(source: str) -> list[Symbol]:
    return _scan(SgRoot(source, "csharp").root())[2]


class _File(NamedTuple):
    digest: str
    declarations: _Facts
    roots: dict[str, str]
    symbols: list[Symbol] | None


class Sources:
    """Reduce each changed file to its facts at once, so no text or syntax tree is held for a whole source."""

    def __init__(self, base: Path, prior: Declarations) -> None:
        self._base, self._prior = base, prior
        self._files: dict[str, _File] = {}

    def _parse(self, path: str, digest: str) -> SgNode:
        return _root(_files.read_again(self._base / path, digest))

    def add(self, path: str, digest: str, data: bytes | None) -> None:
        """Read one file as if it were alone. `data` is None when the file has not changed."""
        if data is None and path in self._prior:
            self._files[path] = _File(digest, self._prior[path], {}, None)
            return
        root = self._parse(path, digest) if data is None else _root(data)
        self._files[path] = _File(digest, *_scan(root))

    def finish(self) -> tuple[Declarations, dict[str, list[Symbol]]]:
        """Return every declaration and the changed files' symbols, reading again only split roots."""
        current = {path: file.declarations for path, file in self._files.items()}
        changed: dict[str, list[Symbol]] = {}
        roots, before = _roots(current), _roots(self._prior)
        for path, (digest, declarations, alone, symbols) in self._files.items():
            assumed = before if symbols is None else alone
            if any(assumed.get(k) != roots.get(k) for k, _, _ in declarations):
                symbols = _scan(self._parse(path, digest), roots)[2]
            if symbols is not None:
                changed[path] = symbols
        return current, changed


def _root(data: bytes) -> SgNode:
    return SgRoot(data.decode("utf-8-sig", errors="replace"), "csharp").root()
