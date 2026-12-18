"""Keep production comments from excusing shortcuts or stating rules that nothing enforces.

Run `python tests/comment_rules.py FILE...` to check the lines a change adds to production files.
"""

import io
import re
import subprocess
import sys
import tokenize
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = (ROOT / "lib", ROOT / "hooks")
MARKER = re.compile(r"#\s*(?:noqa\b|type:|shortcut:|pragma\b)")
EXCUSE = re.compile(
    r"\b(?:workaround|hack|for now|temporar(?:y|ily)|quick fix|band-?aid|intentional(?:ly)?|on purpose"
    r"|(?:don't|do not) (?:remove|change|touch))\b",
    re.IGNORECASE,
)
RULE = re.compile(r"\b(?:never|always|must not|do not|don't)\b", re.IGNORECASE)
CITATION = re.compile(r"\b(test_\w+)|\bADR-(\d{4})\b")


def comments(path: Path) -> Iterator[tuple[int, str]]:
    """Plain comments with their line numbers. Suppression and `shortcut:` markers are skipped."""
    for token in tokenize.generate_tokens(io.StringIO(path.read_text()).readline):
        if token.type == tokenize.COMMENT and not MARKER.search(token.string):
            yield token.start[0], token.string


def added_lines(path: Path) -> set[int] | None:
    """Lines the working tree adds to the file, or None when Git does not track it (every line is new)."""
    git = ["git", "-C", str(ROOT)]
    tracked = subprocess.run(  # noqa: S603 - fixed read-only Git command
        [*git, "ls-files", "--error-unmatch", str(path)], capture_output=True, check=False
    )
    if tracked.returncode:
        return None
    diff = subprocess.run(  # noqa: S603 - fixed read-only Git command
        [*git, "diff", "-U0", "HEAD", "--", str(path)], capture_output=True, text=True, check=True
    ).stdout
    lines: set[int] = set()
    for start, count in re.findall(r"^@@ [^+]*\+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
        lines.update(range(int(start), int(start) + int(count or 1)))
    return lines


def problems(path: Path, lines: set[int] | None) -> list[str]:
    found = []
    name = path.relative_to(ROOT).as_posix()
    for number, text in comments(path):
        if lines is not None and number not in lines:
            continue
        if EXCUSE.search(text):
            found.append(
                f"{name}:{number} excuses a shortcut. Fix the root cause, or if a real limit forces it, "
                "write `# shortcut: <limit>, <when to upgrade>`."
            )
        elif RULE.search(text) and not CITATION.search(text):
            found.append(
                f"{name}:{number} states a rule nothing enforces. Pin it with a test and cite it, "
                "e.g. `# Never X (test_y)`, or delete the comment."
            )
    return found


def production_comments() -> Iterator[tuple[Path, int, str]]:
    for root in SOURCES:
        for path in sorted(root.rglob("*.py")):
            for number, text in comments(path):
                yield path, number, text


def main(args: list[str]) -> int:
    found = []
    for arg in args:
        path = Path(arg).resolve()
        if path.suffix == ".py" and path.is_file() and any(path.is_relative_to(root) for root in SOURCES):
            found += problems(path, added_lines(path))
    print(*found, sep="\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
