CREATE TABLE legacy_imports (
    source TEXT PRIMARY KEY,
    digest TEXT NOT NULL CHECK(length(digest)=64),
    entries INTEGER NOT NULL CHECK(entries>=0)
) STRICT, WITHOUT ROWID;

CREATE TABLE legacy_navigation (
    route TEXT PRIMARY KEY,
    data TEXT NOT NULL CHECK(json_valid(data))
) STRICT, WITHOUT ROWID;
