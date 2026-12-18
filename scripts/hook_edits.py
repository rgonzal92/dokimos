"""File paths and added lines from Codex patches or a single Claude Code edit."""  # noqa: INP001 - standalone scripts

import re
from collections.abc import Iterator
from pathlib import Path

HEADER = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", re.MULTILINE)


def edits(event: dict[str, object]) -> Iterator[tuple[Path, str | None]]:
    args = event.get("tool_input")
    if not isinstance(args, dict):
        return
    cwd = Path(str(event.get("cwd") or "."))
    if event.get("tool_name") != "apply_patch":
        if args.get("file_path"):
            yield (cwd / args["file_path"]).resolve(), None
        return
    parts = HEADER.split(args.get("command", ""))
    for name, body in zip(parts[1::2], parts[2::2], strict=True):
        added = "\n".join(line[1:] for line in body.splitlines() if line.startswith("+"))
        yield (cwd / name.strip()).resolve(), added
        if move := re.search(r"^\*\*\* Move to: (.+)$", body, re.MULTILINE):
            yield (cwd / move[1].strip()).resolve(), added
