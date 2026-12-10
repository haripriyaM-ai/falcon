# BACKEND_SCHEMA — Falcon

> **Read first:** `PRD.md` (IDs), `TRD.md` (behaviour). Flows that read/write these tables: `APP_FLOW.md`. Build order: `IMPLEMENTATION_PLAN.md`.
> **Status:** specification only. Example records in §11 are **illustrative, not results**; every number in them is a placeholder.
> **Authority:** this file wins on table and column names. If `TRD.md` disagrees on behaviour, `TRD.md` wins.
> **Engine:** SQLite ≥ 3.35 with the JSON functions available (A2). Access via SQLAlchemy 2.x; migrations are raw SQL (A29).

---

## 1. Conventions and overview

### 1.1 Storage conventions (A37)
| Topic | Rule |
|---|---|
| Connection pragmas | On every connection: `PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000;` |
| Self-check at startup | `SELECT json_valid('{}')` must return 1, otherwise raise `InternalError("SQLite JSON functions unavailable")`. |
| Timestamps | UTC text, exactly `YYYY-MM-DDTHH:MM:SSZ` (no fractions, no offsets). Lexicographic order = chronological order. |
| Booleans | `INTEGER` 0/1 with `CHECK`. |
| JSON | `TEXT` guarded by `CHECK (json_valid(col))`. Shapes are in §7. |
| Ecosystem | `TEXT CHECK (ecosystem IN ('pypi','npm'))` (adding an ecosystem = new migration, NFR-05). Exception: `check_requests.ecosystem` is free text (see §3.1). |
| Names | `normalized_name` / `packages.name` always hold the output of `normalize()` (TRD §6.1). Raw input is kept only in `check_requests.raw_identifier`. |
| Primary keys | `INTEGER PRIMARY KEY` (rowid alias) unless a natural composite key is stated. |
| Deletes | `ON DELETE CASCADE` only where the child is meaningless without the parent (stated per table). All other FKs restrict. No automatic purging in the MVP. |
| Privacy | Only identifiers, registry metadata, verdicts and user actions are stored. No file paths, source code, environment data or API keys (TRD §14). |

### 1.2 Table groups and ER overview
```
 §2 Registries of datasets, models, config        §4 Registry cache + package graph
   llm_sources ◄──────────────┐                     packages ◄── registry_cache
   dataset_snapshots ◄─ dataset_samples              ▲   ▲  ▲
   model_versions ◄── fusion_configs(derived_from)   │   │  └── package_dependencies
        ▲                                            │   └───── package_maintainers ──► maintainers
        │                                            │
 §3 Request log                                      │
   check_requests ◄─1:1─ verdicts ──(package_id)─────┘
                            ▲   ▲ (model_version_id, fusion_config_id → §2)
                            │   └────── feedback (N per verdict)
                            │
 §5 Monitoring               │
   probe_runs ──► llm_sources            watchlist ◄─1:1─ watchlist_alerts ──► verdicts
   probe_runs ◄─ probe_observations      (watchlist rows are created from probe_observations)
 
 System: schema_version
```

### 1.3 Migration files (A29)
Applied in numeric order by the runner in `storage/db.py` (reads `schema_version`, applies the missing files, inserts one `schema_version` row per file).

| File | Content |
|---|---|
| `001_init.sql` | `schema_version`, then §2, §4, §3, §5 tables and indexes in the dependency order of §8 |
| `002_seed_defaults.sql` | Default `fusion_configs` row (§8.2) |
| `003_seed_llm_sources.sql` | Default `llm_sources` seeds (gemini, gemma) |
| `004_probe_runs_model_id_used.sql` | Add `model_id_used` column to `probe_runs` (P5-fix) |
| `005_probe_runs_max_tokens.sql` | Add `max_tokens` column to `probe_runs` |

Never edit an applied migration; add `006_*.sql`.

---

## 2. Datasets, models and configuration (FR-13, NFR-07)

### 2.1 `llm_sources`
LLMs used for probing (TRD §10) and as `source_llm_id` in samples. No credentials are stored (keys come from `FALCON_LLM_<SOURCE>_API_KEY`).

```sql
CREATE TABLE llm_sources (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,                       -- short handle used in CLI: --source <name>
  kind        TEXT NOT NULL CHECK (kind IN ('commercial','open_source')),
  provider    TEXT,
  model_id    TEXT NOT NULL,                              -- identifier sent to the endpoint
  base_url    TEXT,                                       -- OpenAI-compatible endpoint; NULL for ReplayClient sources
  created_at  TEXT NOT NULL
);
```

### 2.2 `dataset_snapshots`
One immutable row per `falcon data build` run. Built in memory first, then inserted together with its samples in one transaction (so `row_count` and `sha256` are known at insert time).

```sql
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
```

### 2.3 `dataset_samples`
One row per (snapshot, role, ecosystem, name). Implements TRD §12.2 and AC-13.1.

```sql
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
CREATE INDEX ix_samples_lookup ON dataset_samples (snapshot_id, role, split, label);
CREATE INDEX ix_samples_group  ON dataset_samples (snapshot_id, role, ecosystem, group_key);
```

Semantics (A34, A35):
- `role='A'` rows train/validate/test Model A. `label=1` = hallucinated-name positive (not found at extraction **and** at freeze, A31); `label=0` = real name (N1–N4).
- `split='stress'` holds N4 (recently published legitimate packages). Stress rows are **never** used for training, selection or calibration; they feed the false-positive measurement (TRD §13) and the Model B anomaly-rate comparison.
- `role='B_REF'` rows are the Model B reference sample (`train` = fits Isolation Forest and the reference CDF; `test` = held-out established sample for the anomaly-rate comparison). Default sizes: 20 000 `train` (A10) and 5 000 `test` per ecosystem, configurable.
- `role='B_EVAL'` rows are OSV malicious-package cases whose metadata could be fetched (A23). Watchlist-registered names are **not** labelled samples; they are reported as unlabelled case studies from `watchlist`/`watchlist_alerts`.
- The positive source `external_spracklen` is only ever present if the request-only list was legitimately obtained (A21); `external_depscope` only after A32 is resolved.

Leakage rule (AC-13.1) is enforced by the unique key plus the query in §9.3 (no `(ecosystem, group_key)` may span two of `train/val/test`).

### 2.4 `model_versions`
Model registry. Artifacts live on disk (`models/{a,b}/<version>/`, TRD §7.6, §8.4); this table is the authority on which one is active.

```sql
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
CREATE UNIQUE INDEX ux_model_one_active ON model_versions (model_type) WHERE is_active = 1;   -- AC-13.2
```
Activation (`falcon models activate`, A44) runs in one transaction: set the current active row of that type to `is_active=0`, then set the new row to `1` with `activated_at`. Loader checks (AC-05.2): `artifact_sha256`, `feature_spec_sha256`, requested ecosystem ∈ `ecosystems_json`.

### 2.5 `fusion_configs`
Versioned thresholds (TRD §9). Every verdict references the row used.

```sql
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
CREATE UNIQUE INDEX ux_fusion_one_active ON fusion_configs (is_active) WHERE is_active = 1;    -- AC-13.2
```
Rows are never updated except `is_active`; a threshold change is a new row (NFR-07).

---

## 3. Request log (FR-09, AC-09.1, AC-07.3)

### 3.1 `check_requests`
One row per pipeline run (`run_check`), including invalid and failed ones (TRD §6.5). Monitoring registry lookups are **not** pipeline runs and do not write here (TRD §10).

```sql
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
CREATE INDEX ix_checks_created ON check_requests (created_at);
CREATE INDEX ix_checks_name    ON check_requests (ecosystem, normalized_name);
CREATE INDEX ix_checks_batch   ON check_requests (batch_id) WHERE batch_id IS NOT NULL;
```
`status`: `ok` = verdict produced; `invalid` = validation failed before any network call (AC-03.3); `error` = model missing or internal failure after validation. `error_code` values map 1:1 to API error codes (TRD §5.1).

### 3.2 `verdicts`
Exactly one per `ok` request. Holds the evidence JSON, model and fusion references (AC-07.3). The `CHECK`s mirror the fusion table so a wrong combination cannot be stored (AC-07.1, AC-07.2).

```sql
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
CREATE INDEX ix_verdicts_tier  ON verdicts (tier, category);
CREATE INDEX ix_verdicts_model ON verdicts (model_version_id);
CREATE INDEX ix_verdicts_name  ON verdicts (ecosystem, normalized_name, created_at);
```
Application-level invariants not expressible in DDL (tested in IMPLEMENTATION_PLAN P3/P4):
- `resolution='not_found'` ⇒ `model_version_id` references a `model_type='A'` row; `resolution='resolves'` ⇒ a `model_type='B'` row (TRD §1 invariant 1).
- `missing_fraction` is set only when Model B ran.
- `package_id` is set only when `resolution='resolves'`.
- `features_json` stores the feature vector the model saw (error analysis, FR-09); may be NULL for `unavailable`.

### 3.3 `feedback`
Append-only (A41). Several rows per verdict are allowed (e.g. `overridden`, later `false_positive`).

```sql
CREATE TABLE feedback (
  id          INTEGER PRIMARY KEY,
  verdict_id  INTEGER NOT NULL REFERENCES verdicts(id) ON DELETE CASCADE,
  action      TEXT NOT NULL CHECK (action IN ('installed','cancelled','overridden','false_positive','confirmed_risk')),
  note        TEXT CHECK (note IS NULL OR length(note) <= 1000),
  source      TEXT NOT NULL CHECK (source IN ('cli','api','ide')),
  created_at  TEXT NOT NULL
);
CREATE INDEX ix_feedback_verdict ON feedback (verdict_id);
```

---

## 4. Registry cache and package graph (FR-04, FR-06, NFR-04)

### 4.1 `packages`
Normalised registry metadata of every package that has `resolved` at least once (also the Model B reference sample and the graph nodes). Re-fetch overwrites the row.

```sql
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
```
All metadata columns are nullable: missing data is stored as NULL and reported, never defaulted (NFR-08).

### 4.2 `maintainers`, `package_maintainers`
```sql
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
CREATE INDEX ix_pkgmaint_maintainer ON package_maintainers (maintainer_id);
```
PyPI maintainer strings come from `info.maintainer`/`info.author` and are a weak signal (TRD §6.2, §8.5). A package with no maintainer data has no rows here (distinct from "maintainer with zero other packages").

### 4.3 `package_dependencies`
```sql
CREATE TABLE package_dependencies (
  package_id      INTEGER NOT NULL REFERENCES packages(id) ON DELETE CASCADE,
  dependency_name TEXT NOT NULL,                           -- normalized; not an FK (dependency may never have been fetched)
  PRIMARY KEY (package_id, dependency_name)
);
CREATE INDEX ix_pkgdeps_dep ON package_dependencies (dependency_name);
```
On re-fetch, `package_maintainers` and `package_dependencies` for that package are deleted and re-inserted in the same transaction as the `packages` upsert.

### 4.4 `registry_cache`
Implements A5 and AC-04.2/04.3. `unavailable` cannot be stored (CHECK).

```sql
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
CREATE INDEX ix_cache_expires ON registry_cache (expires_at);
```
Cache hit = row exists and `expires_at > now`. The metadata of a cached `resolves` is rebuilt from `packages` (no duplicate JSON blob). `--no-cache` skips the read but still upserts.

---

## 5. Monitoring (FR-11, TRD §10)

### 5.1 `probe_runs`
One run = one LLM source × one ecosystem prompt file (A38).

```sql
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
  model_id_used      TEXT,                                                   -- model_id active during run (004 migration)
  max_tokens         INTEGER CHECK (max_tokens IS NULL OR max_tokens > 0),   -- optional completion token cap (005 migration)
  CHECK (prompts_succeeded <= prompts_attempted),
  CHECK (status = 'running' OR finished_at IS NOT NULL)
);
CREATE INDEX ix_probe_runs_llm ON probe_runs (llm_source_id, ecosystem);
```
`completed` = all prompts succeeded; `partial` = some failed; `failed` = none succeeded or aborted. `model_id_used` records the model identifier actually sent to the endpoint during the run, ensuring historical run provenance is preserved across source reconfigurations.

### 5.2 `probe_observations`
One row per distinct normalised identifier per response (TRD §10 extraction). The response text is **not** stored (A38); only its hash.

```sql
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
CREATE INDEX ix_obs_name ON probe_observations (ecosystem, normalized_name, resolution_at_probe);
```

### 5.3 `watchlist`
Recurring non-resolving names (A13). Created when a name is `not_found` in ≥ K distinct runs (promotion query §9.1).

```sql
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
CREATE INDEX ix_watchlist_status ON watchlist (status);
```
State machine and transitions: `APP_FLOW.md` F8. `registered` and `dismissed` are terminal in the MVP.

### 5.4 `watchlist_alerts`
At most one alert per watchlist row (AC-11.2 idempotency).

```sql
CREATE TABLE watchlist_alerts (
  id            INTEGER PRIMARY KEY,
  watchlist_id  INTEGER NOT NULL UNIQUE REFERENCES watchlist(id) ON DELETE CASCADE,
  verdict_id    INTEGER NOT NULL REFERENCES verdicts(id),   -- the Model B verdict produced at detection
  created_at    TEXT NOT NULL
);
```

---

## 6. Catalogues (shared by TRD, APP_FLOW, code)

### 6.1 Tiers and categories (TRD §9; fixed pairing enforced by `verdicts` CHECK)
| Category | Tier | Resolution | Fusion row |
|---|---|---|---|
| `INSUFFICIENT_EVIDENCE` | REVIEW | `unavailable`, or `resolves` with `missing_fraction > max_missing_fraction` | 1, 2 |
| `LIKELY_HALLUCINATED` | HIGH | `not_found` | 3 |
| `POSSIBLY_HALLUCINATED` | REVIEW | `not_found` | 4 |
| `NOT_FOUND_LOW_SIGNAL` | LOW | `not_found` | 5 |
| `ANOMALOUS_RESOLVING_PACKAGE` | HIGH | `resolves` | 6 |
| `SUSPICIOUS_RESOLVING_PACKAGE` | REVIEW | `resolves` | 7 |
| `NO_ANOMALY_SIGNALS` | LOW | `resolves` | 8 |

### 6.2 Evidence codes (A36)
Stored inside `verdicts.evidence_json` and returned by the API. Order inside the array: registry items → `NORMALIZED_CHANGED` → model score → model features (descending strength) → watchlist items.

| Code | Emitted when | `value` | `weight` |
|---|---|---|---|
| `REGISTRY_NOT_FOUND` | resolution `not_found` | `null` | `null` |
| `REGISTRY_RESOLVES` | resolution `resolves` | `null` | `null` |
| `REGISTRY_UNAVAILABLE` | resolution `unavailable` | error text (string) | `null` |
| `NORMALIZED_CHANGED` | `normalized != raw.strip()` | `{"raw": str, "normalized": str}` | `null` |
| `A_SCORE` | Model A ran | float score | `null` |
| `A_FEAT_<NAME>` | top-3 features by \|z\| (TRD §7.4); `<NAME>` ∈ `LENGTH, TOKEN_COUNT, HYPHEN_COUNT, UNDERSCORE_COUNT, DIGIT_COUNT, SCOPE_PRESENT, ENTROPY, VOWEL_RATIO, TOKEN_FREQ_MEAN, TOKEN_FREQ_MIN, TOKEN_FREQ_MAX, UNSEEN_TOKEN_FRACTION` | signed z-score vs real-name training distribution (+ = above mean) | `null` |
| `B_SCORE` | Model B ran | float percentile | `null` |
| `B_FEAT_YOUNG_PACKAGE` | `age_days` tail rule fires (APP_FLOW F4) | reference percentile (float) | `null` |
| `B_FEAT_LOW_ADOPTION` | `downloads_last_month` | percentile | `null` |
| `B_FEAT_FEW_RELEASES` | `release_count` or `single_recent_release` | percentile | `null` |
| `B_FEAT_MAINTAINER_NO_HISTORY` | `maintainer_other_package_count` / `maintainer_other_median_age_days` | percentile | `null` |
| `B_FEAT_SIMILAR_TO_POPULAR` | `max_name_similarity_to_popular` | `{"name": str, "similarity": float}` | `null` |
| `B_FEAT_NO_REPO_LINK` | `has_repo_url = 0` | percentile | `null` |
| `B_FEAT_MISSING_METADATA` | Model B `missing_fraction > 0` | `{"missing_fraction": float, "fields": [str]}` | `null` |
| `B_NO_DISTINGUISHING_SIGNALS` | Model B ran and no `B_FEAT_*` (other than missing-metadata) fired | `null` | `null` |
| `WATCHLISTED_NAME` | watchlist row with status `watching` or `registered` exists | `{"run_count": int, "source_llm_count": int}` | `null` |
| `WATCHLIST_NAME_REGISTERED` | watchlist status `registered` | `{"registered_at": str}` | `null` |

CLI-only notices (never stored in `evidence_json`): `SKIPPED_UNSUPPORTED_SPEC`, `PASSTHROUGH_NO_CANDIDATES` (APP_FLOW F1).

### 6.3 Error codes (A36)
`INVALID_IDENTIFIER`, `UNSUPPORTED_ECOSYSTEM`, `INVALID_REQUEST` (schema violation, including batch > 50; HTTP 422), `NOT_FOUND` (unknown `verdict_id` on `GET /v1/verdicts/{id}` or `POST /v1/feedback`; HTTP 404), `MODEL_NOT_AVAILABLE` (503), `INTERNAL_ERROR` (500). Only the codes in `check_requests.error_code` (§3.1) are persisted; `INVALID_REQUEST` and `NOT_FOUND` are not pipeline outcomes and are not logged to `check_requests`.

---

## 7. JSON shapes

### 7.1 `verdicts.evidence_json`
```json
[ {"code": "REGISTRY_NOT_FOUND", "message": "No package named 'fast-date-utils' on PyPI.", "value": null, "weight": null} ]
```
Array of `EvidenceItem` (TRD §4): `code` (§6.2), `message` (string, human readable), `value`, `weight`. Never empty for an `ok` verdict (AC-05.1, AC-06.1).

### 7.2 `model_versions.metrics_json`
```json
{
  "seed": 42,
  "selected_variant": "A1",
  "selection_metric": "val_pr_auc",
  "validation": {"pr_auc": null, "roc_auc": null, "brier": null, "ece": null},
  "test": null,
  "calibration": {"method": "isotonic|sigmoid", "n_val_positives": null},
  "training": {"n_train": null, "n_val": null, "n_test": null}
}
```
Values are filled by `falcon train`; `test` stays `null` until `falcon eval` evaluates the selected model once (TRD §7.3). The same content is written to `metrics.json` and must be byte-identical for repeated runs with the same seed and snapshot (AC-05.3).

### 7.3 `dataset_snapshots.config_json`
```json
{
  "split": {"train": 0.70, "val": 0.15, "test": 0.15, "stratify_by": ["label", "ecosystem"]},
  "min_stratum_size": 20,
  "double_check": {"performed_at": "<timestamp>", "dropped_registered": 0},
  "b_reference": {"train_per_ecosystem": 20000, "test_per_ecosystem": 5000},
  "sources": ["probe", "n1_llm_resolving", "n2_popular", "n3_random", "n4_recent"],
  "source_urls_verified_on": "<date>"
}
```

### 7.4 Canonical CSV for `sha256`
Columns in this order: `role,ecosystem,normalized_name,label,source_kind,source_llm,split`; rows sorted by `(role, ecosystem, normalized_name)`; UTF-8, `\n` line ends, no BOM, header included. `source_llm` = `llm_sources.name` or empty.

### 7.5 `verdicts.features_json`
```json
{"model": "A", "features": {"length": 15, "token_count": 3, "token_freq_mean": -7.1, "...": 0}}
```
`model` ∈ {`"A"`, `"B"`}. For Model B, keys are the `feature_spec` features after risk transforms; missing values are `null`.

---

## 8. DDL order and seeds

### 8.1 `001_init.sql` creation order (FK dependencies)
1. `schema_version`
2. `llm_sources`, `dataset_snapshots`, `dataset_samples`, `model_versions`, `fusion_configs` (§2)
3. `packages`, `maintainers`, `package_maintainers`, `package_dependencies`, `registry_cache` (§4)
4. `check_requests`, `verdicts`, `feedback` (§3)
5. `probe_runs`, `probe_observations`, `watchlist`, `watchlist_alerts` (§5)
6. all `CREATE INDEX` statements of the sections above.

```sql
CREATE TABLE schema_version (
  version    INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  applied_at TEXT NOT NULL
);
```

### 8.2 `002_seed_defaults.sql`
```sql
INSERT INTO fusion_configs
  (id, version, a_review, a_high, b_review, b_high, max_missing_fraction, origin, notes, is_active, created_at)
VALUES
  (1, 1, 0.5, 0.8, 0.95, 0.99, 0.5, 'default',
   'A14 placeholder thresholds; not calibrated', 1, strftime('%Y-%m-%dT%H:%M:%SZ','now'));
```
There is no seeded `model_versions` row. If no active Model A/B exists, the pipeline raises `ModelNotAvailable` for the branch that needs it (TRD §6.5 step 4); it never invents a score.

---

## 9. Query patterns used by the flows

### 9.1 Watchlist promotion (APP_FLOW F8 step 8)
```sql
SELECT o.ecosystem, o.normalized_name,
       COUNT(DISTINCT o.probe_run_id)    AS run_count,
       COUNT(DISTINCT r.llm_source_id)   AS source_llm_count,
       MIN(o.observed_at)                AS first_seen_at,
       MAX(o.observed_at)                AS last_seen_at
FROM probe_observations o
JOIN probe_runs r ON r.id = o.probe_run_id
WHERE o.resolution_at_probe = 'not_found'
GROUP BY o.ecosystem, o.normalized_name
HAVING COUNT(DISTINCT o.probe_run_id) >= :k;
```
Promote only if the name's **latest** observation (any resolution) is `not_found` and no `watchlist` row exists with status `dismissed`/`registered`. Existing `watching` rows are updated (`run_count`, `source_llm_count`, `last_seen_at`).

### 9.2 Recheck candidates (APP_FLOW F8 recheck; A42)
```sql
SELECT w.*
FROM watchlist w
LEFT JOIN watchlist_alerts a ON a.watchlist_id = w.id
WHERE w.status = 'watching'
   OR (w.status = 'registered' AND a.id IS NULL);   -- crash/Model-B-missing recovery
```

### 9.3 Leakage check (AC-13.1)
```sql
SELECT ecosystem, group_key, COUNT(DISTINCT split) AS n_splits
FROM dataset_samples
WHERE snapshot_id = :snap AND role = 'A' AND split IN ('train','val','test')
GROUP BY ecosystem, group_key
HAVING COUNT(DISTINCT split) > 1;      -- must return zero rows
```

### 9.4 Active artefacts
```sql
SELECT id FROM model_versions   WHERE model_type = :t AND is_active = 1;
SELECT id FROM fusion_configs   WHERE is_active = 1;
```

### 9.5 Watchlist lookup in the pipeline (TRD §6.5 step 3)
```sql
SELECT id, status, run_count, source_llm_count, registered_at
FROM watchlist
WHERE ecosystem = :e AND normalized_name = :n AND status IN ('watching','registered');
```

### 9.6 Maintainer history for Model B features
```sql
SELECT p2.id, p2.first_release_at
FROM package_maintainers pm
JOIN package_maintainers pm2 ON pm2.maintainer_id = pm.maintainer_id AND pm2.package_id <> pm.package_id
JOIN packages p2 ON p2.id = pm2.package_id
WHERE pm.package_id = :pid;
```
`maintainer_other_package_count` = number of distinct rows; `maintainer_other_median_age_days` = median age computed in Python (NULL when no rows).

### 9.7 Cache read
```sql
SELECT resolution, package_id, http_status, fetched_at
FROM registry_cache
WHERE ecosystem = :e AND normalized_name = :n AND expires_at > :now;
```

---

## 10. Flow-to-table matrix (schema supports every flow)

| Flow (APP_FLOW) | Reads | Writes |
|---|---|---|
| F1 CLI install | `fusion_configs`, `model_versions`, `registry_cache`, `packages`, `watchlist` | `check_requests`, `verdicts`, `feedback`, cache/package tables |
| F2 check pipeline / API | same as F1 | `check_requests`, `verdicts`, `registry_cache`, `packages`, `maintainers`, `package_maintainers`, `package_dependencies` |
| F3 Model A | `model_versions` | (output persisted in `verdicts.features_json`, `evidence_json`) |
| F4 Model B | `packages`, `maintainers`, `package_maintainers`, `package_dependencies`, `model_versions` | (as F3) |
| F5 fusion | `fusion_configs` | `verdicts` |
| F6 alert + feedback | `verdicts` | `feedback` |
| F7 VS Code | API only (F2) | `check_requests` (source `ide`), `verdicts` |
| F8 monitoring | `llm_sources`, `probe_*`, `watchlist`, `registry_cache` | `probe_runs`, `probe_observations`, `watchlist`, `watchlist_alerts`, `check_requests`/`verdicts` (recheck only), cache/package tables |
| F9 research pipeline | `probe_observations`, `packages`, `llm_sources` | `dataset_snapshots`, `dataset_samples`, `packages` (+graph tables), `model_versions`, `fusion_configs` |

---

## 11. Example records (illustrative; placeholders, not results)

**`llm_sources`**
| id | name | kind | provider | model_id | base_url |
|---|---|---|---|---|---|
| 1 | `local-open-1` | `open_source` | `local` | `<model-id>` | `http://127.0.0.1:11434/v1` |
| 2 | `hosted-comm-1` | `commercial` | `<provider>` | `<model-id>` | `https://<host>/v1` |

**`fusion_configs`** (seeded)
| id | version | a_review | a_high | b_review | b_high | max_missing_fraction | origin | is_active |
|---|---|---|---|---|---|---|---|---|
| 1 | 1 | 0.5 | 0.8 | 0.95 | 0.99 | 0.5 | `default` | 1 |

**`model_versions`** (after training; hashes abbreviated)
| id | model_type | version | variant | ecosystems_json | dataset_snapshot_id | artifact_sha256 | seed | is_active |
|---|---|---|---|---|---|---|---|---|
| 3 | `A` | `2026-11-03-001` | `A1` | `["pypi","npm"]` | 1 | `9f2c…` (64 hex) | 42 | 1 |
| 4 | `B` | `2026-11-05-001` | `iforest` | `["pypi","npm"]` | 1 | `41ab…` (64 hex) | 42 | 1 |

`metrics_json` for id 3: `{"seed":42,"selected_variant":"A1","selection_metric":"val_pr_auc","validation":{"pr_auc":null,…},"test":null,…}` (filled by `falcon train a`).

**`dataset_samples`**
| snapshot_id | role | ecosystem | normalized_name | group_key | label | source_kind | source_llm_id | split |
|---|---|---|---|---|---|---|---|---|
| 1 | A | pypi | `fast-date-utils` | `fastdateutils` | 1 | `probe` | 1 | train |
| 1 | A | pypi | `example-pkg` | `examplepkg` | 0 | `n3_random` | NULL | val |
| 1 | A | npm | `example-new-lib` | `examplenewlib` | 0 | `n4_recent` | NULL | stress |
| 1 | B_REF | npm | `example-established` | `exampleestablished` | 0 | `b_reference` | NULL | train |

**`check_requests` → `verdicts`: hallucinated name, HIGH** (matches the TRD §5.1 example)
| table | row |
|---|---|
| `check_requests` | id 19 · source `cli` · raw `Fast_Date.Utils` · ecosystem `pypi` · normalized `fast-date-utils` · status `ok` · latency_ms 412 · from_cache 0 |
| `verdicts` | id 17 · check_request_id 19 · resolution `not_found` · tier `HIGH` · category `LIKELY_HALLUCINATED` · score 0.91 *(illustrative)* · model_version_id 3 · fusion_config_id 1 · package_id NULL · watchlisted 0 · evidence_json = TRD §5.1 array |

**Resolving package, LOW** — `verdicts`: resolution `resolves`, tier `LOW`, category `NO_ANOMALY_SIGNALS`, score 0.42 *(illustrative)*, missing_fraction 0.07, model_version_id 4, package_id 8, evidence `[REGISTRY_RESOLVES, B_SCORE, B_NO_DISTINGUISHING_SIGNALS]`.

**Registry outage** — `verdicts`: resolution `unavailable`, tier `REVIEW`, category `INSUFFICIENT_EVIDENCE`, score NULL, model_version_id NULL, evidence `[{"code":"REGISTRY_UNAVAILABLE","message":"PyPI did not respond within 3 s after 2 retries.","value":"timeout"}]`. No `registry_cache` row.

**Invalid input** — `check_requests`: raw `http://example.invalid/x` · ecosystem `pypi` · normalized NULL · status `invalid` · error_code `INVALID_IDENTIFIER`. No `verdicts` row, no HTTP request made.

**`feedback`** — verdict_id 17 · action `cancelled` · source `cli`.

**Monitoring chain**
| table | row |
|---|---|
| `probe_runs` | id 5 · llm_source_id 1 · ecosystem `pypi` · prompts_file `data/prompts/prompts_pypi.jsonl` · temperature 0.7 · status `completed` |
| `probe_observations` | run 5 · prompt_id `py-0042` · raw `fast_date_utils` · normalized `fast-date-utils` · resolution_at_probe `not_found` |
| `watchlist` | id 2 · pypi · `fast-date-utils` · status `watching` · run_count 2 · source_llm_count 1 |
| *after recheck sees it registered* | status `registered` · registered_at `<first_release_at>` · `watchlist_alerts` (watchlist_id 2, verdict_id = Model B verdict) |
