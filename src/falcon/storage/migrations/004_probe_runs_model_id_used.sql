-- 004_probe_runs_model_id_used.sql: Record model_id actually used at the time of each probe run (P5-fix)
ALTER TABLE probe_runs ADD COLUMN model_id_used TEXT;

-- Backfill model_id_used from llm_sources for existing historical runs
UPDATE probe_runs
SET model_id_used = (
  SELECT model_id FROM llm_sources WHERE llm_sources.id = probe_runs.llm_source_id
)
WHERE model_id_used IS NULL;
