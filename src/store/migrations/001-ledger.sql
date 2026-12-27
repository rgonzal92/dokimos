CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    sha256 TEXT NOT NULL CHECK(length(sha256)=64)
) STRICT;

CREATE TABLE evidence_declarations (
    declaration_id TEXT PRIMARY KEY,
    purpose TEXT NOT NULL CHECK(purpose IN
        ('setting','contract','requirement','general_qa','observation','link')),
    repo_id TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    digest TEXT NOT NULL,
    declaration TEXT NOT NULL CHECK(json_valid(declaration))
) STRICT, WITHOUT ROWID;

CREATE TABLE plans (
    plan_id TEXT PRIMARY KEY,
    seeded_ms INTEGER NOT NULL,
    generation TEXT NOT NULL,
    details TEXT NOT NULL CHECK(json_valid(details))
) STRICT, WITHOUT ROWID;

CREATE TABLE plan_obligations (
    plan_id TEXT NOT NULL REFERENCES plans(plan_id),
    obligation_id TEXT NOT NULL,
    disposition TEXT NOT NULL CHECK(disposition IN
        ('covered','automated','partial','uncovered','deferred','blocked',
         'needs_confirmation','outside_browser','excluded','unknown')),
    digest TEXT NOT NULL,
    details TEXT NOT NULL CHECK(json_valid(details)),
    PRIMARY KEY(plan_id, obligation_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE plan_cases (
    plan_id TEXT NOT NULL REFERENCES plans(plan_id),
    case_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('PLANNED','UNCONFIRMED','BLOCKED')),
    details TEXT NOT NULL CHECK(json_valid(details)),
    PRIMARY KEY(plan_id, case_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE plan_gaps (
    plan_id TEXT NOT NULL REFERENCES plans(plan_id),
    position INTEGER NOT NULL,
    gap TEXT NOT NULL,
    advisory TEXT,
    PRIMARY KEY(plan_id, position)
) STRICT, WITHOUT ROWID;

CREATE TABLE plan_runs (
    link TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES plans(plan_id),
    run_id TEXT NOT NULL,
    selection TEXT NOT NULL CHECK(json_valid(selection)),
    UNIQUE(link, run_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    started_ms INTEGER NOT NULL,
    link TEXT,
    FOREIGN KEY(link, run_id) REFERENCES plan_runs(link, run_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE run_events (
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    event_no INTEGER NOT NULL CHECK(event_no>0),
    event TEXT NOT NULL CHECK(json_valid(event)),
    PRIMARY KEY(run_id, event_no)
) STRICT, WITHOUT ROWID;

CREATE TRIGGER run_events_update BEFORE UPDATE ON run_events BEGIN
    SELECT RAISE(ABORT, 'Run events are append-only');
END;

CREATE TRIGGER run_events_delete BEFORE DELETE ON run_events BEGIN
    SELECT RAISE(ABORT, 'Run events are append-only');
END;

CREATE TRIGGER run_events_replace BEFORE INSERT ON run_events
WHEN EXISTS (SELECT 1 FROM run_events WHERE run_id=new.run_id AND event_no=new.event_no) BEGIN
    SELECT RAISE(ABORT, 'Run events are append-only');
END;
