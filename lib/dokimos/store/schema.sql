CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE repos (
    repo_id TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    role TEXT NOT NULL,
    head_sha TEXT,
    last_synced_ms INTEGER
) STRICT, WITHOUT ROWID;

CREATE TABLE pages (
    page_id INTEGER PRIMARY KEY,
    route_pattern TEXT NOT NULL UNIQUE,
    host_route TEXT,
    section_path TEXT,
    title TEXT,
    frame_chain TEXT NOT NULL DEFAULT '',
    churn_30d INTEGER NOT NULL DEFAULT 0,
    last_tested_ms INTEGER
) STRICT;

CREATE TABLE route_samples (
    route_pattern TEXT NOT NULL,
    sample_path TEXT NOT NULL,
    source TEXT NOT NULL,
    updated_ms INTEGER NOT NULL,
    PRIMARY KEY(route_pattern, sample_path)
) STRICT, WITHOUT ROWID;

CREATE TABLE locator_cache (
    page_id INTEGER NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
    intent TEXT NOT NULL,
    frame_chain TEXT NOT NULL DEFAULT '',
    test_id TEXT,
    aria_role TEXT,
    aria_name TEXT,
    stable_selector TEXT,
    heal_count INTEGER NOT NULL DEFAULT 0,
    hit_count INTEGER NOT NULL DEFAULT 0,
    a11y_regressed INTEGER NOT NULL DEFAULT 0,
    updated_ms INTEGER NOT NULL,
    PRIMARY KEY(page_id, intent)
) STRICT, WITHOUT ROWID;

CREATE TABLE nav_macros (
    name TEXT PRIMARY KEY,
    target_page_id INTEGER NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
    steps TEXT NOT NULL CHECK(json_valid(steps)),
    ok_count INTEGER NOT NULL DEFAULT 0,
    fail_count INTEGER NOT NULL DEFAULT 0,
    updated_ms INTEGER NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE indexed_files (
    repo_id TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    blake3_hash TEXT NOT NULL,
    lang TEXT NOT NULL,
    last_synced_ms INTEGER NOT NULL,
    module_json TEXT,
    PRIMARY KEY(repo_id, rel_path)
) STRICT, WITHOUT ROWID;

CREATE TABLE code_nodes (
    node_id INTEGER PRIMARY KEY,
    repo_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    terms TEXT NOT NULL,
    line INTEGER,
    attrs TEXT,
    UNIQUE(repo_id, rel_path, kind, name),
    FOREIGN KEY(repo_id, rel_path) REFERENCES indexed_files(repo_id, rel_path) ON DELETE CASCADE
) STRICT;

CREATE TABLE code_edges (
    src INTEGER NOT NULL REFERENCES code_nodes(node_id) ON DELETE CASCADE,
    dst INTEGER NOT NULL REFERENCES code_nodes(node_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    PRIMARY KEY(src, dst, kind)
) STRICT, WITHOUT ROWID;

CREATE TABLE schema_constraints (
    id INTEGER PRIMARY KEY,
    node_id INTEGER NOT NULL REFERENCES code_nodes(node_id) ON DELETE CASCADE,
    field TEXT NOT NULL,
    rule TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '',
    UNIQUE(node_id, field, rule, value)
) STRICT;

CREATE TABLE page_nodes (
    page_id INTEGER NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
    node_id INTEGER NOT NULL REFERENCES code_nodes(node_id) ON DELETE CASCADE,
    PRIMARY KEY(page_id, node_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE findings (
    id INTEGER PRIMARY KEY,
    finding_id TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL UNIQUE,
    page_id INTEGER REFERENCES pages(page_id),
    ticket_key TEXT,
    severity TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    title TEXT NOT NULL,
    symptom TEXT NOT NULL,
    endpoint TEXT,
    http_status INTEGER,
    screenshot_path TEXT,
    first_seen_ms INTEGER NOT NULL,
    last_seen_ms INTEGER NOT NULL
) STRICT;

CREATE VIRTUAL TABLE code_fts USING fts5(
    name, terms, content='code_nodes', content_rowid='node_id', tokenize='porter unicode61'
);

CREATE TRIGGER code_nodes_insert AFTER INSERT ON code_nodes BEGIN
    INSERT INTO code_fts(rowid, name, terms) VALUES (new.node_id, new.name, new.terms);
END;

CREATE TRIGGER code_nodes_delete AFTER DELETE ON code_nodes BEGIN
    INSERT INTO code_fts(code_fts, rowid, name, terms)
    VALUES ('delete', old.node_id, old.name, old.terms);
END;

CREATE TRIGGER code_nodes_update AFTER UPDATE OF name, terms ON code_nodes BEGIN
    INSERT INTO code_fts(code_fts, rowid, name, terms)
    VALUES ('delete', old.node_id, old.name, old.terms);
    INSERT INTO code_fts(rowid, name, terms) VALUES (new.node_id, new.name, new.terms);
END;

CREATE VIRTUAL TABLE findings_fts USING fts5(
    title, symptom, content='findings', content_rowid='id', tokenize='porter unicode61'
);

CREATE TRIGGER findings_insert AFTER INSERT ON findings BEGIN
    INSERT INTO findings_fts(rowid, title, symptom) VALUES (new.id, new.title, new.symptom);
END;

CREATE TRIGGER findings_delete AFTER DELETE ON findings BEGIN
    INSERT INTO findings_fts(findings_fts, rowid, title, symptom)
    VALUES ('delete', old.id, old.title, old.symptom);
END;

CREATE TRIGGER findings_update AFTER UPDATE OF title, symptom ON findings BEGIN
    INSERT INTO findings_fts(findings_fts, rowid, title, symptom)
    VALUES ('delete', old.id, old.title, old.symptom);
    INSERT INTO findings_fts(rowid, title, symptom) VALUES (new.id, new.title, new.symptom);
END;

PRAGMA user_version = 1;
