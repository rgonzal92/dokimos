"""Resolve literal test selectors within the lifetime of a page navigation."""

import re
from urllib.parse import urlsplit

from ast_grep_py import SgNode

from dokimos.core.models import Locator
from dokimos.core.sanitize import mask


def _scope(node: SgNode) -> SgNode | None:
    return next((a for a in node.ancestors() if a.kind() == "statement_block"), None)


def extract(root: SgNode) -> tuple[list[tuple[str, Locator]], int]:
    seeds = []
    skipped = 0
    constants: dict[tuple[SgNode | None, str], SgNode | None] = {}
    for decl in root.find_all(any=[{"kind": "variable_declarator"}, {"kind": "assignment_expression"}]):
        if ident := decl.field("name") or decl.field("left"):
            key = _scope(decl), ident.text()
            parent = decl.parent()
            constants[key] = (
                decl if key not in constants and parent and parent.text().startswith("const ") else None
            )

    for block in root.find_all(kind="statement_block"):
        outer = next(
            (a for a in block.ancestors() if a.kind() in {"call_expression", "statement_block"}), None
        )
        if not outer or not re.match(r"(?:test|it)(?:\.(?:only|skip))?\s*\(", outer.text()):
            continue
        callback = block.parent()
        params = callback.field("parameters") if callback else None
        shadow = set(re.findall(r"\w+", params.text())) if params else set()
        routes: dict[str, str] = {}
        bound: dict[str, tuple[str, Locator]] = {}
        for call in block.find_all(kind="call_expression"):
            if (
                _scope(call) != block
                or not (fn := call.field("function"))
                or not (args := call.field("arguments"))
            ):
                continue
            receiver, _, method = fn.text().rpartition(".")
            if receiver in bound:
                owner, control = bound.pop(receiver)
                seeds.append((routes[owner], control))
                continue
            arguments = [n for n in args.children() if n.is_named() and n.kind() != "comment"]
            if method not in ("goto", "getByTestId", "getByRole", "locator"):
                for arg in arguments:
                    if arg.text() in routes:
                        del routes[arg.text()]
                        bound = {k: v for k, v in bound.items() if v[0] != arg.text()}
                continue

            def literal(
                text: str, scope: SgNode = block, node: SgNode = call, params: set[str] = shadow
            ) -> str:
                key = scope, text
                if text in params or (key in constants and (None, text) in constants):
                    return ""
                decl = constants.get(key, constants.get((None, text)))
                if (
                    decl
                    and decl.range().end.index < node.range().start.index
                    and (value := decl.field("value"))
                ):
                    text = value.text()
                quoted = re.fullmatch(r"""(['"\x60])((?:(?!\1)[^\\\n])+)\1""", text)
                return text[1:-1] if quoted and "${" not in text else ""

            first = literal(arguments[0].text()) if arguments else ""
            page, *frames = receiver.split(".frameLocator(")
            if not re.fullmatch(r"[\w$]+", page) or (
                (block, page) in constants and not constants[block, page]
            ):
                continue
            if method == "goto":
                bound = {k: v for k, v in bound.items() if v[0] != page}
                routes.pop(page, None)
                try:
                    path = urlsplit(first).path
                except ValueError:
                    continue
                if not frames and path.startswith("/") and mask(path) == path:
                    routes[page] = path
                    seeds.append((path, Locator(0, "")))
                continue
            test_id = role = name = None
            if method == "getByTestId":
                test_id = first
            elif method == "getByRole" and len(arguments) == 2 and arguments[1].kind() == "object":
                if re.search(r"\bexact\s*:\s*false|\.\.\.", arguments[1].text()):
                    continue
                role = first
                for pair in arguments[1].children():
                    if re.match(r"name\s*:", pair.text()) and (value := pair.field("value")):
                        name = literal(value.text())
                        break
            elif match := re.fullmatch(r"""\[data-testid\s*=\s*['"]?([\w.-]+)['"]?\]""", first):
                test_id = match[1]
            chain = [literal(f[:-1].strip()) for f in frames if f.endswith(")")]
            if not (test_id or role and name) or len(chain) != len(frames) or not all(chain):
                continue
            intent = re.sub(r"\W+", "_", (test_id or f"{role}_{name}").lower()).strip("_")
            control = Locator(0, intent, " >> ".join(chain), test_id, role, name)
            if not intent or mask(str(control)) != str(control):
                continue
            parent = call.parent()
            if page not in routes:
                skipped += 1
            elif parent and parent.kind() == "variable_declarator":
                if (ident := parent.field("name")) and constants.get((block, ident.text())) == parent:
                    bound[ident.text()] = (page, control)
            elif parent and parent.kind() in (
                "member_expression",
                "await_expression",
                "expression_statement",
            ):
                seeds.append((routes[page], control))
    return seeds, skipped
