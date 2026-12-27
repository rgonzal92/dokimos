CREATE TABLE findings (
    id INTEGER PRIMARY KEY,
    finding_id TEXT NOT NULL UNIQUE,
    fingerprint TEXT NOT NULL UNIQUE,
    route TEXT,
    ticket_key TEXT,
    severity TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN','VERIFIED FIXED','REOPENED')),
    title TEXT NOT NULL,
    symptom TEXT NOT NULL,
    endpoint TEXT,
    http_status INTEGER CHECK(http_status BETWEEN 100 AND 599),
    screenshot_path TEXT,
    first_seen_ms INTEGER NOT NULL,
    last_seen_ms INTEGER NOT NULL
) STRICT;

CREATE TABLE finding_pages (
    route TEXT NOT NULL,
    finding_id TEXT NOT NULL REFERENCES findings(finding_id) ON DELETE CASCADE,
    grouping TEXT NOT NULL DEFAULT 'initial' CHECK(grouping IN ('initial','uncertain','mapped')),
    PRIMARY KEY(route, finding_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE finding_batches (
    sequence INTEGER PRIMARY KEY,
    batch TEXT NOT NULL UNIQUE,
    finding_id TEXT NOT NULL REFERENCES findings(finding_id),
    route TEXT NOT NULL,
    trigger TEXT NOT NULL,
    dependency TEXT NOT NULL,
    digest TEXT NOT NULL,
    delivery TEXT NOT NULL,
    began_ms INTEGER NOT NULL,
    finished_ms INTEGER NOT NULL,
    verified INTEGER NOT NULL CHECK(verified IN (0,1)),
    transition TEXT CHECK(transition IN ('VERIFIED FIXED','REOPENED'))
) STRICT;

CREATE INDEX batches_by_finding ON finding_batches(finding_id, began_ms, batch);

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
