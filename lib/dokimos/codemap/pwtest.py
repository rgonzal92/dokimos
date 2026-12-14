"""Read literal paths and selectors in test order without running the tests."""

import re
from urllib.parse import urlsplit

from ast_grep_py import SgNode

from dokimos.core.models import Locator
from dokimos.core.sanitize import mask


def extract(root: SgNode) -> list[tuple[str, Locator]]:
    seeds = []
    routes: dict[int, str] = {}
    for call in root.find_all(kind="call_expression"):
        if not (fn := call.field("function")) or not (args := call.field("arguments")):
            continue
        method = fn.text().split(".")[-1]
        scope = next((a.range().start.index for a in call.ancestors() if a.kind() == "statement_block"), 0)
        text = args.text()
        if method == "goto" and (path := re.match(r"""\(\s*['"\x60]([^'"\x60$]+)['"\x60]""", text)):
            routes[scope] = urlsplit(path[1]).path or "/"
            seeds.append((routes[scope], Locator(0, "")))
        if not (route := routes.get(scope)) or mask(text) != text:
            continue
        test_id = role = name = None
        quoted = re.findall(r"""['"]([^'"]+)['"]""", text)
        if method == "getByTestId" and quoted:
            test_id = quoted[0]
        elif method == "getByRole" and quoted and (label := re.search(r"""name:\s*['"]([^'"]+)""", text)):
            role, name = quoted[0], label[1]
        elif method == "locator" and (selector := re.search(r"""data-testid\s*=\s*['"]?([\w.-]+)""", text)):
            test_id = selector[1]
        else:
            continue
        intent = re.sub(r"\W+", "_", (test_id or f"{role}_{name}").lower()).strip("_")
        chain = " >> ".join(re.findall(r"""frameLocator\(['"]([^'"]+)""", fn.text()))
        seeds.append((route, Locator(0, intent, chain, test_id, role, name)))
    return seeds
