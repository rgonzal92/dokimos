"""Collect bounded, private summaries. Never retain browser objects or raw payloads here."""

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import msgspec
from playwright.async_api import Error, Request

from dokimos.core.sanitize import mask, private
from dokimos.store.db import fingerprint

type Detail = dict[str, str | int]
_UNSAFE = re.compile(r"""(?ix)
(?:[a-z]+://|www\.|\S+@|\b[\w-]+\.[a-z]{2,}\b|\b\d+\.\d+\.)\S*
|\b(?:bearer|password|secret|cookie|authorization|token|session|api.key)\b.*
|\S*[=?:%/\\@]\S*|[\w-]{24,}|\b\w*\d\w*\b
|"[^"]*"|'[^']*'|\x60[^\x60]*\x60
""")


def activity_summary(counts: Mapping[str, int]) -> str:
    """Name each count of background activity in a stable order, as both browser hosts report it."""
    return " ".join(f"{kind}={n}" for kind, n in sorted(counts.items()))


def empty_counts() -> dict[str, int]:
    return dict(console=0, page=0, http=0, graphql_checked=0, graphql_errors=0, graphql_incomplete=0)


def endpoint(request: Request) -> str:
    url = urlsplit(request.url)
    return "endpoint " + fingerprint(request.method, url.scheme, url.hostname, url.port, url.path)[:12]


def message(text: str) -> str:
    if (
        len(text) > 2048
        or re.search(r"\b[A-Z0-9_]{6,}\b", text)
        or private(text)
        or mask(text) != text
        or any(s in text for s in "{}<>")
    ):
        return "[withheld]"
    return _UNSAFE.sub("[withheld]", " ".join(text.split()))[:200]


def label(value: str) -> str:
    return (
        value
        if re.fullmatch("[a-zA-Z-]{1,32}", value)
        and not (len(value) > 6 and value.isupper())
        and not private(value)
        else "[withheld]"
    )


def transport(value: str) -> str:
    return value if re.fullmatch("net::ERR_[A-Z_]{1,60}", value) else "transport failure"


def filename(url: str) -> str:
    name = url.split("?")[0].split("#")[0].split("/")[-1]
    stem, _, ext = name.rpartition(".")
    return label(stem) + "." + ext if ext in ("js", "ts", "jsx", "tsx", "mjs") else ""


def operation(request: Request) -> tuple[str, str]:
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
                return label(node.name.value) if node.name else "anonymous", node.operation.value
        return label(name) if isinstance(name, str) else "", "unknown"
    except (Error, GraphQLError, ValueError, RecursionError, AttributeError):
        return "", "unknown"


def errors(body: Any) -> list[str]:
    items = body if isinstance(body, list) else [body]
    result = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("errors"), list):
            continue
        for error in item["errors"]:
            if isinstance(error, dict) and isinstance(error.get("message"), str):
                result.append(message(error["message"]))
            if len(result) == 4:
                return result
    return result


@dataclass
class RequestState:
    graph: bool
    started: int
    phase: str
    responded: bool = False
    status: int = 0


class Diagnostics:
    def __init__(self) -> None:
        self.since = time.time_ns() // 1_000_000
        self.rows: list[Detail] = []
        self.dropped = self.size = 0

    def add(self, kind: str, at: int, phase: str, **fields: str | int) -> None:
        row: Detail = dict(kind=kind, at_ms=at, phase=phase, **fields)
        if kind.startswith("unassigned_"):
            row["window_start_ms"] = self.since
        self._keep(row)

    def _keep(self, row: Detail) -> None:
        kind = str(row["kind"])
        self.size += len(msgspec.json.encode(row)) + 1
        if self.size > 16382 or len(self.rows) >= 24:
            self.dropped += 1
            if kind.endswith(("graphql", "http")):
                for i, old in enumerate(self.rows):
                    if (
                        old["kind"] == "console"
                        and len(msgspec.json.encode(self.rows[:i] + [row] + self.rows[i + 1 :])) <= 16384
                    ):
                        self.rows[i] = row
                        break
        else:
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
        path = "/".join(label(s) if s else "" for s in urlsplit(request.url).path.split("/")[:10])
        row: Detail = dict(
            method=label(request.method),
            resource=label(request.resource_type),
            path=path,
            status=state.status,
            duration_ms=max(0, at - state.started),
            reason=reason,
            failure=transport(request.failure) if request.failure else "",
        )
        if state.graph:
            row["operation"], row["operation_kind"] = operation(request)
            row["message"] = detail[:200]
        self.add(kind, at, state.phase, started_ms=state.started, **row)


class Drained(NamedTuple):
    errors: tuple[str, ...]
    counts: dict[str, int]
    diagnostics: Diagnostics


def graphql_errors(body: object) -> int | None:
    items = body if isinstance(body, list) else [body]
    errors = 0
    for item in items:
        if not isinstance(item, dict) or (item.get("data") is None and not item.get("errors")):
            return None
        if item.get("data") is not None and not isinstance(item["data"], dict):
            return None
        if not isinstance(item.get("errors", []), list):
            return None
        errors += len(item.get("errors", []))
    return errors if items else None
