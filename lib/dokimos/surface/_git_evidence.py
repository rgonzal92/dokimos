"""Collect changed paths, Git coverage gaps and explicit ticket fixes."""

import re
from pathlib import Path

from dokimos.codemap.sync import GitRunner, untracked_sources
from dokimos.core.config import Repo
from dokimos.core.sanitize import shown


def _ticket_history(repo: Repo, key: str, git_fn: GitRunner) -> tuple[set[str], str, str]:
    """Read ticket paths and an explicit fix subject together. A path alone identifies no fix."""
    grep = f"--grep=(^|[^[:alnum:]]){key}([^[:alnum:]]|$)"
    log = git_fn(
        Path(repo.root).expanduser(),
        "log",
        "--extended-regexp",
        grep,
        "--format=%x00%x00%H %s",
        "--name-only",
        "-z",
        "--relative",
    )
    if log is None:
        return set(), "ticket history unavailable", ""
    paths, fix = set[str](), ""
    ticket = rf"\[?{key}\b\]?"
    verb = r"fix(?:es|ed)?\b"
    direct = re.compile(rf"{ticket}[: -]+{verb}|{verb}(?:\([^)]*\))?!?[: -]+{ticket}", re.I)
    for group in log.removeprefix("\0\0").split("\0\0\0"):
        header, _, files = group.partition("\0")
        commit, _, subject = header.partition(" ")
        if re.fullmatch("[a-f0-9]{40}|[a-f0-9]{64}", commit):
            if not fix and direct.match(subject):
                fix = f"linked Git fix {shown(repo.id)} {commit[:12]}"
            group = files.removeprefix("\n")
        paths.update(f"{repo.id}:{p}" for p in group.split("\0") if p)
    return paths, "", fix


def git_paths(repo: Repo, key: str, base: str | None, git_fn: GitRunner) -> tuple[set[str], str, str]:
    """Return verified paths, any coverage problem and a linked fix if found."""
    if base is None:
        return _ticket_history(repo, key, git_fn)
    root = Path(repo.root).expanduser()
    commit = git_fn(root, "rev-parse", "--verify", "--quiet", "--end-of-options", base + "^{commit}")
    if not commit or not commit.strip().isalnum():
        return set(), "base unavailable", ""
    fork = git_fn(root, "merge-base", commit.strip(), "HEAD")
    if not fork or not fork.strip().isalnum():
        return set(), "merge base unavailable", ""
    diff = git_fn(root, "diff", "--name-only", "-z", "--relative", fork.strip())
    raw = git_fn(root, "ls-files", "-z", "--others", "--exclude-standard", "--", ".")
    changed = {f"{repo.id}:{p}" for p in (diff or "").split("\0") if p}
    problems = []
    if diff is None:
        problems.append("could not compare tracked files")
    if raw is None:
        problems.append("could not list untracked sources")
    else:
        changed.update(f"{repo.id}:{path}" for path in untracked_sources(root, repo.role, raw))
    return changed, ", ".join(problems), ""
