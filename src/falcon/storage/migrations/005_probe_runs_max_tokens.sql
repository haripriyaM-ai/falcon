-- 005_probe_runs_max_tokens.sql: Record optional max_tokens output cap on each probe run
ALTER TABLE probe_runs ADD COLUMN max_tokens INTEGER CHECK (max_tokens IS NULL OR max_tokens > 0);

