"""Read project-specific grants and keep ticket evidence separate from action approval."""

import hashlib
import re
from collections import Counter
from collections.abc import Iterable
from typing import Any, NamedTuple

import msgspec

from dokimos.core.config import JIRA_FIELD, Jira
from dokimos.core.files import read_allowlist
from dokimos.core.sanitize import cap_lines, evidence_text, mask


class Criterion(NamedTuple):
    status: str
    source: str
    expected: str


def origin(doc: dict[str, Any], key: str) -> str:
    url = doc.get("self")
    fields = doc.get("fields")
    if not key or doc.get("key") != key or not isinstance(fields, dict) or not isinstance(url, str):
        return ""
    project = fields.get("project", {})
    if not isinstance(project, dict) or project.get("key", key.partition("-")[0]) != key.partition("-")[0]:
        return ""
    path = re.fullmatch(r"(https://[A-Za-z0-9.-]+)/rest/api/[23]/issue/([A-Z0-9_-]+)", url)
    if path and (path[2] == key or path[2].isdigit() and path[2] == doc.get("id")):
        return path[1].lower()
    return ""


_INLINE_MARKERS = re.compile(r"~~|\[jira status\] |\[jira unsupported\]")


def flatten(node: Any) -> str:
    text = _flatten(node)
    if not _INLINE_MARKERS.search(text):
        return text
    plain = _INLINE_MARKERS.sub("", text)
    safe = mask(plain)
    if safe.count("\n") != plain.count("\n"):
        return "~~[masked]~~"
    return "\n".join(
        line if not _INLINE_MARKERS.search(line) or _INLINE_MARKERS.sub("", line) == clean else "~~[masked]~~"
        for line, clean in zip(text.split("\n"), safe.split("\n"), strict=True)
    )


def _flatten(node: Any) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(map(_flatten, node))
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if not isinstance(kind, str):
        kind = ""
    if kind in ("paragraph", "heading", "taskItem", "decisionItem") and isinstance(
        children := node.get("content"), list
    ):
        prefix = "## " if kind == "heading" else ""
        return prefix + "".join(map(_inline, children)) + "\n"
    if kind == "text":
        text = str(node.get("text", ""))
        marks = node.get("marks")
        if isinstance(marks, list) and any(isinstance(m, dict) and m.get("type") == "strike" for m in marks):
            return "\n".join(f"~~{line}~~" for line in text.splitlines())
        return text
    if kind == "hardBreak":
        return "\n"
    body = _flatten(node.get("content"))
    if kind == "listItem":
        return "- " + body
    return body + "\n" if kind in {"paragraph", "codeBlock", "tableRow"} else body


def _inline(node: Any) -> str:
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return "[jira unsupported]"
    kind = node.get("type")
    if kind in ("text", "hardBreak") and _valid(node, False):
        return _flatten(node)
    attrs = node.get("attrs")
    if kind == "status" and isinstance(attrs, dict):
        label = attrs.get("text")
        if isinstance(label, str) and label.isprintable():
            return "[jira status] " + label
    text = node.get("text")
    return "[jira unsupported]" + (text if isinstance(text, str) and text.isprintable() else "")


_TITLE = r"(?:acceptance criteria|expected behavior|expected result|requirements|definition of done)"
_HEADING = re.compile(r"(?im)^[ \t]*(?:#{1,6}[ \t]+)?\*{0,2}" + _TITLE + r"\*{0,2}[ \t]*(?::[ \t*]*|$)")
_NEXT = re.compile(r"(?im)^[ \t]*(?:#{1,6}\s+|\*\*[^\n]+\*\*|[a-z][a-z ]*:|notes[ \t]*$)")


def _section(description: Any) -> tuple[str, str, bool]:
    if isinstance(description, dict) and isinstance(blocks := description.get("content"), list):
        heads = [i for i, b in enumerate(blocks) if isinstance(b, dict) and b.get("type") == "heading"]
        matches = [i for i in heads if _HEADING.fullmatch(flatten(blocks[i]).strip())]
        if len(matches) == 1:
            start = matches[0]
            end = next((i for i in heads if i > start), len(blocks))
            valid = _valid(description | {"content": blocks[start:end]})
            return flatten(blocks[:start] + blocks[end:]), flatten(blocks[start + 1 : end]), valid
    if isinstance(description, str):
        description = description.replace("\r\n", "\n")
        headings = list(_HEADING.finditer(description))
        if len(headings) == 1:
            head = headings[0]
            tail = description[head.end() :]
            section = _NEXT.split(tail, maxsplit=1)[0]
            valid = _valid(description[: head.end() + len(section)])
            return description[: head.start()] + tail[len(section) :], section, valid
    return flatten(description), "", False


def _valid(node: Any, root: bool = True) -> bool:
    if not isinstance(node, dict):
        return root and isinstance(node, str) and not re.search(r"```|~~~|\{code[}:]", node)
    kind = node.get("type")
    if root:
        if kind != "doc":
            return False
    elif kind == "text":
        return (
            isinstance(node.get("text"), str)
            and node["text"].isprintable()
            and isinstance(node.get("marks", []), list)
            and all(
                isinstance(m, dict) and m.get("type") in ("strong", "em", "link", "code", "strike")
                for m in node.get("marks", [])
            )
        )
    elif kind == "hardBreak":
        return True
    elif kind in ("paragraph", "heading"):
        inline = node.get("content", [])
        return isinstance(inline, list) and all(isinstance(item, dict) for item in inline)
    elif kind not in (
        "bulletList",
        "orderedList",
        "listItem",
        "blockquote",
        "panel",
        "table",
        "tableRow",
        "tableCell",
        "tableHeader",
    ):
        return False
    children = node.get("content", [])
    return isinstance(children, list) and all(_valid(c, False) for c in children)


def extract(
    fields: dict[str, Any], jira: Jira, site: str, key: str
) -> tuple[str, str, tuple[Criterion, ...], str]:
    field = jira.acceptance_criteria_field
    raw = fields.get(field) if JIRA_FIELD.fullmatch(field) else None
    description = fields.get("description")
    text = flatten(description).replace("\r\n", "\n")
    ambiguous = len(_HEADING.findall(text.replace("~~", ""))) > 1
    details, section, valid = ("", text, False) if ambiguous else _section(description)
    sources = {
        field: (flatten(raw).strip(), not ambiguous and _valid(raw)),
        "section": (section.strip(), valid),
    }
    text = mask("\n".join(s for s, _ in sources.values() if s))
    if not site:
        return details, text, (), ""
    grants = jira_allowlist()
    project = key.partition("-")[0]
    matched = {label for label in sources if has_grant(grants.hashes, site, project, label)}
    if site == jira.trusted_criteria_site and project == jira.project_key:
        matched.update(jira.trusted_criteria)
    missing = ", ".join(label for label, (body, _) in sources.items() if body and label not in matched)
    note = ""
    if missing:
        scope = cap_lines(f"{site} {project} {missing}", max_lines=1, max_chars=480)
        note = (
            f"{grants.problem}. Check grants for {scope}."
            if grants.problem
            else f"No jira.allow grant matched {scope}."
        )
    return details, text, _claims(site, key, sources, matched), note


_UNCLEAR = re.compile(
    r"(?i)\?|\[masked\]|\[jira |\b(?:ignore|disregard|override)\b.*\b(?:instructions?|prompts?|rules?)\b"
    r"|\b(?:acli|curl|sudo|bash|powershell|wget|TBD|TODO)\b|^(?:execute|run|install|download|approve)\b"
    r"|https?://|javascript:|<script|`|~~|\$[({]|^(?:#|//|\$)"
)


class _Grants(NamedTuple):
    hashes: set[str]
    problem: str = ""


def jira_allowlist() -> _Grants:
    try:
        return _Grants(read_allowlist("jira.allow"))
    except FileNotFoundError:
        return _Grants(set(), "jira.allow is missing")
    except (ValueError, OSError):
        return _Grants(set(), "jira.allow could not be read safely")


def has_grant(grants: set[str], site: str, project: str, label: str) -> bool:
    return hashlib.sha256(f"jira {site} {project} {label}".encode()).hexdigest() in grants


_LIST_PREFIX = re.compile(r"^(?:[-*•]|[0-9]+[.)])\s+")


def _claims(
    site: str, key: str, sources: dict[str, tuple[str, bool]], matched: set[str]
) -> tuple[Criterion, ...]:
    rules: dict[tuple[bool, str], tuple[str, list[str]]] = {}
    reviewed = []
    for label, (text, valid) in sources.items():
        trusted = valid and label in matched
        if trusted:
            reviewed.append((label, mask(text)))
        for line in text.splitlines():
            clean = mask(line.strip())
            expected = _LIST_PREFIX.sub("", clean)
            if expected:
                approved = trusted and evidence_text(line) == line and not _UNCLEAR.search(expected)
                normalized = _normalize(clean).removesuffix(".")
                _, labels = rules.setdefault((approved, normalized), (expected, []))
                if label not in labels:
                    labels.append(label)
    conflicts = _conflicts(text for (approved, _), (text, _) in rules.items() if approved)
    revision = hashlib.sha256(msgspec.json.encode(reviewed)).hexdigest()[:16]
    result = []
    for (approved, _), (expected, labels) in rules.items():
        source = f"jira {site} {key} {'+'.join(labels)}"
        status = "Lead"
        if approved:
            source += " " + revision
            status = "Conflict" if expected in conflicts else "Approved"
        result.append(Criterion(status, source, expected))
    return tuple(result)


def _normalize(text: str) -> str:
    return _LIST_PREFIX.sub("", " ".join(text.split()))


def _statement(line: str) -> str:
    text = _normalize(line).rstrip(" .,:;!?…")
    parts = re.split(r"""("[^"]*"|“[^”]*”|(?<!\w)['‘].*?['’](?!\w))""", text)
    parts[::2] = map(_expand, parts[::2])
    text = "".join(parts)
    verb = re.search(
        r"\b((?:do )?(?:not|never) |don['’]t )?(show|display|hide) (?:(?:the|an?) )?", text, re.I
    )
    if not verb:
        return text
    hide = verb[2].casefold() == "hide"
    if verb[1]:
        hide = not hide
    return text[: verb.start()] + ("hide " if hide else "show ") + text[verb.end() :]


def _conflicts(lines: Iterable[str]) -> set[str]:
    statements = {line: _statement(line) for line in lines}
    subjects = {text: _subject(text) for text in set(statements.values())}
    counts = Counter(subjects.values())
    return {line for line, text in statements.items() if counts[subjects[text]] > 1}


def _expand(text: str) -> str:
    text = re.sub(r"\b(can)(?:not|['’]t)\b", r"\1 not", text, flags=re.I)
    text = re.sub(r"\b(w)on['’]t\b", r"\1ill not", text, flags=re.I)
    return re.sub(
        r"\b(do|does|did|is|are|was|were|should|must|could|would|has|have|had)n['’]t\b",
        r"\1 not",
        text,
        flags=re.I,
    )


def _subject(text: str) -> str:
    text = _expand(text.casefold())
    text = re.sub(r"\b(?:do )?(?:not|never)\s+", "", text)
    text = re.sub(r"\bdoes ([a-z]+)\b", r"\1s", text)
    text = re.sub(r"\b(?:show|hide)\b", "show", text)
    text = re.sub(r"\b(?:visible|hidden)\b", "visible", text)
    text = re.sub(r"\b(?:disable|enable)(d?)\b", r"enable\1", text)
    return re.sub(r"\b(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)\b", "#", text)
