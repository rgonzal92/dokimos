"""Resolve Playwright tests and selectors within the lifetime of a page navigation."""

import os
import re
from collections import Counter
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

from ast_grep_py import SgNode, SgRoot

from dokimos.codemap import ts
from dokimos.core.files import regular_file
from dokimos.core.models import Locator
from dokimos.core.sanitize import NUMBER, mask, private, source_locator
from dokimos.store import codemap_store as store

_SELECTORS = ("getByTestId", "getByRole", "getByLabel", "getByText", "locator")

type Methods = dict[str, dict[str, str]]
type Constants = dict[tuple[SgNode | None, str], SgNode | None]


def _scope(node: SgNode) -> SgNode | None:
    boundaries = (
        "statement_block",
        "arrow_function",
        "if_statement",
        "ternary_expression",
        "binary_expression",
        "for_statement",
        "for_in_statement",
        "while_statement",
        "switch_case",
    )
    return next((a for a in node.ancestors() if a.kind() in boundaries), None)


def _args(node: SgNode) -> list[str]:
    args = node.field("arguments")
    return [n.text() for n in args.children() if n.is_named() and n.kind() != "comment"] if args else []


def _quoted(text: str) -> str:
    quoted = re.fullmatch(r"""(['"\x60])((?:(?!\1)[^\\\n])+)\1""", text)
    return text[1:-1] if quoted and "${" not in text else ""


def _destination(text: str) -> str:
    ident = r"[A-Za-z_$][\w$]*"
    match = re.fullmatch(rf"`\$\{{{ident}(?:\.{ident})*\}}(/(?!/)[^$`\\\s]*)`", text)
    return match[1] if match else _quoted(text)


def _methods(root: SgNode, module: ts.Module) -> Methods:
    local: Methods = {}
    for method in root.find_all(kind="method_definition"):
        name = method.field("name")
        owner = next(
            (
                a
                for a in method.ancestors()
                if a.kind() in ("class_declaration", "function_declaration", "variable_declarator")
            ),
            None,
        )
        if not name or not owner or not (key := owner.field("name")):
            continue
        calls = [
            c
            for c in method.find_all(kind="call_expression")
            if (fn := c.field("function")) and fn.text() in ("page.goto", "this.page.goto")
        ]
        if len(calls) == 1 and _scope(calls[0]) == method.field("body") and (args := _args(calls[0])):
            local.setdefault(key.text(), {})[name.text()] = _destination(args[0])
    return {alias: local[name] for alias, (src, name) in module.exports.items() if not src and name in local}


def analyze(
    specs: dict[str, store.SpecStats | None], digests: dict[str, str], settings: dict[str, bytes], base: Path
) -> Iterator[tuple[str, store.SpecStats, store.Seeds | None, str, bool]]:
    if not specs:
        return
    digests = digests.copy()
    projects = ts.Projects(settings, digests, set())

    def parse(path: str) -> tuple[SgNode, ts.Module]:
        with regular_file(base / path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
            source = stream.read(os.fstat(fd).st_size).decode("utf-8-sig", errors="replace")
        root = SgRoot(source, "tsx").root()
        return root, ts.describe_root(root, source)

    @cache
    def methods(path: str) -> Methods:
        return _methods(*parse(path))

    for path, prior in specs.items():

        def resolve(module: str, path: str = path) -> str:
            return projects.resolve(path, module, projects.owner(path))[0]

        if prior and all(digests.get(resolve(m), "") == h for m, h in prior[1].items()):
            yield path, prior, None, projects.owner(path).error, False
            continue
        root, info = parse(path)
        imports: Methods = {}
        deps = {}
        for alias, (module, name) in info.imports.items():
            if private(module) or mask(module) != module:
                continue
            dest = resolve(module)
            deps[module] = digests.get(dest, "")
            if dest:
                imports[alias] = methods(dest).get(name, {})
        gaps: Counter[str] = Counter()
        seeds, skipped = extract(root, imports, gaps)
        yield (
            path,
            (skipped, deps, dict(gaps)),
            seeds,
            projects.owner(path).error,
            bool(root.find(kind="ERROR")),
        )


def _constants(root: SgNode) -> Constants:
    constants: Constants = {}
    for decl in root.find_all(any=[{"kind": "variable_declarator"}, {"kind": "assignment_expression"}]):
        if ident := decl.field("name") or decl.field("left"):
            key = _scope(decl), ident.text()
            parent = decl.parent()
            constants[key] = (
                decl if key not in constants and parent and parent.text().startswith("const ") else None
            )
    return constants


class _Test:
    def __init__(self, title: str, constants: Constants, imports: Methods, line: int):
        path = re.search(r"(?:^|[\s=(\"'])(?:~|[A-Za-z]:|\.\.?)?/[^/\s]+/", title)
        self.title = "[withheld]" if path or private(title) else mask(" ".join(title.split()))
        self.line = line
        self.constants = constants
        self.imports = imports
        self.routes: dict[str, str] = {}
        self.bound: dict[str, tuple[str, Locator]] = {}
        self.seeds: store.Seeds = []
        self.skipped = 0

    def literal(self, text: str, node: SgNode, *, destination: bool = False) -> str:
        key = self.block, text
        if text in self.shadow or (key in self.constants and (None, text) in self.constants):
            return ""
        decl = self.constants.get(key, self.constants.get((None, text)))
        if decl and decl.range().end.index < node.range().start.index and (value := decl.field("value")):
            text = value.text()
        return _destination(text) if destination else _quoted(text)

    def navigate(self, page: str, url: str = "") -> None:
        self.bound = {k: v for k, v in self.bound.items() if v[0] != page}
        self.routes.pop(page, None)
        try:
            path = urlsplit(url).path
        except ValueError:
            return
        if path.startswith("/") and mask(path) == path and not private(path):
            self.routes[page] = path
            self.seeds.append((path, (self.title, self.line)))

    def origin(self, receiver: str) -> tuple[str, str]:
        decl = self.constants.get((self.block, receiver))
        if decl and (value := decl.field("value")):
            if ctor := value.field("constructor") or value.field("function"):
                return ctor.text(), (_args(value) or ["page"])[0]
        return receiver.removesuffix("(page)"), "page"

    def named_navigation(self, page: str, args: list[str], call: SgNode) -> None:
        if args and (args[0] == "page" or args[0] in self.routes):
            page = args.pop(0)
        url = self.literal(args[0], call, destination=True) if args else ""
        if not url:
            self.routes.clear()
            self.bound.clear()
        else:
            self.navigate(page, url)

    def helper(self, receiver: str, method: str, args: list[str], call: SgNode) -> None:
        origin, page = self.origin(receiver)
        if fixed := self.imports.get(origin, {}).get(method):
            self.navigate(page, fixed)
        elif method == "goto":
            first = self.literal(args[0], call, destination=True) if args else ""
            known = re.fullmatch(r"(?:[\w$]+\.)*page", receiver) or receiver in self.direct
            if not known and receiver not in self.routes:
                self.routes.clear()
                self.bound.clear()
            else:
                self.navigate(receiver, first)
        elif method in ("start", "visit", "open", "navigate"):
            self.named_navigation(page, args, call)
        elif receiver in self.routes:
            self.navigate(receiver)
        elif receiver and re.fullmatch(r"[\w$]+", origin):
            self.navigate(page)
        elif (
            method != "expect"
            and not receiver.startswith("expect(")
            and origin.rpartition(".")[2] not in _SELECTORS
            and not any("." + s + "(" in receiver for s in _SELECTORS)
        ):
            for active in list(self.routes):
                self.navigate(active)

    def control(self, call: SgNode, method: str, first: str, frames: list[str]) -> Locator | None:
        if not first:
            return None
        test_id = role = name = selector = ""
        if method == "getByTestId":
            test_id = first
        elif method == "getByRole":
            role, name = first, self.role_name(call)
        elif method in ("getByLabel", "getByText"):
            if NUMBER.match(first.strip()) or re.search(r"\bexact\s*:\s*false|\.\.\.", call.text()):
                return None
            selector = ("label:" if method == "getByLabel" else "text:") + first
        elif re.fullmatch(r"#[a-zA-Z_][\w-]*", first):
            selector = first
        elif match := re.fullmatch(r"""\[data-testid\s*=\s*['"]?([\w.-]+)['"]?\]""", first):
            test_id = match[1]
        chain = [self.literal(f[:-1].strip(), call) for f in frames if f.endswith(")")]
        if len(chain) != len(frames) or not all(chain):
            return None
        return source_locator(test_id, role, name, selector, " >> ".join(chain))

    def role_name(self, call: SgNode) -> str:
        if args := call.field("arguments"):
            arguments = [n for n in args.children() if n.is_named() and n.kind() != "comment"]
            if (
                len(arguments) != 2
                or arguments[1].kind() != "object"
                or re.search(r"\bexact\s*:\s*false|\.\.\.", arguments[1].text())
            ):
                return ""
            for pair in arguments[1].children():
                if re.match(r"name\s*:", pair.text()) and (value := pair.field("value")):
                    return self.literal(value.text(), call)
        return ""

    def selector(self, call: SgNode, receiver: str, method: str, args: list[str]) -> None:
        page, *frames = receiver.split(".frameLocator(")
        key = self.block, page
        if not re.fullmatch(r"[\w$.]+", page) or key in self.constants and not self.constants[key]:
            return
        first = self.literal(args[0], call) if args else ""
        control = self.control(call, method, first, frames)
        parent = call.parent()
        if not control or not parent:
            return
        if page not in self.routes:
            self.skipped += 1
        elif parent.kind() == "variable_declarator":
            if (ident := parent.field("name")) and self.constants.get((self.block, ident.text())) == parent:
                self.bound[ident.text()] = (page, control)
        elif parent.kind() in ("member_expression", "await_expression", "expression_statement") or (
            parent.kind() == "arguments"
            and (outer := parent.parent())
            and (fn := outer.field("function"))
            and fn.text() == "expect"
        ):
            self.seeds.append((self.routes[page], control))

    def run(self, block: SgNode) -> None:
        self.bound.clear()
        self.block = block
        callback = block.parent()
        params = callback.field("parameters") if callback else None
        self.shadow = set(re.findall(r"\w+", params.text())) if params else set()
        calls = block.find_all(kind="call_expression")
        self.direct = {
            fn.text().partition(".")[0]
            for call in calls
            if (fn := call.field("function")) and fn.text().rpartition(".")[2] in _SELECTORS
        }
        scopes = {block, callback}
        for call in calls:
            if _scope(call) not in scopes:
                self.routes.clear()
                self.bound.clear()
                continue
            if not (fn := call.field("function")):
                continue
            if fn.text() == "test.step" and (step := _simple_step(call)):
                scopes.add(step)
                continue
            receiver, _, method = re.sub(r"\s*\n\s*(?=\.)", "", fn.text()).rpartition(".")
            args = _args(call)
            if (
                fn.text() in ("test.skip", "test.fixme")
                or method == "frameLocator"
                or receiver in self.routes
                and method in ("waitForTimeout", "waitForSelector", "waitForLoadState")
            ):
                continue
            target = args[0] if method == "expect" and args else receiver
            if target in self.bound:
                owner, control = self.bound[target]
                self.seeds.append((self.routes[owner], control))
            elif method in _SELECTORS:
                self.selector(call, receiver, method, args)
            elif not (parent := call.parent()) or parent.kind() != "member_expression":
                self.helper(receiver, method, args, call)


def _body(call: SgNode) -> SgNode | None:
    args = call.field("arguments")
    if args:
        for arg in args.children():
            if arg.kind() in ("arrow_function", "function_expression"):
                return arg.field("body")
    return None


def _simple_step(call: SgNode) -> SgNode | None:
    block = _body(call)
    callback = block.parent() if block else None
    params = callback.field("parameters") if callback else None
    if not block or not params or params.text() != "()" or block.find(kind="variable_declarator"):
        return None
    return block


def _skip(block: SgNode) -> str:
    status = ""
    for step in block.find_all(kind="call_expression"):
        fn = step.field("function")
        if fn and fn.text() in ("test.skip", "test.fixme"):
            arg = (_args(step) or ["true"])[0]
            if arg == "true":
                return "always"
            if arg != "false":
                status = "conditional"
    return status


def _disabled(call: SgNode) -> bool:
    return any(
        a.kind() == "call_expression"
        and (outer := a.field("function"))
        and outer.text() in ("test.describe.skip", "describe.skip", "test.describe.fixme")
        for a in call.ancestors()
    )


def _cases(calls: list[SgNode], issues: Counter[str]) -> Iterator[tuple[SgNode, SgNode, list[SgNode]]]:
    hooks = [
        (_scope(c), block)
        for c in calls
        if (fn := c.field("function"))
        and fn.text() in ("test.beforeEach", "beforeEach", "test.beforeAll", "beforeAll")
        and (block := _body(c))
    ]
    for call in calls:
        fn = call.field("function")
        if not fn or fn.text() not in {"test", "it", "test.only", "it.only"} or _disabled(call):
            continue
        block = _body(call)
        if block:
            setups = [setup for scope, setup in hooks if not scope or scope in call.ancestors()]
            disabled = {_skip(b) for b in [*setups, block]} - {""}
            if not disabled:
                yield call, block, setups
            elif "always" not in disabled:
                issues["conditionally skipped tests"] += 1


def _class_locators(calls: list[SgNode], issues: Counter[str]) -> None:
    for call in calls:
        fn = call.field("function")
        if not fn or fn.text().rpartition(".")[2] not in _SELECTORS:
            continue
        cls = next((a for a in call.ancestors() if a.kind() == "class_declaration"), None)
        if cls and (key := cls.field("name")):
            name = key.text()
            if (
                private(name)
                or mask(name) != name
                or not re.fullmatch(r"[a-zA-Z_$][a-zA-Z0-9_$]{0,63}", name)
            ):
                name = "[withheld]"
            issues["unbound locators in " + name] += 1


def extract(root: SgNode, imports: Methods, issues: Counter[str] | None = None) -> tuple[store.Seeds, int]:
    seeds: store.Seeds = []
    skipped = 0
    constants = _constants(root)
    calls = root.find_all(kind="call_expression")
    if issues is None:
        issues = Counter()
    _class_locators(calls, issues)
    for call, block, setups in _cases(calls, issues):
        args = _args(call)
        if args:
            test = _Test(
                _quoted(args[0]) or "[dynamic title]", constants, imports, call.range().start.line + 1
            )
            for setup in setups:
                test.run(setup)
            test.run(block)
            seeds.extend(test.seeds)
            skipped += test.skipped
    return seeds, skipped


def gaps(batch: store.SyncBatch) -> dict[str, dict[str, int]]:
    found = {}
    for repo, files in batch.test_files.items():
        counts: Counter[str] = Counter()
        for _, _, issues in files.values():
            counts.update(issues)
        if counts:
            found[repo] = dict(counts)
    return found


def assertions(source: str) -> set[tuple[int, int, str]]:
    """Only direct, single-line matcher calls within a test can be cited."""
    result = set()
    root = SgRoot(source, "tsx").root()
    for test, block, _ in _cases(root.find_all(kind="call_expression"), Counter()):
        for call in block.find_all(kind="call_expression"):
            fn = call.field("function")
            if (
                not fn
                or _scope(call) != block
                or not re.fullmatch(r"expect\(.+\)\.(?:not\.)?to[A-Z]\w*", fn.text())
            ):
                continue
            span = call.range()
            if span.start.line == span.end.line:
                result.add((test.range().start.line + 1, span.start.line + 1, call.text()))
    return result


def sync(
    batch: store.SyncBatch,
    repo: str,
    specs: dict[str, store.SpecStats | None],
    ts_digests: dict[str, str],
    settings: dict[str, bytes],
    root: Path,
) -> set[str]:
    reused = set()
    for path, stats, seeds, problem, broken in analyze(specs, ts_digests, settings, root):
        batch.limitations[repo, path] = problem, broken
        batch.test_files.setdefault(repo, {})[path] = stats
        digest = ts_digests.pop(path)
        if seeds is None:
            reused.add(path)
            batch.reused += 1
        else:
            batch.changes.append(store.FileExtract(repo, path, digest, Path(path).suffix[1:], [], seeds))
    return reused
