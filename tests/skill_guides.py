"""Follow mandatory conditional reads and step references from the command's actual guide."""

import re
from pathlib import Path

READ = re.compile(r"read and follow `\$\{CLAUDE_PLUGIN_ROOT\}/skills/([\w/-]+\.md)` before ")


def guide_text(path: Path) -> str:
    def include(match: re.Match[str]) -> str:
        guide = path.parent.parent / match[1]
        body = guide.read_text()
        assert body.strip()
        return "\n" + body + "\n"

    return READ.sub(include, path.read_text())


STEP = re.compile(r"^(?:## )?(\d+)\. ", re.MULTILINE)
REFERENCE = re.compile(r"\bsteps? (\d+(?:(?:, | and | or | to |[-–])\d+)*)", re.I)
NAMED_GUIDE = re.compile(
    r" (?:of|in) (?:\*\*([^*]+)\*\* in )?"
    r"(?:`\$\{CLAUDE_PLUGIN_ROOT\}/skills/([\w/-]+\.md)`|/dokimos:([\w-]+))"
)


def _named_steps(skills: Path, named: re.Match[str]) -> set[str]:
    section, guide, command = named.groups()
    path = skills / (guide or f"{command}/SKILL.md")
    text = path.read_text() if path.is_file() else ""
    if section:
        text = text.partition(f"## {section}\n")[2].partition("\n## ")[0]
    return set(STEP.findall(text))


def broken_step_references(path: Path) -> list[str]:
    """Return each reference to a missing step, or to another guide not named right after the step."""
    text = path.read_text()
    other_guide = re.compile(rf"\.md\b|\bguide\b|/dokimos:(?!{path.parent.name}\b)")
    broken = []
    for sentence in re.split(r"(?<=[.?!]) ", " ".join(text.split())):
        for reference in REFERENCE.finditer(sentence):
            rest = sentence[reference.end() :]
            if named := NAMED_GUIDE.match(rest):
                steps = _named_steps(path.parent.parent, named)
            elif rest.startswith(" of ") or other_guide.search(sentence):
                steps = set()
            else:
                steps = set(STEP.findall(text))
            if not set(re.findall(r"\d+", reference[1])) <= steps:
                broken.append(reference[0] + (named[0] if named else ""))
    return broken
