"""Trace controller actions and resolver calls to requests, handlers and validators."""

import re
from collections import Counter

from ast_grep_py import SgNode, SgRoot

from dokimos.core.models import Effect, Symbol


def _attributes(node: SgNode) -> str:
    return " ".join(c.text() for c in node.children() if c.kind() == "attribute_list")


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
                call_text = call.text()
                if field := re.search(r"RuleFor(?:Each)?\s*\(.*?=>\s*\w+\.([\w.]+)\)", call_text, re.S):
                    for rule, value in re.findall(r"\.(\w+)\s*\(([^()]*)\)", call_text[field.end() :]):
                        item.rules.append((field[1], rules.get(rule, rule), value.strip('" ')))
            symbols.append(item)
        else:
            item = None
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
                if guard.find(kind="throw_statement") and (condition := guard.field("condition")):
                    node.rules.append(("if", "guard_branch", condition.text()))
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
