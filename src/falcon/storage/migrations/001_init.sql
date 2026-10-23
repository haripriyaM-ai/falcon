-- 001_init.sql — Falcon database schema
-- Order of creation per BACKEND_SCHEMA.md §8.1

-- 1. schema_version
CREATE TABLE schema_version (
  version    INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  applied_at TEXT NOT NULL
);

-- 2. Datasets, models and configuration (§2)
CREATE TABLE llm_sources (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,                       -- short handle used in CLI: --source <name>
  kind        TEXT NOT NULL CHECK (kind IN ('commercial','open_source')),
  provider    TEXT,
  model_id    TEXT NOT NULL,                              -- identifier sent to the endpoint
  base_url    TEXT,                                       -- OpenAI-compatible endpoint; NULL for ReplayClient sources
  created_at  TEXT NOT NULL
);

CREATE TABLE dataset_snapshots (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,
  created_at  TEXT NOT NULL,
  row_count   INTEGER NOT NULL CHECK (row_count >= 0),
  sha256      TEXT NOT NULL CHECK (length(sha256) = 64),  -- SHA-256 of the canonical CSV export (see §7.4)
  split_seed  INTEGER NOT NULL,
  config_json TEXT NOT NULL CHECK (json_valid(config_json)),  -- §7.3
  notes       TEXT
);

CREATE TABLE dataset_samples (
  id              INTEGER PRIMARY KEY,
  snapshot_id     INTEGER NOT NULL REFERENCES dataset_snapshots(id) ON DELETE CASCADE,
  role            TEXT NOT NULL CHECK (role IN ('A','B_REF','B_EVAL')),
  ecosystem       TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),
  normalized_name TEXT NOT NULL,
  group_key       TEXT NOT NULL,                          -- normalized_name with '-', '_', '.' removed (A8 grouping)
  label           INTEGER NOT NULL CHECK (label IN (0,1)),
  source_kind     TEXT NOT NULL CHECK (source_kind IN
                    ('probe','external_spracklen','external_depscope',
                     'n1_llm_resolving','n2_popular','n3_random','n4_recent',
                     'b_reference','osv_malicious')),
  source_llm_id   INTEGER REFERENCES llm_sources(id),
  split           TEXT NOT NULL CHECK (split IN ('train','val','test','stress')),
  collected_at    TEXT NOT NULL,
  UNIQUE (snapshot_id, role, ecosystem, normalized_name),
  -- label 1 exactly for the positive source kinds
  CHECK ((label = 1) = (source_kind IN ('probe','external_spracklen','external_depscope','osv_malicious'))),
  -- role/source consistency
  CHECK ((role = 'A'     AND source_kind IN ('probe','external_spracklen','external_depscope',
                                              'n1_llm_resolving','n2_popular','n3_random','n4_recent'))
      OR (role = 'B_REF'  AND source_kind = 'b_reference')
      OR (role = 'B_EVAL' AND source_kind = 'osv_malicious')),
  CHECK (split <> 'stress' OR source_kind = 'n4_recent'),     -- A34
  CHECK (role = 'A' OR split IN ('train','test')),            -- A35
  CHECK (source_llm_id IS NULL OR source_kind IN ('probe','n1_llm_resolving'))
);

CREATE TABLE model_versions (
  id                  INTEGER PRIMARY KEY,
  model_type          TEXT NOT NULL CHECK (model_type IN ('A','B')),
  version             TEXT NOT NULL,                       -- e.g. '2026-11-03-001'
  variant             TEXT NOT NULL,
  ecosystems_json     TEXT NOT NULL CHECK (json_valid(ecosystems_json)),  -- e.g. ["pypi","npm"]
  dataset_snapshot_id INTEGER NOT NULL REFERENCES dataset_snapshots(id),
  artifact_dir        TEXT NOT NULL,                       -- relative to models.dir
  artifact_sha256     TEXT NOT NULL CHECK (length(artifact_sha256) = 64),     -- of model.joblib
  feature_spec_sha256 TEXT NOT NULL CHECK (length(feature_spec_sha256) = 64), -- of feature_spec.json
  seed                INTEGER NOT NULL,
  metrics_json        TEXT NOT NULL CHECK (json_valid(metrics_json)),         -- §7.2
  is_active           INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0,1)),
  created_at          TEXT NOT NULL,
  activated_at        TEXT,
  UNIQUE (model_type, version),
  CHECK (model_type <> 'A' OR variant IN ('A0','A1','A2','A3')),
  CHECK (model_type <> 'B' OR variant IN ('iforest','supervised_lr')),
  CHECK (is_active = 0 OR activated_at IS NOT NULL)
);

CREATE TABLE fusion_configs (
  id                      INTEGER PRIMARY KEY,
  version                 INTEGER NOT NULL UNIQUE,
  a_review                REAL NOT NULL,
  a_high                  REAL NOT NULL,
  b_review                REAL NOT NULL,
  b_high                  REAL NOT NULL,
  max_missing_fraction    REAL NOT NULL,
  origin                  TEXT NOT NULL CHECK (origin IN ('default','validation_derived','manual')),
  derived_from_model_a_id INTEGER REFERENCES model_versions(id),
  derived_from_model_b_id INTEGER REFERENCES model_versions(id),
  notes                   TEXT,
  is_active               INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0,1)),
  created_at              TEXT NOT NULL,
  CHECK (0 <= a_review AND a_review <= a_high AND a_high <= 1),
  CHECK (0 <= b_review AND b_review <= b_high AND b_high <= 1),
  CHECK (0 <= max_missing_fraction AND max_missing_fraction <= 1),
  CHECK (origin <> 'validation_derived' OR derived_from_model_a_id IS NOT NULL OR derived_from_model_b_id IS NOT NULL)
);

-- 3. Registry cache and package graph (§4)
CREATE TABLE packages (
  id                   INTEGER PRIMARY KEY,
  ecosystem            TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),
  name                 TEXT NOT NULL,                      -- normalized
  first_release_at     TEXT,
  latest_release_at    TEXT,
  release_count        INTEGER CHECK (release_count IS NULL OR release_count >= 0),
  downloads_last_month INTEGER CHECK (downloads_last_month IS NULL OR downloads_last_month >= 0),
  dependents_count     INTEGER CHECK (dependents_count IS NULL OR dependents_count >= 0),   -- NULL in MVP (A30)
  summary              TEXT,
  has_repo_url         INTEGER CHECK (has_repo_url IS NULL OR has_repo_url IN (0,1)),
  payload_truncated    INTEGER NOT NULL DEFAULT 0 CHECK (payload_truncated IN (0,1)),
  fetched_at           TEXT NOT NULL,
  UNIQUE (ecosystem, name)
);

CREATE TABLE maintainers (
  id         INTEGER PRIMARY KEY,
  ecosystem  TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),
  handle     TEXT NOT NULL,                                -- lower-cased registry username/author string
  UNIQUE (ecosystem, handle)
);

CREATE TABLE package_maintainers (
  package_id    INTEGER NOT NULL REFERENCES packages(id)    ON DELETE CASCADE,
  maintainer_id INTEGER NOT NULL REFERENCES maintainers(id),
  PRIMARY KEY (package_id, maintainer_id)
);

CREATE TABLE package_dependencies (
  package_id      INTEGER NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
  dependency_name TEXT NOT NULL,                           -- normalized; not an FK (dependency may never have been fetched)
  PRIMARY KEY (package_id, dependency_name)
);

CREATE TABLE registry_cache (
  ecosystem       TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),
  normalized_name TEXT NOT NULL,
  resolution      TEXT NOT NULL CHECK (resolution IN ('resolves','not_found')),
  package_id      INTEGER REFERENCES packages(id) ON DELETE CASCADE,
  http_status     INTEGER NOT NULL,
  fetched_at      TEXT NOT NULL,
  expires_at      TEXT NOT NULL,                           -- fetched_at + 24 h (resolves) | + 1 h (not_found)
  PRIMARY KEY (ecosystem, normalized_name),
  CHECK ((resolution = 'resolves') = (package_id IS NOT NULL)),
  CHECK (expires_at > fetched_at)
);

-- 4. Request log (§3)
CREATE TABLE check_requests (
  id              INTEGER PRIMARY KEY,
  created_at      TEXT NOT NULL,
  source          TEXT NOT NULL CHECK (source IN ('cli','api','ide','monitor')),
  batch_id        TEXT,                                   -- UUID shared by the items of one batch call
  raw_identifier  TEXT NOT NULL,                          -- truncated to 256 chars before insert
  ecosystem       TEXT NOT NULL,                          -- as supplied (<= 32 chars); free text so UNSUPPORTED_ECOSYSTEM can be logged
  normalized_name TEXT,                                   -- NULL when status = 'invalid'
  version_spec    TEXT,
  status          TEXT NOT NULL CHECK (status IN ('ok','invalid','error')),
  error_code      TEXT,                                   -- INVALID_IDENTIFIER | UNSUPPORTED_ECOSYSTEM | MODEL_NOT_AVAILABLE | INTERNAL_ERROR
  error_message   TEXT,
  latency_ms      INTEGER CHECK (latency_ms IS NULL OR latency_ms >= 0),
  from_cache      INTEGER CHECK (from_cache IS NULL OR from_cache IN (0,1)),
  CHECK ((status = 'ok') = (error_code IS NULL)),
  CHECK (status <> 'ok' OR normalized_name IS NOT NULL)
);

CREATE TABLE verdicts (
  id                INTEGER PRIMARY KEY,
  check_request_id  INTEGER NOT NULL UNIQUE REFERENCES check_requests(id) ON DELETE CASCADE,
  ecosystem         TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),
  normalized_name   TEXT NOT NULL,
  resolution        TEXT NOT NULL CHECK (resolution IN ('resolves','not_found','unavailable')),
  tier              TEXT NOT NULL CHECK (tier IN ('LOW','REVIEW','HIGH')),
  category          TEXT NOT NULL CHECK (category IN
                      ('INSUFFICIENT_EVIDENCE','LIKELY_HALLUCINATED','POSSIBLY_HALLUCINATED','NOT_FOUND_LOW_SIGNAL',
                       'ANOMALOUS_RESOLVING_PACKAGE','SUSPICIOUS_RESOLVING_PACKAGE','NO_ANOMALY_SIGNALS')),
  score             REAL CHECK (score IS NULL OR (score >= 0 AND score <= 1)),
  missing_fraction  REAL CHECK (missing_fraction IS NULL OR (missing_fraction >= 0 AND missing_fraction <= 1)),
  model_version_id  INTEGER REFERENCES model_versions(id),
  fusion_config_id  INTEGER NOT NULL REFERENCES fusion_configs(id),
  package_id        INTEGER REFERENCES packages(id) ON DELETE SET NULL,
  watchlisted       INTEGER NOT NULL DEFAULT 0 CHECK (watchlisted IN (0,1)),
  evidence_json     TEXT NOT NULL CHECK (json_valid(evidence_json) AND json_type(evidence_json) = 'array'),
  features_json     TEXT CHECK (features_json IS NULL OR json_valid(features_json)),
  explanation       TEXT NOT NULL,
  created_at        TEXT NOT NULL,
  -- tier is determined by category (TRD §9)
  CHECK ((category = 'INSUFFICIENT_EVIDENCE'          AND tier = 'REVIEW')
      OR (category = 'LIKELY_HALLUCINATED'            AND tier = 'HIGH')
      OR (category = 'POSSIBLY_HALLUCINATED'          AND tier = 'REVIEW')
      OR (category = 'NOT_FOUND_LOW_SIGNAL'           AND tier = 'LOW')
      OR (category = 'ANOMALOUS_RESOLVING_PACKAGE'    AND tier = 'HIGH')
      OR (category = 'SUSPICIOUS_RESOLVING_PACKAGE'   AND tier = 'REVIEW')
      OR (category = 'NO_ANOMALY_SIGNALS'             AND tier = 'LOW')),
  -- category must fit the resolution (TRD §9; registry outage never yields HIGH, AC-07.2)
  CHECK (resolution <> 'unavailable' OR (category = 'INSUFFICIENT_EVIDENCE' AND score IS NULL AND model_version_id IS NULL)),
  CHECK (resolution <> 'not_found'   OR category IN ('LIKELY_HALLUCINATED','POSSIBLY_HALLUCINATED','NOT_FOUND_LOW_SIGNAL')),
  CHECK (resolution <> 'resolves'    OR category IN ('INSUFFICIENT_EVIDENCE','ANOMALOUS_RESOLVING_PACKAGE',
                                                       'SUSPICIOUS_RESOLVING_PACKAGE','NO_ANOMALY_SIGNALS')),
  -- a model ran for every resolution except 'unavailable'
  CHECK (resolution = 'unavailable' OR (model_version_id IS NOT NULL AND score IS NOT NULL))
);

CREATE TABLE feedback (
  id          INTEGER PRIMARY KEY,
  verdict_id  INTEGER NOT NULL REFERENCES verdicts(id) ON DELETE CASCADE,
  action      TEXT NOT NULL CHECK (action IN ('installed','cancelled','overridden','false_positive','confirmed_risk')),
  note        TEXT CHECK (note IS NULL OR length(note) <= 1000),
  source      TEXT NOT NULL CHECK (source IN ('cli','api','ide')),
  created_at  TEXT NOT NULL
);

-- 5. Monitoring (§5)
CREATE TABLE probe_runs (
  id                 INTEGER PRIMARY KEY,
  llm_source_id      INTEGER NOT NULL REFERENCES llm_sources(id),
  ecosystem          TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),
  prompts_file       TEXT NOT NULL,
  prompts_sha256     TEXT NOT NULL CHECK (length(prompts_sha256) = 64),
  temperature        REAL NOT NULL CHECK (temperature >= 0 AND temperature <= 2),
  prompts_attempted  INTEGER NOT NULL DEFAULT 0 CHECK (prompts_attempted >= 0),
  prompts_succeeded  INTEGER NOT NULL DEFAULT 0 CHECK (prompts_succeeded >= 0),
  status             TEXT NOT NULL CHECK (status IN ('running','completed','partial','failed')),
  error_message      TEXT,
  started_at         TEXT NOT NULL,
  finished_at        TEXT,
  CHECK (prompts_succeeded <= prompts_attempted),
  CHECK (status = 'running' OR finished_at IS NOT NULL)
);

CREATE TABLE probe_observations (
  id                  INTEGER PRIMARY KEY,
  probe_run_id        INTEGER NOT NULL REFERENCES probe_runs(id) ON DELETE CASCADE,
  prompt_id           TEXT NOT NULL,
  prompt_category     TEXT,
  response_sha256     TEXT NOT NULL CHECK (length(response_sha256) = 64),
  raw_identifier      TEXT NOT NULL,
  normalized_name     TEXT NOT NULL,
  ecosystem           TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),     -- equals probe_runs.ecosystem
  resolution_at_probe TEXT NOT NULL CHECK (resolution_at_probe IN ('resolves','not_found','unavailable')),
  observed_at         TEXT NOT NULL,
  UNIQUE (probe_run_id, prompt_id, normalized_name)
);

CREATE TABLE watchlist (
  id               INTEGER PRIMARY KEY,
  ecosystem        TEXT NOT NULL CHECK (ecosystem IN ('pypi','npm')),
  normalized_name  TEXT NOT NULL,
  status           TEXT NOT NULL CHECK (status IN ('watching','registered','dismissed')),
  first_seen_at    TEXT NOT NULL,                          -- earliest not_found observation
  last_seen_at     TEXT NOT NULL,                          -- latest not_found observation
  run_count        INTEGER NOT NULL CHECK (run_count >= 1),
  source_llm_count INTEGER NOT NULL CHECK (source_llm_count >= 1),
  last_checked_at  TEXT,                                   -- last recheck
  registered_at    TEXT,                                   -- first_release_at if known, else detection time
  dismissed_at     TEXT,
  UNIQUE (ecosystem, normalized_name),
  CHECK ((status = 'registered') = (registered_at IS NOT NULL)),
  CHECK ((status = 'dismissed')  = (dismissed_at  IS NOT NULL))
);

CREATE TABLE watchlist_alerts (
  id            INTEGER PRIMARY KEY,
  watchlist_id  INTEGER NOT NULL UNIQUE REFERENCES watchlist(id) ON DELETE CASCADE,
  verdict_id    INTEGER NOT NULL REFERENCES verdicts(id),   -- the Model B verdict produced at detection
  created_at    TEXT NOT NULL
);

-- 6. Indexes (§8.1 step 6)
CREATE INDEX ix_samples_lookup ON dataset_samples (snapshot_id, role, split, label);
CREATE INDEX ix_samples_group  ON dataset_samples (snapshot_id, role, ecosystem, group_key);
CREATE UNIQUE INDEX ux_model_one_active ON model_versions (model_type) WHERE is_active = 1;   -- AC-13.2
CREATE UNIQUE INDEX ux_fusion_one_active ON fusion_configs (is_active) WHERE is_active = 1;    -- AC-13.2
CREATE INDEX ix_pkgmaint_maintainer ON package_maintainers (maintainer_id);
CREATE INDEX ix_pkgdeps_dep ON package_dependencies (dependency_name);
CREATE INDEX ix_cache_expires ON registry_cache (expires_at);
CREATE INDEX ix_checks_created ON check_requests (created_at);
CREATE INDEX ix_checks_name    ON check_requests (ecosystem, normalized_name);
CREATE INDEX ix_checks_batch   ON check_requests (batch_id) WHERE batch_id IS NOT NULL;
CREATE INDEX ix_verdicts_tier  ON verdicts (tier, category);
CREATE INDEX ix_verdicts_model ON verdicts (model_version_id);
CREATE INDEX ix_verdicts_name  ON verdicts (ecosystem, normalized_name, created_at);
CREATE INDEX ix_feedback_verdict ON feedback (verdict_id);
CREATE INDEX ix_probe_runs_llm ON probe_runs (llm_source_id, ecosystem);
CREATE INDEX ix_obs_name ON probe_observations (ecosystem, normalized_name, resolution_at_probe);
CREATE INDEX ix_watchlist_status ON watchlist (status);
