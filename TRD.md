# TRD — Falcon

> **Read first:** `PRD.md` (requirements, IDs). This file defines *how*. Flows are in `APP_FLOW.md`, ordering in `IMPLEMENTATION_PLAN.md`, tables/DDL in `BACKEND_SCHEMA.md`.
> **Status:** specification only. Nothing here has been implemented or validated. Numeric values in examples are **illustrative, not results**.
> **Rule for the coding agent:** if this file and another file disagree, `TRD.md` wins for behaviour, `BACKEND_SCHEMA.md` wins for column names. Do not add features, datasets or libraries that are not listed here; if something is missing, apply the stated ASSUMPTION or log a TODO.

---

## 1. System overview

```
 Developer action (pip/npm install | falcon check | IDE file open | API call)
                           │
                ┌──────────▼───────────┐
                │ Interception layer   │  CLI wrapper · local API · VS Code ext   (§5, §6.7, §11)
                └──────────┬───────────┘
                           ▼
                ┌──────────────────────┐
                │ Normalise + validate │  (§6.1)
                └──────────┬───────────┘
                           ▼
                ┌──────────────────────┐        ┌────────────────────┐
                │ Registry verification│◄──────►│ PyPI / npm APIs    │  cache (§6.2)
                └───────┬──────┬───────┘        └────────────────────┘
          not_found ◄───┘      └───► resolves            unavailable ──► fusion (INSUFFICIENT_EVIDENCE)
              ▼                       ▼
        ┌───────────┐          ┌───────────┐
        │  Model A  │          │  Model B  │   (§7)   (§8)
        └─────┬─────┘          └─────┬─────┘
              └──────────┬───────────┘
                         ▼
                ┌──────────────────────┐
                │    Risk fusion       │  tiered verdict + evidence (§9)
                └──────────┬───────────┘
                           ▼
        Persist (check_requests, verdicts) → CLI/IDE alert → feedback

 Independent, scheduled (not in the request path):
   Probe LLMs → extract identifiers → registry check → watchlist → re-check → Model B → alert   (§10)
```

Invariants (do not violate):
1. Model A runs **only** for `not_found`. Model B runs **only** for `resolves`. Never both for one request.
2. Registry `unavailable` ⇒ no model runs; verdict is `REVIEW / INSUFFICIENT_EVIDENCE`.
3. Monitoring never changes the real-time tier in the MVP (FF-06); it only attaches evidence.
4. Falcon is read-only against registries and never downloads or executes package contents.
5. Missing data is reported, never treated as malicious (NFR-08).

## 2. Technology stack

| Layer | Choice | Notes |
|---|---|---|
| Language | Python ≥ 3.11 (A1) | extension in TypeScript |
| API | FastAPI + Uvicorn, pydantic v2 (A3) | |
| CLI | Typer (A4) | entry point `falcon` |
| HTTP | httpx (sync) | tests mock with respx |
| Storage | SQLite via SQLAlchemy 2.x, SQL migration files (A2, A29) | schema: `BACKEND_SCHEMA.md` |
| ML | scikit-learn, pandas, numpy, joblib | Model A baselines, Isolation Forest, calibration |
| Similarity / graph | rapidfuzz, NetworkX | Model B features |
| Parsing | `packaging` (PEP 508 specs) | |
| Embeddings (SHOULD) | sentence-transformers `all-MiniLM-L6-v2` as optional extra | Model A variant A3 only |
| Tests | pytest, respx | offline by default (NFR-10) |
| Quality | ruff, mypy (strict on `domain/`, `pipeline.py`, `fusion.py`) | |
| IDE | VS Code Extension API (TypeScript) | §11 |
| **Not in MVP** | PyTorch / PyTorch Geometric (FF-01), Redis, Docker, web UI | |

Pin exact versions in a lock file at project start; do not guess versions in code.

## 3. Repository layout (A1)

```
falcon/
  pyproject.toml            # extras: [ml] [embeddings] [dev]
  falcon.toml.example
  src/falcon/
    config.py  domain/{types.py,errors.py}  normalize.py  pipeline.py  fusion.py
    registry/{base.py,pypi.py,npm.py,cache.py,http.py,enrichment.py}
    features/{name_features.py,ecosystem_features.py,graph.py}
    models/{model_a.py,model_b.py,artifacts.py}
    storage/{db.py,repositories.py,migrations/001_init.sql,...}
    api/{app.py,schemas.py}
    cli/{main.py,install_wrapper.py,render.py}
    monitor/{prompts.py,llm_clients.py,extract.py,probe.py,watchlist.py}
    data/{sources.py,build.py,splits.py}
    training/{train_a.py,train_b.py,calibrate.py}
    evaluation/{metrics.py,ablations.py,report.py,bench.py}
  data/prompts/prompts_{pypi,npm}.jsonl
  models/{a,b}/<version>/    # model.joblib, feature_spec.json, metrics.json (+calibration.json for A)
  reports/<run_id>/
  extension/                 # VS Code extension
  tests/{unit,integration,fixtures/registry,fixtures/llm}
```

## 4. Domain types (`domain/types.py`)

```python
class Ecosystem(str, Enum):   PYPI = "pypi"; NPM = "npm"
class Resolution(str, Enum):  RESOLVES = "resolves"; NOT_FOUND = "not_found"; UNAVAILABLE = "unavailable"
class Tier(str, Enum):        LOW = "LOW"; REVIEW = "REVIEW"; HIGH = "HIGH"
class Source(str, Enum):      CLI = "cli"; API = "api"; IDE = "ide"; MONITOR = "monitor"

@dataclass(frozen=True)
class Candidate:      raw: str; ecosystem: Ecosystem; normalized: str; source: Source; version_spec: str | None = None

@dataclass
class PackageMetadata:                      # every field except `name` may be None
    name: str; first_release_at: datetime | None; latest_release_at: datetime | None
    release_count: int | None; maintainers: list[str] | None; downloads_last_month: int | None
    dependents_count: int | None; dependency_names: list[str] | None
    summary: str | None; has_repo_url: bool | None; payload_truncated: bool = False

@dataclass
class RegistryResult: resolution: Resolution; metadata: PackageMetadata | None; fetched_at: datetime
                      from_cache: bool; error: str | None

@dataclass
class EvidenceItem:   code: str; message: str; value: float | str | dict | None = None; weight: float | None = None

@dataclass
class ModelOutput:    model: Literal["A","B"]; score: float; evidence: list[EvidenceItem]
                      missing_fraction: float; model_version_id: int; features: dict[str, float | None]

@dataclass
class Verdict:        tier: Tier; category: str; score: float | None; evidence: list[EvidenceItem]
                      explanation: str; resolution: Resolution; model_version_id: int | None
                      fusion_config_id: int; watchlisted: bool
```

Errors (`domain/errors.py`): `InvalidIdentifier`, `UnsupportedEcosystem`, `ModelNotAvailable`, `InternalError`. Registry failures are **not exceptions**; they become `Resolution.UNAVAILABLE`.

## 5. Interfaces

### 5.1 Local HTTP API (`falcon serve`, default `127.0.0.1:8765`, A3)

| Method & path | Request | Response |
|---|---|---|
| `GET /v1/health` | – | `{status, version, db_ok, active_model_a_id, active_model_b_id, fusion_config_id}` |
| `POST /v1/check` | `{identifier, ecosystem, source?="api", version_spec?}` | `CheckResponse` |
| `POST /v1/check/batch` | `{items:[{identifier, ecosystem, version_spec?}], source?}` (≤ 50 items) | `{results:[CheckResponse \| ErrorItem]}` (order preserved) |
| `POST /v1/feedback` | `{verdict_id, action, note?}` | `{id}` |
| `GET /v1/verdicts/{id}` | – | `CheckResponse` |
| `GET /v1/watchlist?status=watching\|registered\|dismissed` | – | `{items:[WatchlistItem]}` |

`feedback.action ∈ {installed, cancelled, overridden, false_positive, confirmed_risk}`.

`CheckResponse` (values illustrative):
```json
{
  "verdict_id": 17, "identifier": "Fast_Date.Utils", "normalized": "fast-date-utils", "ecosystem": "pypi",
  "resolution": "not_found", "tier": "HIGH", "category": "LIKELY_HALLUCINATED", "score": 0.91,
  "model": {"id": "A", "version_id": 3}, "fusion_config_id": 1,
  "evidence": [
    {"code": "REGISTRY_NOT_FOUND", "message": "No package named 'fast-date-utils' on PyPI.", "value": null, "weight": null},
    {"code": "A_SCORE", "message": "Hallucination-likelihood score 0.91 (dataset-calibrated).", "value": 0.91, "weight": null},
    {"code": "A_FEAT_TOKEN_FREQ_MEAN", "message": "Name tokens are unusually generic compared with real package names.", "value": 0.97, "weight": null}
  ],
  "explanation": "…", "registry_metadata": null, "from_cache": false, "watchlisted": false,
  "latency_ms": 412, "persisted": true, "created_at": "2026-10-22T10:00:00Z"
}
```
Errors: `{"error":{"code","message","details"}}` with HTTP `422 INVALID_IDENTIFIER | UNSUPPORTED_ECOSYSTEM`, `503 MODEL_NOT_AVAILABLE`, `500 INTERNAL_ERROR`. Registry outage is **200** with `INSUFFICIENT_EVIDENCE`.

### 5.2 CLI contract (Typer app `falcon`)

| Command | Behaviour | Exit codes |
|---|---|---|
| `falcon pip install <pip args…>` | §6.7 | 0 proceeded/OK · installer's code if install ran and failed · 20 blocked by Falcon · 21 user declined · 2 usage error · 30 internal error handled per A28 |
| `falcon npm install <npm args…>` | §6.7 | same |
| `falcon check <id> -e pypi\|npm [--json] [--no-cache]` | one verdict, never installs | 0 LOW · 10 REVIEW · 20 HIGH · 2 invalid · 30 error |
| `falcon serve [--host --port]` | runs API | – |
| `falcon monitor run\|recheck\|status [--dismiss ID]` | §10, APP_FLOW F8 (A39) | 0 / 2 usage / 30 |
| `falcon data build\|stats` · `falcon train a\|b` · `falcon eval` · `falcon models list\|activate` · `falcon bench` | §12, §7, §8, §13 | 0 / 30 |

Global options: `--db PATH`, `--config PATH`, `--json`, `-v`.

### 5.3 Internal module interfaces

```python
class RegistryAdapter(Protocol):
    ecosystem: Ecosystem
    def normalize(self, raw: str) -> str: ...
    def validate(self, normalized: str) -> None: ...                    # raises InvalidIdentifier
    def lookup(self, normalized: str, *, bypass_cache: bool = False) -> RegistryResult: ...

def extract_name_features(c: Candidate, spec: FeatureSpecA) -> dict[str, float]: ...
def extract_ecosystem_features(m: PackageMetadata, graph: LocalGraph, spec: FeatureSpecB) -> dict[str, float | None]: ...

class ModelAService:  def score(self, c: Candidate) -> ModelOutput        # raises ModelNotAvailable
class ModelBService:  def score(self, c: Candidate, m: PackageMetadata) -> ModelOutput

def fuse(resolution: Resolution, a: ModelOutput | None, b: ModelOutput | None,
         cfg: FusionConfig, watch: WatchInfo | None) -> Verdict

def run_check(c: Candidate, deps: Deps) -> Verdict                          # §6.5, the only entry point used by CLI/API/monitor
```

## 6. Modules

### 6.1 Normalisation and validation (`normalize.py`) — FR-03
| Ecosystem | Normalise | Valid if |
|---|---|---|
| PyPI | `re.sub(r"[-_.]+", "-", s).lower()` (PEP 503) | matches PEP 508 name grammar, 1–214 chars |
| npm | strip, lower-case | matches `^(@[a-z0-9-~][a-z0-9-._~]*/)?[a-z0-9-~][a-z0-9-._~]*$`, ≤ 214 chars |

Reject (`InvalidIdentifier`, **before any network call**): empty, whitespace, `://`, path separators other than the npm scope slash, leading `.`/`_` for npm, control characters. If `normalized != raw.strip()`, add evidence `NORMALIZED_CHANGED`.

### 6.2 Registry verification (`registry/`) — FR-04
| Ecosystem | Existence + metadata | Optional enrichment (lazy, failure ⇒ null) |
|---|---|---|
| PyPI | `GET https://pypi.org/pypi/{name}/json` (200 resolves, 404 not found). First release = min file `upload_time_iso_8601` over `releases`; `requires_dist` → `dependency_names`; maintainers = `info.maintainer`/`info.author` strings (weak signal) | downloads: public PyPI stats service (optional) |
| npm | `GET https://registry.npmjs.org/{name}` with scoped name URL-encoded (`@scope%2Fpkg`); uses full document for `time.created`, `maintainers`, `repository`. Response cap 20 MB; over cap ⇒ `payload_truncated=True` | downloads: `https://api.npmjs.org/downloads/point/last-month/{name}` |
| both | – | `dependents_count`: `DependentsProvider` interface; MVP default returns `None` (A30) |

Rules (A5, A16):
- Allow-listed hosts only; redirects not followed outside the allow-list; header `User-Agent: falcon/<version> (research project)`.
- Timeout 3 s per request; up to 2 retries with backoff (0.5 s, 1 s + jitter) on timeout, 5xx, 429 (honour `Retry-After` ≤ 2 s). Still failing ⇒ `Resolution.UNAVAILABLE`, error text recorded, **not cached** (AC-04.3).
- Global token bucket ≤ 5 requests/s.
- Cache table `registry_cache`: TTL `resolves` 24 h, `not_found` 1 h. `--no-cache` / `bypass_cache` skips reads (writes still happen).
- On `resolves`, upsert normalised data into `packages`, `maintainers`, `package_maintainers`, `package_dependencies` (feeds the Model B graph).

### 6.3 Name features (Model A) — see §7.2.
### 6.4 Ecosystem features and local graph (Model B) — see §8.2.

### 6.5 Pipeline orchestrator (`pipeline.py`) — `run_check`
Fixed order; each step's failure mode is in the table.

| # | Step | On failure |
|---|---|---|
| 1 | validate + normalise | `InvalidIdentifier` → caller maps to 422 / exit 2; **no DB row for verdict**, but a `check_requests` row with `status='invalid'` is written |
| 2 | registry lookup (cache → live) | becomes `UNAVAILABLE` |
| 3 | watchlist lookup (read-only) | ignore on error |
| 4 | branch: `not_found` → Model A · `resolves` → Model B · `unavailable` → skip | `ModelNotAvailable` → propagate (503); never fall back to LOW |
| 5 | `fuse(...)` | – |
| 6 | persist `check_requests` + `verdicts` | log error; return verdict with `persisted=false` |
| 7 | return | – |

Overall pipeline timeout 8 s. Batch uses a thread pool (max 8) sharing the rate limiter.

### 6.6 Storage (`storage/`)
SQLite file default `./var/falcon.db` (A2), WAL mode, foreign keys ON. Migrations = ordered `NNN_*.sql` files applied by a ~50-line runner recording `schema_version` (A29). Repositories return dataclasses, never ORM objects, to callers outside `storage/`.

### 6.7 CLI install wrapper (`cli/install_wrapper.py`) — FR-01, FR-08
1. **Parse** installer args into candidates (A27):
   - pip: take positional specs; parse with `packaging.requirements.Requirement` (strip extras/version); `-r FILE` → read names from the file; `-e`, `git+`, URLs, local paths, `--index-url` etc. ⇒ not checked, listed as `SKIPPED_UNSUPPORTED_SPEC` in output (installer still receives them).
   - npm: `install|i|add <specs>`; parse `name`, `name@range`, `@scope/name@range`; `npm:` aliases, git/URL/file/tarball specs ⇒ skipped. Bare `npm install` (from package.json) ⇒ passed through with a notice (FF-03).
2. Call `run_check` per candidate (in-process, not via HTTP).
3. **Decide** (A12): all `LOW` and all `resolves` → run installer. Any `HIGH` → block (exit 20) unless `--force`. Any `REVIEW` → show verdict and prompt `Proceed? [y/N]` (default No). Non-TTY: REVIEW blocks unless `--yes`; HIGH blocks unless `--force`. Any `not_found` candidate → **never** invoke the installer for the whole command; print the verdict and exit 20 (AC-08.2).
4. **Run installer** with an argument list, no shell: pip → `[sys.executable, "-m", "pip", "install", *args]`; npm → `[shutil.which("npm"), "install", *args]`. Propagate its exit code (AC-08.3).
5. Record feedback (`installed | cancelled | overridden`) via `feedback` table.
6. Internal error / model missing: per A28 treat as REVIEW prompt (non-TTY: block).

## 7. Model A — hallucination-likelihood classifier (FR-05)

### 7.1 Task
Binary classifier on a normalised identifier (+ ecosystem). Output `score = calibrated P(H | x)` ∈ [0,1], "H" = *resembles hallucinated names in the training distribution*. Runs only for `not_found`.

### 7.2 Features (`features/name_features.py`, deterministic, name-only)
- Structural: length, token count (split `-`/`_`/`.`), counts of hyphens/underscores/digits, scope present (npm), character entropy, vowel ratio.
- Token statistics: for each token, log document-frequency among **training-split real names**; mean/min/max token log-frequency; fraction of tokens unseen in training vocabulary. Vocabulary and frequencies are fitted on the training split only and stored in `feature_spec.json` (leakage control).
- Char n-grams (2–4) TF-IDF (variants A1, A3).
- Embedding (variant A3, SHOULD): `all-MiniLM-L6-v2` vector of the raw name, concatenated.

### 7.3 Variants and selection (A6)
| Variant | Representation | Classifier |
|---|---|---|
| A0 | structural + token stats | logistic regression |
| A1 | A0 + char n-gram TF-IDF | logistic regression |
| A2 | A0 | `HistGradientBoostingClassifier` |
| A3 (SHOULD) | A1 + MiniLM embedding | logistic regression |

Select by **validation PR-AUC**; ties ⇒ simpler variant. Calibrate on the validation split: isotonic if ≥ 1000 validation positives, else sigmoid/Platt (A15). Evaluate on the test split **once**, after selection. Seeds fixed (`seed=42` default, in `metrics.json`).

### 7.4 Explanation (A19)
Evidence = top 3 features by |z-score| of the candidate's feature value against the **real-name** training distribution, each with direction, emitted as `A_FEAT_<NAME>`; plus `A_SCORE`. Model-agnostic, so it works for every variant.

### 7.5 Known limitations (must appear in the paper's limitations)
1. Negatives are *existing* names; non-existent-but-human-plausible names are not in training. The score measures resemblance to hallucinated names, not "would a human publish this".
2. Calibration reflects the **dataset prior**, not the real-world rate of hallucinations among non-resolving names. Report as "dataset-calibrated score".
3. Label noise: a hallucinated name may be registered later (handled by the double-check in §12.2).
4. Generator drift: new LLMs may hallucinate differently (mitigation: monitoring reruns; leave-one-LLM-out evaluation, §13).

### 7.6 Artifact
`models/a/<version>/{model.joblib, feature_spec.json, metrics.json, calibration.json}` + row in `model_versions` (type `A`, dataset snapshot id, checksum, metrics JSON, `is_active`). Loader refuses an artifact whose checksum or `feature_spec` hash mismatches, or whose ecosystem list excludes the request.

## 8. Model B — ecosystem anomaly detector (FR-06)

### 8.1 Task
Score a **resolving** package's metadata and graph position for atypical, risk-oriented characteristics relative to a reference sample of real packages. Output `score` ∈ [0,1] = percentile rank of the anomaly score within the reference sample (higher = more anomalous).

### 8.2 v1 design (A9)
**Graph (NetworkX, built from `packages`, `maintainers`, `package_maintainers`, `package_dependencies`):** nodes = packages, maintainers; edges = `maintained_by`, `depends_on`, and `name_similar_to` (to the top-N popular package names, via rapidfuzz). Features are *graph-derived tabular features*, so the MVP needs no GNN (GNN = FF-01).

**Features (all nullable; missing indicators + median imputation fitted on reference sample; `missing_fraction` reported):**
| Feature | Source |
|---|---|
| `age_days`, `days_since_latest_release`, `release_count`, `releases_per_30d` | registry metadata |
| `maintainer_count`, `maintainer_other_package_count`, `maintainer_other_median_age_days` | maintainers + local graph (null if maintainer never seen) |
| `downloads_last_month` (log) | enrichment |
| `dependency_count`, `dependents_count` | metadata / provider (A30) |
| `has_repo_url`, `summary_length` | metadata |
| `max_name_similarity_to_popular`, `closest_popular_name` | rapidfuzz vs top-N popular names (N configurable, default 5000) |
| `single_recent_release` (= 1 release and age < 30 d) | derived |

**Risk-direction transforms (A11):** every feature is transformed so that a larger value means "riskier" (e.g., `young = -log(age_days+1)`, `low_adoption = -log(downloads+1)`), so an Isolation Forest does not flag *very popular* packages as anomalous.

**Model:** `IsolationForest` trained on a reference sample (A10: default 20 000 packages per ecosystem, stratified across age and popularity). `score` = empirical CDF of the raw anomaly score on the reference sample. Optional supervised variant (logistic regression) only if a labelled set is obtained (A23).

### 8.3 Explanation (A19)
For each risk-transformed feature whose value is above the reference 90th percentile emit evidence: `B_FEAT_YOUNG_PACKAGE`, `B_FEAT_LOW_ADOPTION`, `B_FEAT_FEW_RELEASES`, `B_FEAT_MAINTAINER_NO_HISTORY`, `B_FEAT_SIMILAR_TO_POPULAR` (value: `{name, similarity}`), `B_FEAT_NO_REPO_LINK`; plus `B_SCORE`; plus `B_FEAT_MISSING_METADATA` if `missing_fraction > 0`. If none fire: single item `B_NO_DISTINGUISHING_SIGNALS`.

### 8.4 Artifact
`models/b/<version>/{model.joblib, feature_spec.json, reference_cdf.json, popular_names.json, metrics.json}` + `model_versions` row (type `B`).

### 8.5 Limitations
PyPI exposes weaker maintainer/adoption metadata than npm; removed malicious packages cannot be fetched, which limits labelled evaluation (A23); an unsupervised detector reports *atypicality*, not maliciousness.

## 9. Risk fusion (`fusion.py`) — FR-07

Inputs: `resolution`, `a` (when `not_found`), `b` (when `resolves`), `FusionConfig`, optional `watch` info. `FusionConfig` (table `fusion_configs`): `a_review`, `a_high`, `b_review`, `b_high`, `max_missing_fraction`, `version`, `is_active`.

**Decision table — evaluate top to bottom, first match wins (AC-07.1):**

| # | resolution | condition | tier | category |
|---|---|---|---|---|
| 1 | `unavailable` | – | `REVIEW` | `INSUFFICIENT_EVIDENCE` |
| 2 | `resolves` | `b.missing_fraction > max_missing_fraction` | `REVIEW` | `INSUFFICIENT_EVIDENCE` |
| 3 | `not_found` | `a.score ≥ a_high` | `HIGH` | `LIKELY_HALLUCINATED` |
| 4 | `not_found` | `a_review ≤ a.score < a_high` | `REVIEW` | `POSSIBLY_HALLUCINATED` |
| 5 | `not_found` | `a.score < a_review` | `LOW` | `NOT_FOUND_LOW_SIGNAL` |
| 6 | `resolves` | `b.score ≥ b_high` | `HIGH` | `ANOMALOUS_RESOLVING_PACKAGE` |
| 7 | `resolves` | `b_review ≤ b.score < b_high` | `REVIEW` | `SUSPICIOUS_RESOLVING_PACKAGE` |
| 8 | `resolves` | `b.score < b_review` | `LOW` | `NO_ANOMALY_SIGNALS` |

Notes: `verdict.score` = `a.score` or `b.score` (null for row 1). `LOW` on a `not_found` name still means "do not install" because nothing exists to install (§6.7 step 3). If `watch` is present, append evidence `WATCHLISTED_NAME` (and `WATCHLIST_NAME_REGISTERED` when status is `registered`) **without changing tier** (FF-06). `explanation` is built from a fixed template per category plus the top evidence messages; no LLM is used.

**Initial threshold defaults (A14, placeholders until calibrated on the validation split):** `a_review=0.5`, `a_high=0.8`, `b_review=0.95`, `b_high=0.99`, `max_missing_fraction=0.5`. After training, `falcon eval` proposes thresholds (`a_high` = lowest threshold with validation precision ≥ 0.9; `a_review` = lowest threshold with validation recall ≥ 0.8; targets editable) and writes a new `fusion_configs` row; activation is manual.

## 10. Proactive monitoring (`monitor/`) — FR-11

| Step | Spec |
|---|---|
| Prompts | `data/prompts/prompts_<eco>.jsonl`, one JSON object per line: `{id, ecosystem, language, category, text}`. MVP ≥ 100 prompts, target 300 (A24). Prompts ask for coding tasks, never for package names directly. |
| LLM clients (A25) | `LLMProbeClient` interface; MVP implementations: `OpenAICompatibleClient` (configurable base URL, model id, key from env `FALCON_LLM_<SOURCE>_API_KEY`; covers hosted and locally served models) and `ReplayClient` (reads saved responses, for tests). Each LLM is a row in `llm_sources` with `kind ∈ {commercial, open_source}`. |
| Run | `falcon monitor run --source <name> [--prompts FILE] [--limit N]` creates a `probe_runs` row, queries each prompt once (temperature 0.7, configurable), stores each response's extracted identifiers in `probe_observations`. |
| Extraction | Regex over response text for `pip install …`, `python -m pip install …`, `npm install|i|add …`, and requirements/`package.json` fenced lines; strip flags/versions; normalise; dedupe per response. `import` statements are **not** mapped (FF-05). |
| Check | Each distinct normalised identifier → registry lookup only (same adapter, cache and rate limiter as §6.2; **no model, no `check_requests`/`verdicts` row**), so collection works before any model exists. Observation stores `resolution_at_probe`. The full pipeline (`run_check(source=MONITOR)`) is used only by `recheck` (next row). |
| Watchlist | Identifier enters `watchlist` (`status='watching'`) when `not_found` in ≥ **K = 2 distinct probe runs** (A13). Stores `first_seen_at`, `run_count`, `source_llm_count`. |
| Recheck | `falcon monitor recheck` re-verifies each `watching` identifier with cache bypassed. If it now resolves: set `status='registered'`, `registered_at` = `first_release_at` (or now if unknown); run Model B; insert one `watchlist_alerts` row (UNIQUE per `watchlist_id`) with the Model B verdict. Idempotent. |
| Scheduling | Manual or OS scheduler (cron/Task Scheduler); no daemon (A26). |
| Safety | Never registers names, never publishes the watchlist, keeps it local (the hallucinated-name corpus is security-sensitive; the originating study also withholds its list). |

## 11. VS Code extension (SHOULD, FR-12) — `extension/`
- Activates when the workspace contains `requirements*.txt` or `package.json`; requires `falcon serve` running (`falcon.apiUrl`, default `http://127.0.0.1:8765`, `falcon.timeoutMs` default 5000).
- Parses dependency **names only** (ignores versions/URLs/paths); sends `POST /v1/check/batch` with `source:"ide"` on open and on save (debounced 1 s).
- `DiagnosticCollection`: `HIGH` → Error, `REVIEW` → Warning (message = `explanation`), `unavailable` → Information, `LOW` → none. Hover shows evidence items.
- Commands: `Falcon: Check selection`, `Falcon: Check file`. API unreachable ⇒ one non-blocking notification, no diagnostics.
- Out of scope: intercepting live AI completions (FF-04).

## 12. Data

### 12.1 Sources (A20, A21, A32, A33)
| Role | Source | Status |
|---|---|---|
| **Positive (primary)** | Own probe collection (§10) | Real LLM outputs; the MVP's main positive class |
| Positive (optional) | Spracklen et al. hallucinated-name list | **Not public** — request-only for verified researchers. Import via `falcon data import --source external --file …` only if access is granted; never a dependency; never redistributed (A21) |
| Positive (optional) | DepScope GitHub dataset | **Unverified in this session** — check existence, licence and provenance before use (A32) |
| Negative N1 | LLM-suggested names that *resolve* (same distribution as positives) | from probe |
| Negative N2 | Popular real packages (PyPI: public top-packages list; npm: sampled via downloads API) | verify URLs at build time (A20) |
| Negative N3 | Random sample of real registry names (PyPI simple index; npm name list from a public package-name dataset) | verify availability at build time (A20) |
| Stress subset N4 | Recently first-released legitimate packages (≤ 90 days), for false-positive measurement | PyPI newest-packages feed; npm source to be identified, else report PyPI only (A33) |
| Model B reference | Registry metadata of a stratified real sample (A10) | fetched under rate limits, cached |
| Model B evaluation positives | OSV malicious-package advisories | limited by removed-package metadata (A23) |

No synthetic names are generated anywhere.

### 12.2 Labelling and snapshots
- Positive iff `not_found` at extraction **and** at snapshot freeze (double check, A31). A name that became registered in between is excluded from Model A positives and logged as a candidate case study for Model B.
- `falcon data build` writes `dataset_snapshots` (name, created_at, row_count, SHA-256 of canonical CSV, split seed) and `dataset_samples` (`role`, `normalized_name`, `group_key`, `ecosystem`, `label`, `source_kind`, `source_llm_id`, `split`, `collected_at`; semantics of `role` and `split='stress'` in A34/A35 and BACKEND_SCHEMA §2.3).
- Splits (A8): unique normalised names; group names that collide after removing separators; stratified 70/15/15 by label × ecosystem; same name never in two splits (AC-13.1). Token vocabularies fitted on train only.

## 13. Evaluation (`falcon eval`) — FR-14

| Target | Metrics | Baselines / ablations |
|---|---|---|
| Model A | PR-AUC, ROC-AUC, precision/recall/F1 at active thresholds, Brier score, expected calibration error + reliability curve, per-ecosystem and per-source breakdown | prior/majority baseline; random; rule baseline "hyphenated ≥ 2 tokens"; A0 vs A1 vs A2 (vs A3); features-only vs +n-grams vs +embedding |
| Model A generalisation | leave-one-LLM-out: hold out all positives from one `llm_source`, train on the rest (A18) | – |
| Model A false positives | FPR on N4 stress subset | – |
| Model B | anomaly-rate (% ≥ `b_review`) on established sample vs N4 recent legitimate sample; where labelled cases exist (OSV, `role='B_EVAL'`) report recall at `b_review` with N stated; watchlist-registered names are reported as unlabelled case studies | feature ablations: age-only, similarity-only, adoption-only, all (A23: **no malicious-detection accuracy is claimed unless a labelled set of adequate size exists**) |
| System | latency cold/warm (p50/p95) via `falcon bench`; tier distribution on held-out sets; component ablation "existence check only" vs "A only" vs "A + B + fusion" on the evaluation items where labels exist | – |

Reports: `reports/<run_id>/{metrics.json, tables.md, curves/*.png, config.json}`. All numbers in the paper must come from these files.

## 14. Security, errors, logging
- API binds to `127.0.0.1` only by default; no auth in MVP (local tool); CORS disabled.
- No `shell=True`; installer args are lists; identifiers validated before URL construction; scoped npm names percent-encoded.
- Package contents are never downloaded or executed. Only identifiers and registry metadata are stored; no file paths, source code or environment data are stored or sent.
- Secrets only from environment variables; never logged or persisted.
- Logging: stdlib `logging`, JSON lines to `./var/falcon.log`, levels INFO default; no secrets, no request bodies beyond identifier + ecosystem.
- Failure policy for internal errors in the CLI wrapper (A28): behave as REVIEW (prompt; non-TTY blocks).

## 15. Assumption register

| ID | Assumption (default chosen where materials were silent) |
|---|---|
| A1 | Python ≥ 3.11; `src/falcon` layout; lock-file versions |
| A2 | SQLite (WAL) at `./var/falcon.db`; SQLAlchemy 2.x |
| A3 | FastAPI/Uvicorn, `127.0.0.1:8765`, no auth |
| A4 | Typer CLI, httpx sync client |
| A5 | Registry cache TTL: `resolves` 24 h, `not_found` 1 h, `unavailable` never cached; token bucket ≤ 5 req/s; 3 s timeout, 2 retries |
| A6 | Model A variants A0–A3, selected on validation PR-AUC |
| A7 | Negatives are existing real names; Model A scores resemblance to hallucinated names (limitation §7.5) |
| A8 | Split policy 70/15/15 by unique normalised name with separator-collapsed grouping |
| A9 | Model B v1 = graph-derived tabular features + Isolation Forest; GNN deferred (FF-01) |
| A10 | Model B reference sample 20 000 packages/ecosystem, stratified by age and popularity |
| A11 | Risk-direction transforms so larger = riskier |
| A12 | CLI policy: HIGH blocks unless `--force`; REVIEW prompts (default No); non-TTY REVIEW blocks unless `--yes` |
| A13 | Watchlist threshold K = 2 distinct probe runs |
| A14 | Initial fusion thresholds `a_review 0.5, a_high 0.8, b_review 0.95, b_high 0.99, max_missing 0.5`; replaced by validation-derived values |
| A15 | Calibration: isotonic if ≥ 1000 validation positives, else sigmoid |
| A16 | Latency targets p95 ≤ 500 ms warm, ≤ 3 s cold — to be measured, not assumed |
| A17 | Probe temperature 0.7, one completion per prompt per run |
| A18 | Leave-one-LLM-out evaluation for generator generalisation |
| A19 | Explanations are percentile/z-score based, model-agnostic |
| A20 | Popular/random name lists for PyPI and npm are fetched from public sources whose URLs must be verified at build time; fallback is N1 only |
| A21 | The Spracklen hallucinated-name list is request-only; the MVP does not depend on it |
| A22 | Origin of the term "slopsquatting" is unverified; do not attribute it to Krishna et al. until checked |
| A23 | Model B evaluation is limited by removed-package metadata; no malicious-detection accuracy claimed without an adequate labelled set |
| A24 | Prompt corpus ≥ 100 prompts (MVP), target 300 |
| A25 | One OpenAI-compatible probe client covers hosted and local models; keys via env |
| A26 | Monitoring is run manually or via OS scheduler; no daemon |
| A27 | CLI parses plain package specs and `-r` files only; VCS/URL/path specs and bare `npm install` are passed through unchecked with a notice |
| A28 | Internal error in the wrapper ⇒ behave as REVIEW |
| A29 | Hand-rolled SQL migration runner instead of Alembic |
| A30 | `dependents_count` provider returns `None` in MVP (no verified endpoint) |
| A31 | Positive labels require `not_found` at extraction and at snapshot freeze |
| A32 | DepScope dataset existence/licence unverified; optional |
| A33 | Recent-legitimate stress subset: PyPI feed; npm source TBD, else PyPI only |
| A34 | `dataset_samples.role` ∈ {`A`, `B_REF`, `B_EVAL`}; N4 rows are `role='A'`, `split='stress'`, never used for training, selection or calibration; they feed the false-positive measurement and the Model B anomaly-rate comparison |
| A35 | Model B reference rows (`B_REF`) are split `train` (fit Isolation Forest + reference CDF; default 20 000/ecosystem, A10) and `test` (held-out established sample; default 5 000/ecosystem) |
| A36 | Extra evidence codes `REGISTRY_RESOLVES`, `REGISTRY_UNAVAILABLE`; extra error codes `INVALID_REQUEST` (422, incl. batch > 50) and `NOT_FOUND` (404); full catalogue in BACKEND_SCHEMA §6 |
| A37 | SQLite storage conventions: UTC `YYYY-MM-DDTHH:MM:SSZ` text timestamps, 0/1 booleans, JSON in `TEXT` with `json_valid` checks, SQLite ≥ 3.35 with JSON functions |
| A38 | One `probe_runs` row per (LLM source × ecosystem prompt file); probe response text is not stored, only its SHA-256 |
| A39 | Watchlist dismissal via `falcon monitor status --dismiss ID` (only from `watching`) |
| A40 | CLI wrapper: `--force` implies `--yes`; `--json` makes the wrapper non-interactive; exit 30 only when no decision is possible (pipeline errors on a candidate are handled as REVIEW per A28) |
| A41 | Wrapper feedback: `installed` (LOW, installer exit 0), `overridden` (REVIEW/HIGH proceeded, installer exit 0), `cancelled` (declined or blocked); no row if the installer fails; feedback rows are append-only |
| A42 | `recheck` processes `watching` rows and `registered` rows that lack an alert (crash / missing-Model-B recovery) |
| A43 | `max_name_similarity_to_popular` excludes the identical name from the comparison set |
| A44 | `falcon models list` shows model versions and fusion configs; `falcon models activate <a\|b\|fusion> <id>` activates one in a single transaction |
| A45 | `falcon data build` aborts if any label × ecosystem stratum has < 20 samples (technical minimum for stratified splitting, not a performance target) |

## 16. Configuration (`falcon.toml`, overridable by env `FALCON_*`)
`db_path`, `api.host`, `api.port`, `registry.timeout_s`, `registry.retries`, `registry.rate_per_s`, `cache.ttl_resolves_h`, `cache.ttl_not_found_h`, `cli.fail_mode`, `monitor.k_runs`, `monitor.temperature`, `models.dir`, `popular_names_n`.

## 17. Testing strategy (NFR-10)
- **Unit:** normalisation (property-style cases from AC-03), registry adapters against recorded fixtures (200/404/5xx/timeout), feature extractors, fusion table (one test per row + precedence), extraction regexes, CLI arg parser (pip/npm specs incl. skipped forms).
- **Integration:** `run_check` end-to-end with mocked registry and tiny trained fixture models; API contract tests against §5.1; CLI with a fake installer (hidden `--installer-cmd` test hook); monitor run with `ReplayClient`; recheck idempotency.
- **Reproducibility:** training twice with the same seed/snapshot yields identical `metrics.json` (AC-05.3).
- **Live network tests:** marked `@pytest.mark.live`, skipped by default.
