"""Caller conditions and positional inputs, carried from callers to the definitions they reach."""

import re
from collections import defaultdict
from collections.abc import Iterator
from graphlib import CycleError, TopologicalSorter

from dokimos.codemap.trace._run import Run
from dokimos.core.models import Effect
from dokimos.core.sanitize import shown as safe
from dokimos.store.codemap_store import SourceGraph

type Context = tuple[str, tuple[str, ...]]
type Contexts = dict[int, set[Context]]

_DIRECT: Context = ("", ())
_LINKS = {"event": "event", "calls": "call", "renders": "render"}


def _substitute(text: str, args: dict[str, str]) -> str:
    if not args:
        return text
    # Never substitute a member name, a literal setting key or a compared value.
    return re.sub(r'"[^"]*"|\w+\([\w.]*\)|(?<![\w.])\w+(?![\w(])', lambda m: args.get(m[0], m[0]), text)


def bind(effect: Effect, parameters: tuple[str, ...], context: Context) -> Effect:
    """Read an effect under one caller's condition and arguments."""
    guard, values = context
    args = dict(zip(parameters, values, strict=False))
    return Effect(
        effect.line,
        effect.action,
        _substitute(effect.subject, args) if effect.action in {"returns", "displays"} else effect.subject,
        _substitute(effect.value, args) if effect.action in {"writes", "sets"} else effect.value,
        " && ".join(filter(None, (guard, _substitute(effect.when, args)))),
    )


def _through(effect: Effect, parameters: tuple[str, ...], context: Context) -> Context:
    guard, values = context
    args = dict(zip(parameters, values, strict=False))
    event = effect.subject if effect.action == "event" else ""
    chain = " && ".join(filter(None, (guard, _substitute(effect.when, args), event)))
    passed = effect.value.split(", ") if effect.action == "calls" and effect.value else ()
    return chain, tuple(_substitute(v, args) for v in passed)


def _reached(g: SourceGraph, src: int, selected: set[int]) -> Iterator[tuple[int, list[Effect]]]:
    """Yield each linked definition with the effects that reach it, or none for an unconditional path."""
    item = g.nodes[src].item
    jumped = src in g.jumps
    effects: dict[tuple[str, str], list[Effect]] = defaultdict(list)
    for effect in item.effects:
        if kind := _LINKS.get(effect.action):
            name = effect.value if kind == "event" else effect.subject
            effects[kind, "" if jumped and kind == "call" else name].append(effect)
    for kind, dest in g.out[src]:
        if dest in selected and kind in _LINKS.values():
            direct = item.ambiguous or (src, kind, dest) in g.tentative
            name = "" if jumped else g.nodes[dest].item.name
            # Routes have no call effect. Keep the direct path alongside conditional callers.
            yield dest, [] if direct else effects.get((kind, name), [])


def paths(run: Run, g: SourceGraph, selected: set[int]) -> Contexts:
    """Carry alternative caller guards and positional inputs separately, without unrolling cycles."""
    contexts: Contexts = defaultdict(set)
    sorter: TopologicalSorter[int] = TopologicalSorter()
    calls: dict[int, list[tuple[int, Effect]]] = defaultdict(list)
    for src in selected:
        g.check()
        for dest, effects in _reached(g, src, selected):
            if effects:
                sorter.add(dest, src)
                calls[src].extend((dest, effect) for effect in effects)
            else:
                contexts[dest].add(_DIRECT)
    try:
        sorter.prepare()
    except CycleError:
        run.add_gap("Cyclic dependencies. Check independent support.")
    while sorter.is_active():
        for src in sorter.get_ready():
            sorter.done(src)
            for context in contexts[src] or {_DIRECT}:
                g.check()
                for dst, effect in calls[src]:
                    chain, values = _through(effect, g.nodes[src].item.parameters, context)
                    if len(chain) > 300 or any(len(v) > 160 for v in values) or len(contexts[dst]) >= 32:
                        site = safe(g.nodes[dst].site)
                        run.add_gap("partial: additional caller conditions unknown at " + site, tier=0)
                    else:
                        contexts[dst].add((chain, values))
            g.check()
    return contexts
