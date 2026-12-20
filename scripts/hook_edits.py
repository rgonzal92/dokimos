"""File changes from Codex patches or a single Claude Code edit."""  # noqa: INP001 - standalone scripts

import re
from collections.abc import Iterator
from pathlib import Path

HEADER = re.compile(r"^\*\*\* (Add|Update|Delete) File: (.+)$", re.MULTILINE)


def edits(event: dict[str, object]) -> Iterator[tuple[Path, str | None, str | None]]:
    """Yield path, removed lines and added lines. None means the whole file."""
    args = event.get("tool_input")
    if not isinstance(args, dict):
        return
    cwd = Path(str(event.get("cwd") or "."))
    if event.get("tool_name") != "apply_patch":
        if args.get("file_path"):
            yield (cwd / args["file_path"]).resolve(), None, None
        return
    parts = HEADER.split(args.get("command", ""))
    for action, name, body in zip(parts[1::3], parts[2::3], parts[3::3], strict=True):
        lines = body.splitlines()
        added = "\n".join(line[1:] for line in lines if line.startswith("+"))
        removed = "\n".join(line[1:] for line in lines if line.startswith("-"))
        path = (cwd / name.strip()).resolve()
        if move := re.search(r"^\*\*\* Move to: (.+)$", body, re.MULTILINE):
            yield path, None, added
            yield (cwd / move[1].strip()).resolve(), None, added
        else:
            yield path, None if action == "Delete" else removed, added
