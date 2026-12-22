"""Trace controller actions and resolver calls to requests, handlers and validators."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from ast_grep_py import SgNode, SgRoot

from dokimos.codemap import _files
from dokimos.core.models import Effect, Symbol
from dokimos.store import codemap_store as store

_REFUSAL = re.compile(
    r"\breturn\s+(?:(?:Typed)?Results\.)?(?:Forbid|Unauthorized|Challenge|BadRequest|ValidationProblem|"
    r"Conflict|UnprocessableEntity|Problem|NotFound|StatusCode)\s*\("
)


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


def _annotations(fields: list[SgNode]) -> list[tuple[str, str, str]]:
    """DataAnnotations Constraints on properties, such as `[Range(1, 10)]`."""
    found = []
    for prop in fields:
        field = (prop.field("name") or prop).text()
        for attr in prop.find_all(kind="attribute"):
            args = [a.text() for a in attr.find_all(kind="attribute_argument")]
            given = [a for a in args if "=" not in a]
            named = dict(re.findall(r"(\w+)\s*=\s*(\S+)", " ".join(args)))
            match (attr.field("name") or attr).text(), given:
                case "RegularExpression", [pattern]:
                    found.append((field, "regex", pattern.strip('"')))
                case "Required", _:
                    found.append((field, "required", ""))
                case "Range", [low, high]:
                    found.extend([(field, "min", low), (field, "max", high)])
                case "StringLength" | "MaxLength", [high]:
                    found.append((field, "max", high))
                case "MinLength", [low]:
                    found.append((field, "min", low))
            if "MinimumLength" in named:
                found.append((field, "min", named["MinimumLength"]))
    return found


def template(attrs: str) -> str:
    match = re.search(r'\bRoute\s*\(\s*"([^"]*)"', attrs)
    return match[1] if match else ""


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


def _declarations(root: SgNode) -> list[tuple[str, str, bool]]:
    facts = [(name, "registration", False) for name, _ in _registrations(root)]
    for cls, key in _types(root):
        partial = "partial" in _modifiers(cls)
        for marker in _MARKER.findall(_attributes(cls)) or [""]:
            facts.append((key, marker.lower(), partial))
    return facts


def _roots(files: store.CSharpIndex) -> dict[str, str]:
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


def _endpoint(attrs: str, name: str, method: SgNode, action: str, endpoint: re.Match[str]) -> Symbol:
    controller = name.removesuffix("Controller")
    prefix = template(attrs).replace("[controller]", controller).strip("/")
    suffix = endpoint[2] or template(_attributes(method))
    if suffix.startswith(("/", "~/")):
        path = suffix.removeprefix("~").strip("/")
    else:
        path = "/".join(filter(None, (prefix, suffix.strip("/"))))
    path = path.replace("[controller]", controller).replace("[action]", action)
    verb = endpoint[1].upper()
    node = Symbol(
        "api",
        "/" + path,
        method.range().start.line + 1,
        aliases=[action],
        owner="/" + prefix if prefix else "",
        category=verb,
    )
    node.effects.append(Effect(node.line, "handles", action, verb))
    return node


def _actions(cls: SgNode, method: SgNode, name: str, category: str) -> list[Symbol]:
    attrs = _attributes(method)
    if "public" not in _modifiers(method) or re.search(
        r"\b(?:NonAction|GraphQLIgnore|GraphQLNonAction)(?:Attribute)?\b", attrs
    ):
        return []
    action = (method.field("name") or method).text().removesuffix("Async")
    if endpoints := list(_HTTP.finditer(attrs)):
        return [_endpoint(_attributes(cls), name, method, action, endpoint) for endpoint in endpoints]
    if category and category != "conflict":
        alias = re.search(r'GraphQLName\("(\w+)"', attrs)
        if re.search(r"\bSubscribe\b", attrs):
            if category not in ("registered", "subscription"):
                return []
            category = "subscription"
        return [
            Symbol(
                "resolver",
                action,
                method.range().start.line + 1,
                owner=name,
                category=category,
                aliases=[alias[1] if alias else action.removeprefix("Get")],
            )
        ]
    return []


def _guards(method: SgNode) -> Iterator[Symbol]:
    for guard in method.find_all(kind="if_statement"):
        if (condition := guard.field("condition")) and (
            guard.find(kind="throw_statement") or _REFUSAL.search(guard.text())
        ):
            text = "blocks if " + " ".join(condition.text().split())
            yield Symbol("guard", text, guard.range().start.line + 1)
    for awaited in method.find_all(kind="await_expression"):
        call = awaited.find(kind="invocation_expression")
        if call and (fn := call.field("function")):
            name = fn.text().split(".")[-1]
            if _ACCESS.fullmatch(name):
                yield Symbol("guard", "tentative authorization call " + name, awaited.range().start.line + 1)


def _references(method: SgNode, node: Symbol, attrs: str) -> Iterator[Symbol]:
    if "Authorize" in attrs and "AllowAnonymous" not in attrs:
        node.rules.append(
            ("access", "authorize", next(iter(re.findall(r"Authorize\((.*?)\)", attrs)), "required"))
        )
    for guard in _guards(method):
        node.refs.append(("guard", guard.name))
        yield guard
    args = (
        ",".join(
            p.text()
            for p in (method.field("parameters") or method).children()
            if p.kind() == "parameter" and not re.search(r"\[\s*(?:Service|FromServices)\b", p.text())
        )
        + ","
    )
    for ref in re.findall(r"\b(\w+)\s+\w+[,)= ]", args) + re.findall(r"\bnew\s+(\w+)", method.text()):
        node.refs.extend([("handler", ref), ("consumer", ref), ("validator", ref), ("input", ref)])


def _members(cls: SgNode, kind: str) -> list[SgNode]:
    body = cls.field("body")
    return [c for c in body.children() if c.kind() == kind] if body else []


def _type_symbols(cls: SgNode, category: str) -> Iterator[Symbol]:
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
    if annotations or cls.kind() == "record_declaration":
        data = item or Symbol("input", name, line)
        data.rules.extend(annotations)
        data.parameters = tuple(n.text() for p in positional if (n := p.field("name")))
        if not item:
            yield data
    for method in _members(cls, "method_declaration"):
        nodes = _actions(cls, method, name, category)
        yield from nodes
        guards: list[Symbol] = []
        for node in nodes or ([item] if item else []):
            guards = list(_references(method, node, _attributes(cls) + " " + _attributes(method)))
        yield from guards


def _symbols(root: SgNode, roots: dict[str, str]) -> list[Symbol]:
    symbols = [Symbol("registration", key.split(".")[-1], line) for key, line in _registrations(root)]
    for cls, key in _types(root):
        symbols.extend(_type_symbols(cls, roots.get(key, "")))
    paths = Counter(s.name for s in symbols if s.kind == "api")
    for node in symbols:
        if node.kind == "api" and paths[node.name] > 1:
            node.aliases.append(node.name)
            node.name += " " + node.category
    return symbols


def extract(source: str) -> list[Symbol]:
    root = SgRoot(source, "csharp").root()
    return _symbols(root, _roots({"": _declarations(root)}))


class _File(NamedTuple):
    digest: str
    declarations: list[tuple[str, str, bool]]
    roots: dict[str, str]
    symbols: list[Symbol] | None


class Sources:
    """Reduce each changed file to its facts at once, so no text or syntax tree is held for a whole source."""

    def __init__(self, base: Path, prior: store.CSharpIndex) -> None:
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
        declarations = _declarations(root)
        roots = _roots({path: declarations})
        self._files[path] = _File(digest, declarations, roots, _symbols(root, roots))

    def finish(self, batch: store.SyncBatch, repo: str, old: dict[tuple[str, str], str]) -> None:
        """Queue changed files, reading again only those whose root depends on another file."""
        current = batch.csharp[repo] = {path: file.declarations for path, file in self._files.items()}
        roots, before = _roots(current), _roots(self._prior)
        for path, (digest, declarations, alone, symbols) in self._files.items():
            assumed = before if symbols is None else alone
            if any(assumed.get(k) != roots.get(k) for k, _, _ in declarations):
                symbols = _symbols(self._parse(path, digest), roots)
            if symbols is None:
                del old[repo, path]
                batch.reused += 1
            else:
                batch.changes.append(store.FileExtract(repo, path, digest, "cs", symbols))


def _root(data: bytes) -> SgNode:
    return SgRoot(data.decode("utf-8-sig", errors="replace"), "csharp").root()
