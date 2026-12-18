"""Trace controller actions and resolver calls to requests, handlers and validators."""

import re
from collections import Counter

from ast_grep_py import SgNode, SgRoot

from dokimos.core.models import Effect, Symbol

_REFUSAL = re.compile(
    r"\breturn\s+(?:Forbid|Unauthorized|Challenge|BadRequest|ValidationProblem|Conflict|UnprocessableEntity)\s*\("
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


def _annotations(cls: SgNode) -> list[tuple[str, str, str]]:
    """DataAnnotations Constraints on properties, such as `[Range(1, 10)]`."""
    found = []
    for prop in cls.find_all(kind="property_declaration"):
        field = (prop.field("name") or prop).text()
        for attr in prop.find_all(kind="attribute"):
            args = [a.text() for a in attr.find_all(kind="attribute_argument")]
            given = [a for a in args if "=" not in a]
            named = dict(re.findall(r"(\w+)\s*=\s*(\S+)", " ".join(args)))
            match (attr.field("name") or attr).text(), given:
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


def extract(source: str) -> list[Symbol]:
    symbols = []
    root = SgRoot(source, "csharp").root()
    for call in root.find_all(kind="invocation_expression"):
        if fn := call.field("function"):
            if match := re.search(r"\bAddType\s*<\s*(?:\w+\.)*(\w+)\s*>$", fn.text()):
                symbols.append(Symbol("registration", match[1], call.range().start.line + 1))
    rules = {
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
    for cls in root.find_all(kind="class_declaration"):
        name = (cls.field("name") or cls).text()
        attributes = _attributes(cls)
        parent = re.search(
            r"(AbstractValidator|IRequestHandler|INotificationHandler)<\s*([\w.]+)",
            cls.text().partition("{")[0],
        )
        if parent or name.endswith(("Validator", "Handler")):
            kind = (
                "validator"
                if name.endswith("Validator") or parent and parent[1] == "AbstractValidator"
                else "handler"
            )
            request = parent[2].split(".")[-1] if parent else name.removesuffix(kind.title())
            item = Symbol(kind, name, cls.range().start.line + 1, aliases=[request])
            if kind == "handler":
                item.refs.append(("validator", request))
            for call in cls.find_all(kind="expression_statement"):
                if field := re.search(r"RuleFor(?:Each)?\s*\(.*?=>\s*\w+\.([\w.]+)\)", call.text(), re.S):
                    for rule, value in _chain(call):
                        item.rules.append((field[1], rules.get(rule, rule), value))
            symbols.append(item)
        else:
            item = None
        if annotated := _annotations(cls):
            if item is None:
                item = Symbol("input", name, cls.range().start.line + 1)
                symbols.append(item)
            item.rules.extend(annotated)
        for method in cls.find_all(kind="method_declaration"):
            action = (method.field("name") or method).text().removesuffix("Async")
            method_attrs = _attributes(method)
            attrs = attributes + " " + method_attrs
            endpoint = re.search(r'\bHttp(Get|Post|Put|Patch|Delete)\b(?:\s*\(\s*"([^"]*)")?', method_attrs)
            if endpoint:
                prefix = (
                    template(attributes).replace("[controller]", name.removesuffix("Controller")).strip("/")
                )
                suffix = endpoint[2] or template(method_attrs)
                if suffix.startswith(("/", "~/")):
                    path = suffix.removeprefix("~").strip("/")
                else:
                    path = "/".join(filter(None, (prefix, suffix.strip("/"))))
                path = path.replace("[controller]", name.removesuffix("Controller")).replace(
                    "[action]", action
                )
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
            elif item:
                node = item
            else:
                alias = re.search(r'GraphQLName\("(\w+)"', attrs)
                marker = re.search(
                    r'ExtendObjectType\s*(?:<\s*|\(\s*(?:OperationTypeNames\.|"|typeof\(\s*))(Query|Mutation|Subscription)\s*(?:>|"?\s*\)+)',
                    attributes,
                )
                node = Symbol(
                    "resolver",
                    action,
                    method.range().start.line + 1,
                    owner=name,
                    category=marker[1].lower() if marker else "",
                    aliases=[alias[1] if alias else action.removeprefix("Get")],
                )
            if node is not item:
                symbols.append(node)
            if "Authorize" in attrs:
                node.rules.append(
                    ("access", "authorize", next(iter(re.findall(r"Authorize\((.*?)\)", attrs)), "required"))
                )
            for guard in method.find_all(kind="if_statement"):
                if (condition := guard.field("condition")) and (
                    guard.find(kind="throw_statement") or _REFUSAL.search(guard.text())
                ):
                    # Each guard is its own node, so it cites its own line.
                    text = "blocks if " + " ".join(condition.text().split())
                    node.refs.append(("guard", text))
                    symbols.append(Symbol("guard", text, guard.range().start.line + 1))
            args = (
                ",".join(
                    p.text()
                    for p in (method.field("parameters") or method).children()
                    if p.kind() == "parameter" and not re.search(r"\[\s*(?:Service|FromServices)\b", p.text())
                )
                + ","
            )
            for ref in re.findall(r"\b(\w+)\s+\w+[,)= ]", args) + re.findall(r"\bnew\s+(\w+)", method.text()):
                node.refs.extend([("handler", ref), ("validator", ref), ("input", ref)])
    paths = Counter(s.name for s in symbols if s.kind == "api")
    for node in symbols:
        if node.kind == "api" and paths[node.name] > 1:
            node.aliases.append(node.name)
            node.name += " " + node.category
    return symbols
