# Proposed System and Implementation (`Falcon`)

## 1. System Overview and Implementation Status

Falcon verifies dependency names pre-install across PyPI and npm by pairing live registry lookup with strictly name-only hallucination classification (Model A) and risk fusion. Runtime state is stored in SQLite (`var/falcon.db`), configured via [`src/falcon/config.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/config.py) and orchestrated by `run_check` in [`src/falcon/pipeline.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/pipeline.py).

- **Implemented and evaluated:** Normalization/validation, PyPI/npm adapters, TTL caching, probe monitor, A31 dataset builder/splitter, name-only Model A (`B0`, `B1`, `A0`, `A1`, `A2` pilot CV and calibrated artifact), `not_found` fusion/rendering, SQLite migrations, FastAPI server, and `falcon check` on nonexistent packages.
- **Implemented, not evaluated:** `ModelBService` ([`src/falcon/models/services.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/models/services.py)) and `run_check`'s `resolves` branch (raises `ModelNotAvailable`), `fuse()` resolving branches with seeded `A14` placeholder thresholds (`b_review=0.95`, `b_high=0.99`), `pip`/`npm` install wrappers, `data import`, and `monitor status` alert display (`0` watchlist items in pilot DB).
- **Specified, not built (`P7`–`P12`, deferred):** `falcon train a|b`, `falcon models list|activate`, `falcon eval --propose-thresholds`, `falcon monitor recheck`, `falcon bench`, Model A `A3` (`all-MiniLM-L6-v2`), Model B `LocalGraph`/`IsolationForest` (`P8`), leave-one-LLM-out evaluation (`A18`), and the VS Code extension (`P11`).

---

## 2. Core Components

### 2.1 Interception Layer (CLI & API)
- **What it does:** Exposes `falcon check`, `falcon serve`, and wrappers (`falcon pip install`, `falcon npm install|i|add`) that parse plain specifiers and `-r` files, invoke `run_check`, enforce tier policy (`HIGH` exits `20` unless `--force`; `REVIEW` prompts and blocks non-TTY unless `--yes`), and block installer invocation if any candidate is `not_found`. Also serves `/v1/health`, `/v1/check`, `/v1/batch-check`, `/v1/feedback`, `/v1/verdict/{id}`, and `/v1/watchlist`.
- **Main paths:** [`src/falcon/cli/main.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/cli/main.py), [`src/falcon/cli/install_wrapper.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/cli/install_wrapper.py), [`src/falcon/api/app.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/api/app.py).
- **Inputs / Outputs:** CLI args/JSON requests -> `Candidate` inputs -> exit codes (`0`, `10`, `20`, `21`, `2`, `30`) or JSON verdicts.
- **Design decision:** URL/VCS/editable specs and bare `npm install` pass through with a notice (`A27`); shell metacharacters are rejected, and internal errors fail safe as `REVIEW` (`A28`, `A12`).

### 2.2 Normalise and Validate
- **What it does:** Rejects empty, `>214`-char, whitespace, `://`, backslash, and control-character tokens. Validates PEP 508 and folds `[-_.]+` to `-` in lowercase for PyPI (PEP 503); enforces lowercase `@scope/name` rules for npm, emitting `NORMALIZED_CHANGED` if altered.
- **Main path:** [`src/falcon/normalize.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/normalize.py).
- **Inputs / Outputs:** `(raw, ecosystem)` -> `(normalized_name, list[EvidenceItem])` or raises `InvalidIdentifier` / `UnsupportedEcosystem`.
- **Design decision:** Runs before cache/HTTP calls so malformed strings never cause registry traffic (`TRD §6.1`, `AC-03.3`).

### 2.3 Registry Adapters (PyPI, npm)
- **What it does:** Queries PyPI JSON API and npm registry via `RegistryHttpClient` (allowlisted hosts `pypi.org`, `registry.npmjs.org`, `api.npmjs.org`; `<=5 req/s` token bucket; `3s` timeout; `2` retries; `20 MB` npm cap) and extracts metadata, maintainers, dependencies, and repository URL flags.
- **Main paths:** [`src/falcon/registry/pypi.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/registry/pypi.py), [`src/falcon/registry/npm.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/registry/npm.py), [`src/falcon/registry/http.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/registry/http.py).
- **Inputs / Outputs:** Normalized name -> `RegistryResult(resolution ∈ {resolves, not_found, unavailable}, metadata, checked_at, from_cache)`.
- **Design decision:** Encodes scoped slashes as `%2F`, converts HTTP/parse errors to `UNAVAILABLE` (`A5`), and leaves `dependents_count = None` (`A30`).

### 2.4 Caching Layer
- **What it does:** Adds SQLite TTL caching (`resolves`: 24 h; `not_found`: 1 h) and `bypass_cache` support, reconstructing `PackageMetadata`, maintainers, and dependencies on cache hit.
- **Main path:** [`src/falcon/registry/cache.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/registry/cache.py).
- **Inputs / Outputs:** `(normalized, bypass_cache)` -> `RegistryResult` (`from_cache=True` on hit).
- **Design decision:** `unavailable` results are never cached (`A5`, `AC-04.3`); `bypass_cache=True` enables `--no-cache` and A31 freeze checks.

### 2.5 Probe Monitor
- **What it does:** Queries configured `llm_sources` over JSONL coding prompts (`prompts_<eco>.jsonl`) via `OpenAICompatibleClient` (keys in `FALCON_LLM_<SOURCE>_API_KEY`), extracts identifiers, verifies registry existence into `probe_observations`, and promotes repeated `not_found` names (`>= K=2` runs) to `watchlist`.
- **Main paths:** [`src/falcon/monitor/probe.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/monitor/probe.py), [`src/falcon/monitor/llm_clients.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/monitor/llm_clients.py), [`src/falcon/monitor/extract.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/monitor/extract.py), [`src/falcon/monitor/watchlist.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/monitor/watchlist.py).
- **Inputs / Outputs:** Source name, prompts file, sampling options (`temperature`, `max_tokens`, `limit`, `delay`, `repeat`) -> `ProbeRunSummary` and DB rows.
- **Design decision:** One OpenAI-compatible interface covers cloud and local Ollama endpoints (`A25`) without a daemon (`A26`), while `K=2` suppresses single-run noise (`A13`).

### 2.6 Dataset Builder and Splitter
- **What it does:** Aggregates `not_found` positives, `N1` resolving LLM outputs (`source_llm_id` retained), `N2` popular, `N3` random, `N4` recent packages, and optional local external lists (`data import`, `A21`). Re-verifies positives live (`bypass_cache=True`, `A31`), skips `B_REF` when `include_b_ref=False`, enforces `min_stratum_size` (`StratumTooSmallError`), and persists canonical CSV SHA-256 snapshots.
- **Main paths:** [`src/falcon/data/build.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/data/build.py), [`src/falcon/data/sources.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/data/sources.py), [`src/falcon/data/splits.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/data/splits.py), [`src/falcon/data/external_import.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/data/external_import.py).
- **Inputs / Outputs:** DB observations, registry feeds, `seed`, `min_stratum_size` -> `DatasetBuildSummary` in `dataset_snapshots` and `dataset_samples`.
- **Design decision:** `compute_group_key` strips `-`, `_`, `.` (`A8`) so spelling variants never cross splits (`check_db_split_leakage`); `N4` is isolated to `stress`, and freeze-time registered names are dropped (`A31`).

### 2.7 Model A (*Implemented and Evaluated*)
- **What it does:** Extracts 14 name-only features (length, token/separator/digit counts, scope, entropy, vowel ratio, train-only `nearest_n2_edit_dist`, train-only token log-frequencies, unseen-token fraction). Compares baselines `B0`/`B1` against `A0` (14 features + LR), `A1` (`A0` + char `2–5`-gram TF-IDF + LR), and `A2` (`A0` + `TruncatedSVD(32)` + `HistGradientBoostingClassifier`). Selects by validation PR-AUC (`A6`), applies Platt `sigmoid` calibration for `<1000` val positives (`A15`), and loads SHA-256-verified bundles via `LoadedModelA`.
- **Main paths:** [`src/falcon/models/features_a.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/models/features_a.py), [`src/falcon/models/experiment_a.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/models/experiment_a.py), [`src/falcon/models/services.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/models/services.py).
- **Inputs / Outputs:** `Candidate` -> `ModelOutput(score ∈ [0, 1], model_version_id, evidence=[A_SCORE + 3 A_FEAT_* items])`.
- **Design decision:** Zero registry metadata and train-only `FeatureSpecA` fitting prevent leakage (`A7`); scores measure lexical resemblance to hallucinations, not maliciousness.

### 2.8 Model B (*Interface Implemented, Not Evaluated; Training Specified, Not Built*)
- **What it does:** `run_check` routes `Resolution.RESOLVES` names to `load_active_model_b` (`ModelBService.score(Candidate, PackageMetadata)`). Without a registered Model B version, `load_active_model_b` fails closed with `ModelNotAvailable` (CLI exits `30`).
- **Main path:** [`src/falcon/models/services.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/models/services.py) (`TRD §8` specifies `A9` `IsolationForest`, `A10`, `A11`, `A23`).
- **Inputs / Outputs:** `(Candidate, PackageMetadata)` -> `ModelOutput` or `ModelNotAvailable`.
- **Design decision:** Separates resolving-package atypicality from Model A while `P8` remains deferred.

### 2.9 Risk Fusion Engine
- **What it does:** Pure function `fuse()` applies an 8-rule table over `(resolution, a, b, cfg, watch)`: `UNAVAILABLE -> REVIEW / INSUFFICIENT_EVIDENCE`; `RESOLVES` with `missing_fraction > max_missing_fraction -> REVIEW`, else compares `b.score` against `b_high`/`b_review`; `NOT_FOUND` compares `a.score` against `a_high`/`a_review`.
- **Main path:** [`src/falcon/fusion.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/fusion.py).
- **Inputs / Outputs:** `(Resolution, ModelOutput | None, ModelOutput | None, FusionConfig, WatchInfo | None)` -> `Verdict`.
- **Design decision:** Externalizes thresholds in `fusion_configs`; seeded placeholders (`002_seed_defaults.sql`: `0.5 / 0.8 / 0.95 / 0.99`, `max_missing_fraction=0.5`, `A14`) are **implemented, not evaluated** operationally.

### 2.10 Verdict and Explanation Templates
- **What it does:** `fuse()` generates deterministic category explanations and ordered evidence (`registry` -> `NORMALIZED_CHANGED` -> `A_SCORE` + top-3 `z`-scores -> `watchlist`). `render.py` emits ANSI/plain text (`✖ HIGH`, `▲ REVIEW`, `✔ LOW`, max 5 lines) or JSON.
- **Main paths:** [`src/falcon/fusion.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/fusion.py), [`src/falcon/cli/render.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/cli/render.py).
- **Inputs / Outputs:** `(Verdict, Candidate, verbose, color)` -> terminal text or JSON.
- **Design decision:** Model-agnostic `z`-scores explain lexical feature deviations against real training names (`A19`).

### 2.11 Storage (SQLite Tables & Migrations)
- **What it does:** Runs SQLite in WAL mode with foreign keys (`A2`), applies ordered SQL migrations (`001_init.sql`–`005_probe_runs_max_tokens.sql`, `A29`), and returns frozen dataclasses (`models.py`) via `repositories.py` and `queries.py`.
- **Main paths:** [`src/falcon/storage/db.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/storage/db.py), [`src/falcon/storage/repositories.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/storage/repositories.py), [`src/falcon/storage/migrations/001_init.sql`](file:///c:/Users/admin/Desktop/falcon/src/falcon/storage/migrations/001_init.sql).
- **Tables:** `schema_version`, `llm_sources`, `dataset_snapshots`, `dataset_samples`, `model_versions`, `fusion_configs`, `packages`, `maintainers`, `package_maintainers`, `package_dependencies`, `registry_cache`, `check_requests`, `verdicts`, `feedback`, `probe_runs`, `probe_observations`, `watchlist`, `watchlist_alerts`.
- **Design decision:** Raw SQL migration files replace Alembic for lightweight provenance (`A29`).

---

## 3. Existing CLI Commands (`src/falcon/cli/main.py`)

| Command | Key Options / Args | Purpose |
| :--- | :--- | :--- |
| `falcon check` | `identifier`, `-e pypi\|npm`, `--no-cache`, `--json`, `-v`, `--db` | Verify single package |
| `falcon serve` | `--host`, `--port` (`127.0.0.1:8765`) | Start FastAPI server |
| `falcon pip install` | `<pip args>`, `--force`, `-y/--yes`, `--no-cache`, `--json`, `--db` | Verify pip installs |
| `falcon npm install` (`i`, `add`) | `<npm args>`, `--force`, `-y/--yes`, `--no-cache`, `--json`, `--db` | Verify npm installs |
| `falcon monitor run` | `--source`, `--ecosystem`, `--prompts`, `--limit`, `--delay`, `--temperature`, `--max-tokens`, `--model-id`, `--repeat`, `--timeout`, `--max-retries`, `--no-cache`, `--db` | Run LLM probe sweep |
| `falcon monitor status` | `--dismiss ID`, `--json`, `--db` | Inspect sources, runs & alerts |
| `falcon monitor add-source` | `--name`, `--kind`, `--model-id`, `--base-url`, `--provider` | Add `llm_sources` row |
| `falcon monitor update-source` | `--name`, `--kind`, `--model-id`, `--base-url`, `--provider` | Edit `llm_sources` row |
| `falcon data import` | `--source`, `--file`, `--kind`, `-e pypi\|npm`, `--json`, `--db` | Stage external positives |
| `falcon data build` | `--name`, `--seed`, `--min-stratum-size`, `--n2-limit`, `--n3-limit`, `--n4-limit`, `--include-b-ref/--no-b-ref`, `--sources-config`, `--json`, `--db` | Build A31 dataset snapshot |
| `falcon data stats` | `--snapshot`, `--json`, `--db` | Print snapshot stats |

---

## 4. Questions for the Author

1. **`TRD §7.2` vs. R2 code:** `TRD §7.2` specifies char `2–4`-gram TF-IDF (`A1`) and omits SVD on `A2`, whereas [`src/falcon/models/experiment_a.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/models/experiment_a.py) implements char `2–5`-grams (`A1`) and `hand + TruncatedSVD(32)` (`A2`). Should the paper describe the implemented `2–5` + `TruncatedSVD(32)` setup?
2. **`fusion_configs` activation:** `var/falcon.db` has 1 `fusion_configs` row (default `A14` `0.5 / 0.8`), while `02_run_r2.py` recorded calibrated thresholds (`a_review=0.017594`, `a_high=0.018662`) in JSON. Should the paper explicitly note that operational threshold activation into `fusion_configs` remains deferred (`P9`)?
3. **Unused registry module:** [`src/falcon/registry/enrichment.py`](file:///c:/Users/admin/Desktop/falcon/src/falcon/registry/enrichment.py) is present under `src/falcon/registry/`; should it be referenced under deferred `P8` or omitted?
