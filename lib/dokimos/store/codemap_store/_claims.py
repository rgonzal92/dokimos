"""Claim matching and setting links shared by Impact and Trace."""

from collections.abc import Iterator, Sequence

from dokimos.store.codemap_store._evidence import CODE_LEAD, OBSERVED, Entry
from dokimos.store.codemap_store._graph import SourceGraph


def matched_claims(
    declared: Sequence[tuple[Entry, str]],
    keys: set[str],
    sites: set[str],
    claims: dict[str, tuple[Entry, str]],
    needed: set[str],
) -> Iterator[tuple[Entry, str, str]]:
    """Add each new match to `claims` and yield it with its label and any target it requires.

    Only approved or declared claims add the settings they need to `needed`
    (test_only_expectations_widen_a_trace).
    """
    for entry, label in declared:
        if entry.spec.id in claims or not entry.matches(keys, sites):
            continue
        claims[entry.spec.id] = entry, label
        target = ""
        if label not in {CODE_LEAD, OBSERVED}:
            if entry.fact.when:
                needed.update(entry.fact.when.keys())
            if entry.fact.links_target():
                target = entry.fact.target
                needed.add(target)
        yield entry, label, target


def setting_writers(graph: SourceGraph, key: str) -> tuple[set[int], set[int]]:
    """Return the definitions that write a setting, then those that read it."""
    links = graph.setting(key)
    return {node for node, op in links if op == "writes"}, {node for node, op in links if op == "reads"}
