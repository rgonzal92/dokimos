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
    frame_from_source INTEGER NOT NULL DEFAULT 0,
    page_objects TEXT,
    churn_30d INTEGER NOT NULL DEFAULT 0,
    last_tested_ms INTEGER
) STRICT;

CREATE TABLE route_samples (
    page_id INTEGER NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
    sample_path TEXT NOT NULL,
    source TEXT NOT NULL,
    updated_ms INTEGER NOT NULL,
    PRIMARY KEY(page_id, sample_path)
) STRICT, WITHOUT ROWID;

CREATE TABLE indexed_files (
    file_id INTEGER PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    blake3_hash TEXT NOT NULL,
    lang TEXT NOT NULL,
    last_synced_ms INTEGER NOT NULL,
    module_json TEXT,
    UNIQUE(repo_id, rel_path)
) STRICT;

CREATE TABLE code_nodes (
    node_id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES indexed_files(file_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    terms TEXT NOT NULL,
    line INTEGER,
    attrs TEXT,
    UNIQUE(file_id, kind, name)
) STRICT;

CREATE INDEX idx_code_nodes_name ON code_nodes(name COLLATE NOCASE);

CREATE INDEX idx_code_nodes_kind ON code_nodes(kind);

CREATE TABLE code_edges (
    src INTEGER NOT NULL REFERENCES code_nodes(node_id) ON DELETE CASCADE,
    dst INTEGER NOT NULL REFERENCES code_nodes(node_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    PRIMARY KEY(src, kind, dst)
) STRICT, WITHOUT ROWID;

CREATE INDEX idx_code_edges_reverse ON code_edges(dst, kind, src);

CREATE TABLE unresolved_refs (
    ref_id INTEGER PRIMARY KEY,
    repo_id TEXT NOT NULL REFERENCES repos(repo_id) ON DELETE CASCADE,
    file_id INTEGER REFERENCES indexed_files(file_id) ON DELETE CASCADE,
    src_node_id INTEGER REFERENCES code_nodes(node_id) ON DELETE CASCADE,
    rel_path TEXT NOT NULL,
    line INTEGER NOT NULL,
    target_symbol TEXT,
    expected_kind TEXT,
    reason TEXT NOT NULL
) STRICT;

CREATE INDEX idx_unresolved_refs_node ON unresolved_refs(src_node_id);

CREATE INDEX idx_unresolved_refs_file ON unresolved_refs(file_id);

CREATE INDEX idx_unresolved_refs_repo ON unresolved_refs(repo_id);

CREATE TABLE locator_cache (
    locator_id INTEGER PRIMARY KEY,
    owner_node_id INTEGER REFERENCES code_nodes(node_id) ON DELETE SET NULL,
    from_source INTEGER NOT NULL DEFAULT 0,
    intent TEXT NOT NULL,
    test_id TEXT,
    aria_role TEXT,
    aria_name TEXT,
    stable_selector TEXT,
    strategy TEXT GENERATED ALWAYS AS (CASE
        WHEN test_id IS NOT NULL THEN 'testId'
        WHEN aria_role IS NOT NULL AND aria_name IS NOT NULL THEN 'role'
        WHEN stable_selector LIKE 'label:%' THEN 'label'
        WHEN stable_selector LIKE 'text:%' THEN 'text'
        WHEN stable_selector IS NOT NULL THEN 'css'
        WHEN aria_name IS NOT NULL THEN 'label'
        WHEN aria_role IS NOT NULL THEN 'role'
    END) VIRTUAL,
    selector_value TEXT GENERATED ALWAYS AS (CASE strategy
        WHEN 'testId' THEN test_id
        WHEN 'role' THEN aria_role
        WHEN 'label' THEN coalesce(substr(stable_selector, 7), aria_name)
        WHEN 'text' THEN substr(stable_selector, 6)
        WHEN 'css' THEN stable_selector
    END) VIRTUAL,
    name TEXT GENERATED ALWAYS AS (aria_name) VIRTUAL,
    element_kind TEXT GENERATED ALWAYS AS (aria_role) VIRTUAL
) STRICT;

CREATE INDEX idx_locator_cache_owner ON locator_cache(owner_node_id);

CREATE TABLE page_locators (
    page_id INTEGER NOT NULL REFERENCES pages(page_id) ON DELETE CASCADE,
    intent TEXT NOT NULL,
    locator_id INTEGER NOT NULL REFERENCES locator_cache(locator_id) ON DELETE CASCADE,
    frame_chain TEXT NOT NULL DEFAULT '',
    seeded INTEGER NOT NULL DEFAULT 0,
    handler TEXT,
    heal_count INTEGER NOT NULL DEFAULT 0,
    hit_count INTEGER NOT NULL DEFAULT 0,
    a11y_regressed INTEGER NOT NULL DEFAULT 0,
    updated_ms INTEGER NOT NULL,
    area TEXT,
    PRIMARY KEY(page_id, intent)
) STRICT, WITHOUT ROWID;

CREATE INDEX idx_page_locators_locator ON page_locators(locator_id);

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

CREATE INDEX idx_page_nodes_node ON page_nodes(node_id);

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

PRAGMA user_version = 3;
