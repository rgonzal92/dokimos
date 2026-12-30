CREATE TABLE created_records (
    run_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    version TEXT NOT NULL DEFAULT '',
    operation TEXT NOT NULL DEFAULT '',
    created_ms INTEGER NOT NULL,
    cleaned_up_ms INTEGER,
    conflict_note TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (run_id, record_id)
);
CREATE TABLE app_facts (
    fact_id TEXT PRIMARY KEY,
    route_scope TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT '',
    build TEXT NOT NULL DEFAULT '',
    environment TEXT NOT NULL DEFAULT '',
    source_ref TEXT NOT NULL DEFAULT '',
    file_hash TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    verified_ms INTEGER NOT NULL,
    stale INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_app_facts_route ON app_facts (route_scope, stale);
