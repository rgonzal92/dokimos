ALTER TABLE app_facts ADD COLUMN scope_key TEXT NOT NULL DEFAULT '';
ALTER TABLE app_facts ADD COLUMN event_no INTEGER;
ALTER TABLE app_facts ADD COLUMN recovery_for TEXT REFERENCES findings(finding_id);
