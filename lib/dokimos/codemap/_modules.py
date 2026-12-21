"""Load saved TypeScript modules only when the current sync needs them."""

import sqlite3
from collections.abc import Iterator, Mapping

import msgspec

from dokimos.codemap import ts
from dokimos.store import codemap_store as store

_MOD_DECODER = msgspec.json.Decoder(ts.Module)


class LazyModules(Mapping[str, ts.Module]):
    """Load per-file TS Module JSON lazily from indexed_files.module_json."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        repo_id: str,
        paths: set[str],
        legacy: dict[str, ts.Module] | None = None,
    ) -> None:
        self._conn = conn
        self._repo = repo_id
        self._paths = set(legacy) if legacy is not None else set(paths)
        self._cache: dict[str, ts.Module] = dict(legacy) if legacy is not None else {}
        self._preloaded = legacy is not None

    def preload(self) -> None:
        if self._preloaded:
            return
        self._preloaded = True
        for path, raw in store.load_repo_modules_raw(self._conn, self._repo).items():
            if path not in self._cache:
                self._cache[path] = _MOD_DECODER.decode(raw)

    def __getitem__(self, key: str) -> ts.Module:
        if key in self._cache:
            return self._cache[key]
        if key not in self._paths:
            raise KeyError(key)
        raw = store.load_repo_module_raw(self._conn, self._repo, key)
        if raw is None:
            raise KeyError(key)
        mod = _MOD_DECODER.decode(raw)
        self._cache[key] = mod
        return mod

    def __iter__(self) -> Iterator[str]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)

    def __contains__(self, key: object) -> bool:
        return key in self._paths
