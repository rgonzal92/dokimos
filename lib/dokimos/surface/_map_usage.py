"""Measure CLI map commands without retaining their output."""

import argparse
import sqlite3
import sys
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from contextvars import ContextVar
from pathlib import Path
from time import monotonic_ns
from typing import TextIO, cast

from dokimos.store.usage import record_usage

_outcome: ContextVar[str | None] = ContextVar("map_usage_outcome", default=None)


class _CountOutput:
    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self.size = 0

    def write(self, text: str) -> int:
        result = self._stream.write(text)
        self.size += len(text.encode(errors="replace"))
        return result

    def __getattr__(self, name: str) -> object:
        return getattr(self._stream, name)


def cli(database: Path, argv: list[str], call: Callable[[], int]) -> int:
    command = argv[0] if argv else ""
    mode = argv[1] if command == "map" and len(argv) > 1 else command
    if mode not in ("context", "find", "trace", "impact", "unresolved", "sync"):
        return call()
    import subprocess

    start = monotonic_ns()
    stdout, stderr = _CountOutput(sys.stdout), _CountOutput(sys.stderr)
    token = _outcome.set("")
    status = "failed"
    try:
        with redirect_stdout(cast(TextIO, stdout)), redirect_stderr(cast(TextIO, stderr)):
            result = call()
        status = "failed" if result else "ok"
        return result
    except subprocess.TimeoutExpired:
        status = "timeout"
        raise
    except SystemExit as exc:
        status = "invalid" if exc.code else "ok"
        raise
    finally:
        status = _outcome.get() or status
        _outcome.reset(token)
        ms = (monotonic_ns() - start) // 1_000_000
        record_usage(database, "cli", mode, status, stdout.size + stderr.size, ms)


def note_error(exc: Exception) -> None:
    if _outcome.get() is None:
        return
    import subprocess

    if (
        isinstance(exc, subprocess.TimeoutExpired)
        or getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT
    ):
        _outcome.set("timeout")


def lookup_cli(
    database: Path,
    args: argparse.Namespace,
    mode: str,
    parser: argparse.ArgumentParser,
    start: float,
    clock: Callable[[], float],
) -> int:
    from dokimos.core.models import MapQuery
    from dokimos.surface.map_lookup import lookup

    if mode == "context" and (args.paste is not None or args.diff is not None):
        parser.error("Use --details with a route alone.")
    fields = {k: v for k, v in vars(args).items() if k in MapQuery.__struct_fields__}
    fields["mode"] = mode
    answer = lookup(database, MapQuery(**fields), start, clock)
    _outcome.set(answer.usage_outcome)
    if answer.outcome == "invalid":
        parser.error(answer.text)
    print(answer.text, file=sys.stdout if answer.outcome == "ok" else sys.stderr)
    return int(answer.outcome != "ok")
