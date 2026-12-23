"""Bind GraphQL documents in JavaScript and TypeScript to their callers."""

import re

from ast_grep_py import SgNode

from dokimos.codemap import graphql
from dokimos.codemap.ts._modules import Bindings, gql_literal
from dokimos.core.models import Symbol

_HOOK_RE = re.compile(r"use([A-Z]\w*?)(?:LazyQuery|SuspenseQuery|Query|Mutation|Subscription)")
_OPERATION = re.compile(r"\b(?:query|mutation|subscription)\b")


def inline(node: SgNode, owner: Symbol) -> list[Symbol]:
    text = node.text()[1:-1]
    if "{" not in text:
        return []
    text = _unescape(text)
    if not _OPERATION.search(text):
        return []
    parent = node.parent()
    if not parent or parent.kind() == "call_expression":
        return []
    if parent.kind() == "arguments" and (call := parent.parent()) and gql_literal(call):
        return []
    if any(child.kind() == "template_substitution" for child in node.children()):
        return []
    line = node.range().start.line + 1
    documents = graphql.extract(text, line - 1, named_only=True)
    operations = [d for d in documents if d.kind == "operation"]
    if not operations:
        return []
    for operation in operations:
        owner.refs.append(("operation", "./#" + operation.aliases[0]))
    for document in documents:
        document.owner = str(line)
        document.line = min(document.line, node.range().end.line + 1)
    return documents


def _unescape(text: str) -> str:
    escapes = {"n": "\n", "r": "\r", "t": "\t"}
    return re.sub(r"""\\([nrt"'\\])""", lambda m: escapes.get(m[1], m[1]), text)


def tagged(node: SgNode, literal: SgNode, imports: dict[str, str]) -> list[Symbol]:
    lit_text = literal.text()
    lit_line = literal.range().start.line + 1
    substitutions: list[str] = []
    if literal.kind() == "template_string":
        parts = list(lit_text[1:-1])
        for sub in literal.children():
            if sub.kind() == "template_substitution":
                expr = [x for x in sub.children() if x.is_named()]
                substitutions.append(
                    expr[0].text() if len(expr) == 1 and expr[0].kind() == "identifier" else "?"
                )
                start = sub.range().start.index - literal.range().start.index - 1
                for i in range(start, start + len(sub.text())):
                    if parts[i] != "\n":
                        parts[i] = " "
        source_doc = "".join(parts)
    else:
        source_doc = _unescape(lit_text[1:-1])
    doc = node.parent()
    var = doc.field("name") if doc and doc.kind() == "variable_declarator" else None
    found = []
    for document in graphql.extract(source_doc, lit_line - 1):
        if document.kind in ("operation", "fragment"):
            document.owner = str(lit_line)
            if var:
                document.aliases = [var.text()]
            document.fragments = [imports.get(x, x) for x in substitutions]
            if "?" in substitutions:
                document.issues.append("unsupported fragment interpolation")
        found.append(document)
    return found


def client(
    owner: Symbol, line: int, called: str, doc_arg: str, bindings: Bindings, declared: set[str]
) -> None:
    imports = bindings.imports
    if doc_arg or called in bindings.operations:
        owner.clients.append((line, called))
    if doc_arg:
        ref = "./#" + doc_arg if doc_arg in bindings.documents else imports.get(doc_arg, doc_arg)
        owner.refs.append(("operation", ref))
    elif called in bindings.operations:
        owner.refs.append(("operation", bindings.operations[called]))
    elif hook := _HOOK_RE.fullmatch(called):
        if called not in imports and called not in declared:
            owner.refs.append(("operation", hook[1]))
        elif called in imports and imports[called] in bindings.errors:
            owner.refs.append(("operation", imports[called]))
        else:
            owner.issues.append("unresolved operation document")
