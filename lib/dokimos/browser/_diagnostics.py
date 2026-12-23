"""Collect bounded, private summaries. Never retain browser objects or raw payloads here."""

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import groupby
from typing import NamedTuple
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import ConsoleMessage, Error, Request

from dokimos.core.report import AttemptOutcome, RawConsoleEntry
from dokimos.core.sanitize import mask, private
from dokimos.store.db import fingerprint

type Detail = dict[str, str | int]
_ROW_BUDGET = 16382
_UNSAFE = re.compile(r"""(?ix)
(?:[a-z]+://|www\.|\S+@|\b[\w-]+\.[a-z]{2,}\b|\b\d+\.\d+\.)\S*
|\b(?:bearer|password|secret|cookie|authorization|token|session|api.key)\b.*
|\S*[=?:%/\\@]\S*|[\w-]{24,}|\b\w*\d\w*\b
|"[^"]*"|'[^']*'|\x60[^\x60]*\x60
""")
_CONSOLE_WORDS = frozenset(
    "at blocked connection denied deprecated error expected failed for found from invalid load memory "
    "missing network not null of origin refused request resource response retry script startup timeout "
    "to unavailable unsupported warning".split()
)


def activity_summary(counts: Mapping[str, int]) -> str:
    """Name each count of background activity in a stable order, as both browser hosts report it."""
    return " ".join(f"{kind}={n}" for kind, n in sorted(counts.items()))


def empty_counts() -> dict[str, int]:
    return dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)


def endpoint(request: Request) -> str:
    url = urlsplit(request.url)
    return "endpoint " + fingerprint(request.method, url.scheme, url.hostname, url.port, url.path)[:12]


def _message(text: str) -> str:
    if (
        len(text) > 2048
        or re.search(r"\b[A-Z0-9_]{6,}\b", text)
        or private(text)
        or mask(text) != text
        or any(s in text for s in "{}<>")
    ):
        return "[withheld]"
    return _UNSAFE.sub("[withheld]", " ".join(text.split()))[:200]


def _console_preview(text: str) -> str:
    words = (word if word in _CONSOLE_WORDS else "[withheld]" for word in _message(text).lower().split())
    return " ".join(word for word, _ in groupby(words))[:200]


def _label(value: str) -> str:
    return (
        value
        if re.fullmatch("[a-zA-Z-]{1,32}", value)
        and not (len(value) > 6 and value.isupper())
        and not private(value)
        else "[withheld]"
    )


def _transport(value: str) -> str:
    return value if re.fullmatch("net::ERR_[A-Z_]{1,60}", value) else "transport failure"


def _filename(url: str) -> str:
    name = url.split("?")[0].split("#")[0].split("/")[-1]
    stem, _, ext = name.rpartition(".")
    return _label(stem) + "." + ext if ext in ("js", "ts", "jsx", "tsx", "mjs") else ""


def _operation(request: Request) -> tuple[str, str]:
    from graphql import GraphQLError, OperationDefinitionNode, parse

    try:
        data = request.post_data_json
        if not isinstance(data, dict):
            return "", "unknown"
        name = data.get("operationName")
        source = data.get("query")
        if isinstance(source, str) and len(source) <= 16384:
            nodes = [
                n
                for n in parse(source, max_tokens=2000).definitions
                if isinstance(n, OperationDefinitionNode) and (not name or n.name and n.name.value == name)
            ]
            if len(nodes) == 1:
                node = nodes[0]
                return _label(node.name.value) if node.name else "anonymous", node.operation.value
        return _label(name) if isinstance(name, str) else "", "unknown"
    except (Error, GraphQLError, ValueError, RecursionError, AttributeError):
        return "", "unknown"


def graphql_outcome(body: object) -> tuple[int, str] | None:
    items = body if isinstance(body, list) else [body]
    count = 0
    messages: list[str] = []
    for item in items:
        if (
            not isinstance(item, dict)
            or (item.get("data") is None and not item.get("errors"))
            or (item.get("data") is not None and not isinstance(item["data"], dict))
            or not isinstance(errs := item.get("errors", []), list)
        ):
            return None
        count += len(errs)
        for error in errs:
            if len(messages) < 4 and isinstance(error, dict) and isinstance(error.get("message"), str):
                messages.append(_message(error["message"]))
    return (count, " | ".join(messages)) if items else None


@dataclass
class RequestState:
    graph: bool
    started: int
    phase: str
    responded: bool = False
    status: int = 0


class Diagnostics:
    def __init__(self, *, keep_raw: bool = False) -> None:
        self.since = time.time_ns() // 1_000_000
        self.keep_raw = keep_raw
        self.rows: list[Detail] = []
        self._raw: list[tuple[Detail, RawConsoleEntry]] = []
        self.dropped = self.size = 0

    def _add(self, kind: str, at: int, phase: str, **fields: str | int) -> Detail:
        row: Detail = dict(kind=kind, at_ms=at, phase=phase, **fields)
        if kind.startswith("unassigned_"):
            row["window_start_ms"] = self.since
        self._keep(row)
        return row

    def page_error(self, kind: str, at: int, phase: str, error: Error) -> None:
        self._add(kind, at, phase, name=_label(error.name or "Error"), message=_message(error.message))

    def console(self, kind: str, at: int, phase: str, msg: ConsoleMessage, grant: str) -> Detail:
        extra = {"grant": grant} if grant else {}
        row = self._add(
            kind,
            at,
            phase,
            type=msg.type,
            message=_console_preview(msg.text),
            file=_filename(msg.location.get("url", "")),
            **extra,
        )
        if self.keep_raw and len(self._raw) < 24:
            loc = msg.location or {}
            self._raw.append(
                (
                    row,
                    RawConsoleEntry(
                        kind,
                        at,
                        phase,
                        msg.type,
                        msg.text[:8192],
                        str(loc.get("url", ""))[:2048],
                        int(loc.get("lineNumber", 0)),
                        int(loc.get("columnNumber", 0)),
                    ),
                )
            )
        return row

    def raw_entries(self) -> tuple[RawConsoleEntry, ...]:
        return tuple(
            msgspec.structs.replace(entry, kind=str(row["kind"]), grant=str(row.get("grant", "")))
            for row, entry in self._raw
        )

    def attach(self, outcome: AttemptOutcome, *, safe: bool) -> AttemptOutcome:
        rows, dropped = self.after(outcome.diagnostics, outcome.dropped)
        raw = (*outcome.raw_console, *self.raw_entries())[:24] if safe else ()
        return msgspec.structs.replace(outcome, diagnostics=rows, dropped=dropped, raw_console=raw)

    def _keep(self, row: Detail) -> None:
        kind = str(row["kind"])
        size = self.size + len(msgspec.json.encode(row)) + 1
        if size > _ROW_BUDGET or len(self.rows) >= 24:
            self.dropped += 1
            if kind.endswith(("graphql", "http")):
                for i, old in enumerate(self.rows):
                    if old["kind"] not in ("console", "notice"):
                        continue
                    replacement = size - len(msgspec.json.encode(old)) - 1
                    if replacement <= _ROW_BUDGET:
                        self.size = replacement
                        self.rows[i] = row
                        break
        else:
            self.size = size
            self.rows.append(row)

    def after(self, rows: tuple[Detail, ...], dropped: int) -> tuple[tuple[Detail, ...], int]:
        """Add these rows to an attempt's earlier ones, inside the limit for one attempt."""
        if not self.rows:
            return rows, dropped + self.dropped
        joined = Diagnostics()
        for row in (*rows, *self.rows):
            joined._keep(row)
        return tuple(joined.rows), joined.dropped + dropped + self.dropped

    def network(
        self, request: Request, at: int, state: RequestState, kind: str, reason: str, detail: str
    ) -> None:
        path = "/".join(_label(s) if s else "" for s in urlsplit(request.url).path.split("/")[:10])
        row: Detail = dict(
            method=_label(request.method),
            resource=_label(request.resource_type),
            path=path,
            status=state.status,
            duration_ms=max(0, at - state.started),
            reason=reason,
            failure=_transport(request.failure) if request.failure else "",
        )
        if state.graph:
            row["operation"], row["operation_kind"] = _operation(request)
            row["message"] = detail[:200]
        self._add(kind, at, state.phase, started_ms=state.started, **row)


class Drained(NamedTuple):
    errors: tuple[str, ...]
    counts: dict[str, int]
    diagnostics: Diagnostics
