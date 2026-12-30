DROP TABLE plan_obligations;
DROP TABLE plan_cases;
DROP TABLE plan_gaps;
DROP INDEX batches_by_finding;
ALTER TABLE plans DROP COLUMN generation;
ALTER TABLE plan_runs DROP COLUMN selection;
ALTER TABLE finding_batches DROP COLUMN began_ms;
CREATE INDEX batches_by_finding ON finding_batches(finding_id, sequence);
