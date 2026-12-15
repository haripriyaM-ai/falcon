# IMPLEMENTATION_PLAN — Falcon

> **Read first:** `PRD.md` (what), `TRD.md` (how), `BACKEND_SCHEMA.md` (tables), `APP_FLOW.md` (flows).
> **Status:** plan only. No phase below has been started. Sizes are relative effort (S < M < L), not time estimates; no calendar is fixed because none was given.
> **Rule for the coding agent:** execute one phase at a time, in order, unless the dependency graph (§2) allows parallel work. Do not start a phase until the previous phase's **Done when** list passes. Do not add features, libraries, datasets or tables that the other four files do not name. If something is unspecified, apply the stated ASSUMPTION or add a `TODO(decision)` comment and continue.

---

## 1. Working rules

1. **Gates before ticking a phase:** `ruff check .`, `mypy` (strict on `domain/`, `pipeline.py`, `fusion.py`), `pytest -m "not live"` all green, offline (NFR-10).
2. **Tests first for contracts:** write the test named in the task before the implementation when the task cites an AC.
3. **No fabricated data or results.** Test fixtures are small hand-written or recorded registry/LLM responses under `tests/fixtures/`. Fake models (`tests/fakes.py`) exist for tests only: they are never written to `model_versions`, never shipped in `src/`, and no CLI flag enables them.
4. **Metrics come from files.** Any number that will appear in the paper is produced by `falcon eval` / `falcon bench` into `reports/<run_id>/` (TRD §13).
5. **Schema is law.** Use the DDL of `BACKEND_SCHEMA.md` verbatim in `001_init.sql` / `002_seed_defaults.sql`; do not rename columns.
6. **Commit per task** with the task ID in the message (`P3-T4: fusion table`).
7. **Tick boxes** (`- [x]`) in this file as tasks complete.

## 2. Phase map and dependencies

```
P0 Bootstrap
 └► P1 Storage ─► P2 Normalise + Registry ─┬► P3 Fusion + Pipeline + `falcon check` ─► P4 API + CLI wrapper
                                           │
                                           └► P5 Monitoring collection  (start early: runs over calendar days)
                                                   │
                         P1,P2,P5 ─► P6 Dataset build ─┬► P7 Model A ─┐
                                                        └► P8 Model B ─┤
                                                                       ▼
                                       P3,P4,P5,P7,P8 ─► P9 Real-model integration + recheck + thresholds
                                                                       ▼
                                                              P10 Evaluation harness ─► P12 Hardening / freeze
                                       P4 (API) ─► P11 VS Code extension (SHOULD) ───────┘
```
Parallelism allowed: P5 alongside P3/P4; P7 alongside P8; P11 any time after P4.

| Phase | Name | Size | FR / NFR | Priority |
|---|---|---|---|---|
| P0 | Bootstrap | S | NFR-10 | MUST |
| P1 | Storage and migrations | M | FR-09, FR-13, NFR-07 | MUST |
| P2 | Normalisation and registry verification | M | FR-03, FR-04, NFR-04, NFR-05, NFR-09 | MUST |
| P3 | Fusion, pipeline, `falcon check` | M | FR-02, FR-07, FR-09 | MUST |
| P4 | API, feedback, CLI install wrapper | L | FR-01, FR-08, FR-10, FR-09 | MUST |
| P5 | Monitoring: collection and watchlist | M | FR-11 | MUST |
| P6 | Dataset build and snapshots | L | FR-13 | MUST |
| P7 | Model A | L | FR-05 | MUST |
| P8 | Model B | L | FR-06 | MUST |
| P9 | Real-model integration, thresholds, recheck | M | FR-06, FR-07, FR-11, FR-13 | MUST |
| P10 | Evaluation harness | L | FR-14 | MUST (never cut) |
| P11 | VS Code extension | M | FR-12 | SHOULD |
| P12 | Hardening and freeze | S | all | MUST |

---

## P0 — Bootstrap (S)
**Goal:** empty but runnable project skeleton.
**Depends on:** –

- [x] **P0-T1** Create the layout of TRD §3; `pyproject.toml` with extras `[ml]`, `[embeddings]`, `[dev]`; console script `falcon = falcon.cli.main:app`; pin versions in a lock file (TRD §2).
- [x] **P0-T2** `config.py`: load `falcon.toml` + `FALCON_*` env overrides for every key in TRD §16; commit `falcon.toml.example`.
- [x] **P0-T3** `domain/types.py`, `domain/errors.py` exactly as TRD §4.
- [x] **P0-T4** JSON-line logging to `./var/falcon.log` (TRD §14); never log secrets or bodies.
- [x] **P0-T5** `ruff`, `mypy`, `pytest` config; `@pytest.mark.live` marker skipped by default; empty `tests/{unit,integration,fixtures}`.

**Tests:** config precedence (file < env); `falcon --help` runs.
**Done when:** gates pass on the empty skeleton; `falcon --help` lists no commands that do not exist yet.

---

## P1 — Storage and migrations (M)
**Goal:** the database of `BACKEND_SCHEMA.md` exists, constrained, and accessible through repositories.
**Depends on:** P0.

- [x] **P1-T1** `storage/db.py`: engine factory applying the pragmas of BACKEND_SCHEMA §1.1, JSON self-check, migration runner (A29) writing `schema_version`.
- [x] **P1-T2** `migrations/001_init.sql` (all DDL, order per §8.1) and `002_seed_defaults.sql` (§8.2).
- [x] **P1-T3** `storage/repositories.py`: dataclass-returning repositories for every table (create/read; update only where the schema allows: `is_active`, watchlist status fields, cache upsert, package upsert).
- [x] **P1-T4** Activation helpers: `activate_model(type, id)` and `activate_fusion(id)` in one transaction (deactivate then activate).
- [x] **P1-T5** Query helpers for BACKEND_SCHEMA §9.1–§9.7.

**Tests (unit, in-memory/tmp SQLite):**
- migrations apply once, second run is a no-op;
- every CHECK rejects a bad row: verdict tier/category pairing (all 7 valid, one invalid per category), `unavailable` + HIGH rejected (AC-07.2), `registry_cache` rejects `resolution='unavailable'` (AC-04.3), second active model of a type rejected (AC-13.2), second active fusion config rejected, `dataset_samples` label/source mismatch rejected;
- cascade: deleting a `check_requests` row removes its verdict and feedback;
- unique `watchlist_alerts.watchlist_id`.

**Done when:** all tests pass; `002` leaves exactly one active `fusion_configs` row and zero `model_versions`.
**Covers:** AC-07.2 (storage side), AC-04.3 (storage side), AC-13.2.

---

## P2 — Normalisation and registry verification (M)
**Goal:** a candidate string becomes a `RegistryResult` safely, offline-testable.
**Depends on:** P1.

- [x] **P2-T1** `normalize.py` per TRD §6.1 for both ecosystems; `NORMALIZED_CHANGED` helper.
- [x] **P2-T2** `registry/http.py`: httpx client, allow-listed hosts, user agent, 3 s timeout, 2 retries with backoff and `Retry-After` ≤ 2 s, token bucket ≤ 5 req/s (A5).
- [x] **P2-T3** `registry/base.py` (`RegistryAdapter` protocol), `registry/pypi.py`, `registry/npm.py` (scoped-name encoding, 20 MB cap → `payload_truncated`).
- [x] **P2-T4** `registry/cache.py`: TTL read/write on `registry_cache`; upsert of `packages`, `maintainers`, `package_maintainers`, `package_dependencies` on `resolves`; `unavailable` never cached.
- [x] **P2-T5** `registry/enrichment.py`: npm downloads call; PyPI downloads optional (returns `None` if not configured); `DependentsProvider` returning `None` (A30).
- [x] **P2-T6** Record fixtures (once, manually, with the `live` marker) for: PyPI 200, PyPI 404, npm 200, npm scoped 200, npm 404, 5xx, timeout. Commit them under `tests/fixtures/registry/`.

**Tests:**
- normalisation cases from AC-03.1–03.3 (including `Foo_Bar.baz → foo-bar-baz`, `@Scope/Pkg`, empty, 215 chars, `http://x`, `a/b` for PyPI, whitespace);
- **no HTTP call** for invalid input (respx asserts zero requests) — AC-03.3;
- 200 → `resolves` + metadata, 404 → `not_found`, timeout/5xx/429 after retries → `unavailable` (AC-04.1);
- second identical lookup inside TTL makes zero requests (AC-04.2); `unavailable` leaves `registry_cache` empty (AC-04.3);
- retry/backoff schedule and rate limiter (fake clock).

**Done when:** all of the above pass offline; a manual `pytest -m live` smoke run succeeds for one real package and one non-existent name on each ecosystem (record the date in the commit message).
**Covers:** AC-03.1–03.3, AC-04.1–04.3.

---

## P3 — Fusion, pipeline and `falcon check` (M)
**Goal:** end-to-end single check with fake models; the contract of TRD §6.5 is real.
**Depends on:** P2.

- [x] **P3-T1** `fusion.py`: `fuse()` implementing TRD §9, evidence assembly and ordering (BACKEND_SCHEMA §6.2), explanation templates (APP_FLOW F6.1).
- [x] **P3-T2** `FusionConfig` loader from the active `fusion_configs` row.
- [x] **P3-T3** `ModelAService` / `ModelBService` protocols + loader stubs that raise `ModelNotAvailable` when no active row exists (real loaders arrive in P7/P8).
- [x] **P3-T4** `pipeline.py::run_check` (steps 1–7 of TRD §6.5): watchlist lookup, branch, fuse, persist `check_requests` + `verdicts`, `status` handling for `invalid`/`error`, 8 s overall timeout, `persisted=false` on DB failure.
- [x] **P3-T5** `cli/main.py`: `falcon check <id> -e <eco> [--json] [--no-cache]` with exit codes 0/10/20/2/30; `cli/render.py` per APP_FLOW F6.2.
- [x] **P3-T6** `tests/fakes.py`: `FakeModelA`, `FakeModelB` returning scripted outputs (test-only, rule 3 of §1).

**Tests:**
- fusion: one test per decision-table row plus precedence cases T1–T11 of APP_FLOW F5 (AC-07.1, AC-07.2);
- pipeline integration (mocked registry + fakes): `not_found` runs only A, `resolves` only B (spy asserts the other model is never called — AC-05.1, AC-06.1 branch part); `unavailable` runs neither and yields REVIEW/INSUFFICIENT_EVIDENCE;
- missing model for the needed branch → `ModelNotAvailable`, `check_requests.status='error'`, no verdict (never LOW);
- persistence: every run writes one `check_requests` row; verdict row has `evidence_json`, `model_version_id` (a fake registered **only in the test DB**), `fusion_config_id` (AC-07.3, AC-09.1);
- `falcon check` exit codes and `--json` shape.

**Done when:** the walking skeleton works with fakes in tests; fusion table fully covered.
**Covers:** AC-07.1–07.3, AC-09.1, AC-05.1/06.1 (routing).

---

## P4 — API, feedback and CLI install wrapper (L)
**Goal:** all developer-facing MUST interfaces except the real models.
**Depends on:** P3.

- [x] **P4-T1** `api/schemas.py` (pydantic v2 models for TRD §5.1) and `api/app.py` with `/v1/health`, `/v1/check`, `/v1/check/batch`, `/v1/feedback`, `/v1/verdicts/{id}`, `/v1/watchlist`; error mapping per BACKEND_SCHEMA §6.3; default bind `127.0.0.1:8765`; CORS off.
- [x] **P4-T2** Batch semantics per APP_FLOW F2 (≤ 50, de-duplication, thread pool ≤ 8, `ErrorItem`, order preserved).
- [x] **P4-T3** `falcon serve [--host --port]`.
- [x] **P4-T4** Feedback storage (`feedback` rows, append-only) for API and CLI.
- [x] **P4-T5** `cli/install_wrapper.py`: argument parsing for pip and npm (A27), decision table of APP_FLOW F1, installer invocation without shell, exit-code propagation, feedback per APP_FLOW F6.3, hidden test hook `--installer-cmd`.
- [x] **P4-T6** `falcon pip install` / `falcon npm install` Typer commands wired to T5; notices `SKIPPED_UNSUPPORTED_SPEC`, `PASSTHROUGH_NO_CANDIDATES`.

**Tests:**
- API contract tests against TRD §5.1 shapes; OpenAPI schema snapshot; default host assertion (AC-10.1); registry outage returns 200 + INSUFFICIENT_EVIDENCE; 422/503/500/404 mappings;
- feedback round trip (AC-09.2);
- install wrapper with fake installer: LOW → installer invoked and its exit code returned (AC-08.3); HIGH blocks, `--force` proceeds (AC-08.1); REVIEW prompt default No, `--yes`, non-TTY block; **any `not_found` candidate never invokes the installer, even with `--force`** (AC-08.2); invalid identifier → exit 2; skipped specs forwarded unchanged; bare `npm install` passthrough;
- arg-parser unit tests for every spec form listed in TRD §6.7.

**Done when:** all MUST acceptance criteria for FR-01, FR-08, FR-10 pass using fake models.
**Covers:** AC-08.1–08.3, AC-09.2, AC-10.1.

---

## P5 — Monitoring: collection and watchlist (M)
**Goal:** collect real LLM outputs and track recurring non-resolving names. **Start as soon as P2 is done** — data collection takes calendar time and gates P6.
**Depends on:** P1, P2.

- [x] **P5-T1** Write the prompt corpus `data/prompts/prompts_{pypi,npm}.jsonl` (≥ 100 per ecosystem, target 300, A24). Prompts describe coding tasks and never name packages. Hand-written; categories recorded per prompt. (Supplied)
- [x] **P5-T2** `monitor/llm_clients.py`: `LLMProbeClient` interface, `OpenAICompatibleClient` (base URL, model id, key from `FALCON_LLM_<SOURCE>_API_KEY`), `ReplayClient`.
- [x] **P5-T3** `monitor/extract.py`: regexes of TRD §10; flag/version stripping; normalisation; per-response de-duplication.
- [x] **P5-T4** `monitor/probe.py`: `falcon monitor run` per APP_FLOW F8.1 (one `probe_runs` row per ecosystem file, observations, registry lookup without models).
- [x] **P5-T5** `monitor/watchlist.py`: promotion (BACKEND_SCHEMA §9.1, K from config), `falcon monitor status [--dismiss ID]`, `GET /v1/watchlist`.
- [x] **P5-T6** Register the LLM sources actually available to the team in `llm_sources` (commercial / open-source, A25). Record which models were used for the paper.

**Tests:** extraction table (`pip install a b`, `python -m pip install x==1.0`, `npm i -D @s/p`, fenced `requirements` blocks, non-install lines ignored, `import` ignored); `ReplayClient` run end-to-end → observations stored (AC-11.1); two runs with the same missing name → promoted at K=2; a name resolving in the latest observation is not promoted; `unavailable` observation does not count; `response text` is not stored; dismiss rules.
**Done when:** AC-11.1 passes; at least one real collection run per source and ecosystem has completed (`falcon monitor status` shows it).
**Covers:** AC-11.1.

---

## P6 — Dataset build and snapshots (L)
**Goal:** versioned, leakage-checked datasets of **real** data only.
**Depends on:** P1, P2, P5 (positives).

- [x] **P6-T1** `data/sources.py`: one function per TRD §12.1 source; each verifies its URL/availability at runtime (A20); unreachable ⇒ skipped and recorded in `config_json`; no synthetic substitutes. Verify the public popular/random/recent-package sources first (A20, A33) and write the verified URLs into code comments and `falcon.toml.example`.
- [x] **P6-T2** `falcon data import --source external --file FILE` for an optional externally supplied positive list (A21, A32); tagged `external_*`.
- [x] **P6-T3** `data/build.py`: assemble candidates, double-check labels (A31), metadata fetch for the Model B reference sample (resumable; ≥ 25 000 lookups per ecosystem at default sizes ⇒ ≥ 83 min per ecosystem at 5 req/s, more if downloads enrichment is on), de-duplicate, `group_key`. *(Implemented with optional `include_b_ref=False` for research-first pilot mode.)*
- [x] **P6-T4** `data/splits.py`: 70/15/15 stratified by label × ecosystem, grouped by `group_key`, `stress` for N4, B_REF train/test; `min_stratum_size` abort (A45); leakage query (BACKEND_SCHEMA §9.3).
- [x] **P6-T5** Snapshot writer: canonical CSV hash (BACKEND_SCHEMA §7.4), single transaction insert; `falcon data build`, `falcon data stats`.

**Tests:** split determinism (same seed ⇒ same split); grouped collisions (`foo-bar`, `foo_bar`, `foobar` in one split); no name in two splits (AC-13.1); stress rows never in train/val/test; double-check drops a name that became registered; stratum-too-small aborts; CSV hash stable; builder with all sources mocked (respx) and with one source unreachable.
**Done when:** AC-13.1 passes; a real snapshot exists; `falcon data stats` output is saved for the paper.
**Risks:** R1, R3, R4, R10 (§5).
**Covers:** AC-13.1.

---

> **Research-First Scope Decision (2026-12-14):** **P7–P12** (full Model B `B_REF` training/evaluation, calibration CLI commands, VS Code extension, and release hardening) are **deferred** by explicit user decision to prioritize delivering a leakage-checked dataset (`P6-T3..T5`), Model A baseline/ablation experiments, and reproducible paper artifacts (`research/`). Model A inference (`src/falcon/models/{features_a,experiment_a,services}.py`) and `falcon check` demo integration (`R5`) are complete; `P7` CLI packaging (`falcon train/models`), `P8` Model B, `P9`, `P10` CLI harness, `P11`, and `P12` remain deferred below.

## P7 — Model A (L) *(Deferred to post-paper productization; core R2 training/loader implemented)*
**Goal:** hallucination-likelihood classifier trained, calibrated, registered and servable.
**Depends on:** P6.

- [ ] **P7-T1** `features/name_features.py` (TRD §7.2) with `FeatureSpecA` fitted on the train split only (vocabulary, token log-frequencies, real-name feature means/stds for z-scores).
- [ ] **P7-T2** `training/train_a.py`: variants A0, A1, A2, A3 (A3 only with the embeddings extra); fixed seed; selection by validation PR-AUC, ties ⇒ simpler.
- [ ] **P7-T3** `training/calibrate.py`: isotonic if ≥ 1000 validation positives else sigmoid (A15); store `calibration.json`.
- [ ] **P7-T4** `models/artifacts.py` + `models/model_a.py`: write/read artifacts (`model.joblib`, `feature_spec.json`, `metrics.json`, `calibration.json`), checksums, `model_versions` row (inactive), loader checks (AC-05.2), `ModelAService.score` with explanation per TRD §7.4.
- [ ] **P7-T5** `falcon train a`, `falcon models list|activate` (A44).

**Tests:** feature extractor cases; vocabulary leakage test (validation/test names absent from the fitted vocabulary); training on a tiny hand-made fixture dataset is reproducible — two runs ⇒ identical `metrics.json` (AC-05.3); loader rejects tampered artifact, wrong ecosystem; score ∈ [0,1] with ≥ 1 evidence item (AC-05.1); explanation returns exactly 3 `A_FEAT_*` items.
**Done when:** a model trained on the real snapshot is registered (inactive) with metrics recorded; AC-05.1–05.3 pass.
**Covers:** AC-05.1–05.3.

---

## P8 — Model B (L)
**Goal:** ecosystem-anomaly scorer for resolving packages.
**Depends on:** P6 (B_REF data).

- [ ] **P8-T1** `features/graph.py`: `LocalGraph` from the DB tables; `name_similar_to` edges via rapidfuzz against top-N popular names (default 5000; exclude identical name, A43).
- [ ] **P8-T2** `features/ecosystem_features.py`: all features of TRD §8.2, nullable, risk transforms (A11), `missing_fraction`; exclude `dependents_count` from `feature_spec` while the provider returns `None` (A30).
- [ ] **P8-T3** `training/train_b.py`: Isolation Forest on B_REF `train`; median imputation and missing indicators fitted there; reference CDF; `popular_names.json`; artifacts and `model_versions` row.
- [ ] **P8-T4** `models/model_b.py`: scoring, evidence rules of APP_FLOW F4 step 7 (`tail_share ≤ 0.10`), `B_NO_DISTINGUISHING_SIGNALS`, `B_FEAT_MISSING_METADATA`.
- [ ] **P8-T5** `falcon train b`.
- [ ] **P8-T6** *(optional, only if a labelled set of adequate size exists, A23)* supervised logistic-regression variant `supervised_lr`.

**Tests:** features on hand-built packages (young, popular, similar-to-popular name, no repo link); risk-direction transform test (a very popular package is not scored as anomalous merely for being extreme); missing optional fields do not raise and are counted (AC-06.2); score ∈ [0,1] and ≥ 1 evidence item or the explicit "no signals" item (AC-06.1); binary-feature tail rule; reproducibility with fixed seed.
**Done when:** a Model B trained on the real reference sample is registered (inactive); AC-06.1, AC-06.2 pass.
**Risks:** R5, R7.
**Covers:** AC-06.1, AC-06.2.

---

## P9 — Real-model integration, thresholds, recheck (M)
**Goal:** the product works with trained models; monitoring closes the loop.
**Depends on:** P3, P4, P5, P7, P8.

- [ ] **P9-T1** Real `ModelAService`/`ModelBService` loaders replace the stubs in `run_check` (fakes stay test-only).
- [ ] **P9-T2** Threshold derivation in `falcon eval --propose-thresholds` (rule in TRD §9) → new `fusion_configs` row (`validation_derived`, inactive); manual activation.
- [ ] **P9-T3** `falcon monitor recheck` per APP_FLOW F8.2 (idempotent, crash recovery via BACKEND_SCHEMA §9.2, `ModelNotAvailable` handling).
- [ ] **P9-T4** `falcon models activate a|b|fusion <id>`; `/v1/health` reports the active ids.
- [ ] **P9-T5** Smoke test on the real stack: one known-existing package, one clearly non-existent name, per ecosystem, through `falcon check` and `falcon pip|npm install` (with `--installer-cmd` test hook) — record outputs in the commit message, not as claims.

**Tests:** recheck integration with `ReplayClient` data and a mocked registry that flips a name to `resolves`: status `registered`, Model B run, one `watchlist_alerts` row, second recheck changes nothing (AC-11.2); recheck with Model B missing leaves `registered` without alert and a later recheck completes it; activation transaction tests.
**Done when:** AC-11.2 passes; end-to-end `falcon check` works with real artifacts.
**Covers:** AC-11.2, AC-05.2 (live loader).

---

## P10 — Evaluation harness (L, never cut)
**Goal:** every claim in the paper is backed by a report file.
**Depends on:** P6, P7, P8 (P9-T2 for thresholds).

- [ ] **P10-T1** `evaluation/metrics.py`: PR-AUC, ROC-AUC, precision/recall/F1 at active thresholds, Brier, ECE + reliability curve data, per-ecosystem and per-source breakdowns.
- [ ] **P10-T2** `evaluation/ablations.py`: Model A baselines (prior, random, rule "hyphenated ≥ 2 tokens"), A0 vs A1 vs A2 (vs A3), feature-group ablations; Model B feature ablations (age-only, similarity-only, adoption-only, all); system ablation "existence only" vs "A only" vs "A + B + fusion" where labels exist.
- [ ] **P10-T3** Leave-one-LLM-out (A18): retrain per held-out `llm_source`, report held-out metrics.
- [ ] **P10-T4** False-positive rate on the N4 stress subset; Model B anomaly-rate (≥ `b_review`) on B_REF `test` vs N4; recall at `b_review` on `B_EVAL` (OSV) only when its size is stated and adequate (A23); watchlist-registered names as unlabelled case studies.
- [ ] **P10-T5** `evaluation/report.py`: `reports/<run_id>/{metrics.json, tables.md, curves/*.png, config.json}`; the test split is evaluated once for the selected model.
- [ ] **P10-T6** `evaluation/bench.py` / `falcon bench`: cold and warm latency p50/p95 over N checks (N configurable).

**Tests:** metric functions against hand-computed tiny examples; report files created with the expected keys (AC-14.1); baselines and the stress-subset FPR present in the report (AC-14.2); LOLO excludes the held-out source from training; test split untouched during selection (assert no test-row read before final eval).
**Done when:** AC-14.1, AC-14.2 pass on the real snapshot; `tables.md` regenerates from `metrics.json` alone.
**Covers:** AC-14.1, AC-14.2, NFR-01 (measurement), NFR-07.

---

## P11 — VS Code extension (M, SHOULD)
**Goal:** diagnostics in the editor. First candidate for cutting (PRD §7).
**Depends on:** P4.

- [ ] **P11-T1** Scaffold `extension/` (TypeScript), activation events, settings `falcon.apiUrl`, `falcon.timeoutMs` (TRD §11).
- [ ] **P11-T2** Dependency-name parsers for `requirements*.txt` and `package.json` per APP_FLOW F7 step 2, with unit tests.
- [ ] **P11-T3** Batch client (chunks of 50, timeout, stale-response guard), diagnostics mapping, hover evidence.
- [ ] **P11-T4** Commands `Falcon: Check selection`, `Falcon: Check file`; unreachable-API notification (once per session).
- [ ] **P11-T5** Extension tests against a mock API server.

**Done when:** AC-12.1 verified manually in the Extension Development Host against `falcon serve` (record the steps), parser tests pass.
**Covers:** AC-12.1.

---

## P12 — Hardening and freeze (S)
**Depends on:** P9, P10 (P11 if built).

- [ ] **P12-T1** Full gate run: `ruff`, `mypy`, `pytest -m "not live"`; one `pytest -m live` smoke run.
- [ ] **P12-T2** Reproducibility check: re-run `falcon train a` and `falcon train b` with the same seed/snapshot; compare `metrics.json` (AC-05.3).
- [ ] **P12-T3** Security review against TRD §14: no `shell=True`, bind address, no secrets in logs/DB, no package contents downloaded.
- [ ] **P12-T4** Write a limitations checklist (one line each) from PRD §10, TRD §7.5 and TRD §8.5 into `reports/<run_id>/limitations.md` for the paper. No other documentation files are created by this plan.
- [ ] **P12-T5** Tag the release; archive `reports/<run_id>/`, the active `model_versions` ids, the snapshot id and checksum.

**Done when:** the global definition of done (§4) is met.

---

## 3. Traceability

### 3.1 Requirements → phases
| FR | Phase(s) | FR | Phase(s) |
|---|---|---|---|
| FR-01 | P4 | FR-08 | P3 (render), P4 |
| FR-02 | P3, P4 | FR-09 | P1, P3, P4 |
| FR-03 | P2 | FR-10 | P4 |
| FR-04 | P2 | FR-11 | P5, P9 |
| FR-05 | P7, P9 | FR-12 | P11 |
| FR-06 | P8, P9 | FR-13 | P1, P6, P9 |
| FR-07 | P3, P9 | FR-14 | P10 |

NFR coverage: NFR-01 (P10-T6), NFR-02 (design; checked P12-T3), NFR-03 (design), NFR-04 (P2), NFR-05 (P2-T3), NFR-06 (P3-T1, P7/P8 evidence), NFR-07 (P1, P6, P7, P10), NFR-08 (P2, P8), NFR-09 (P2-T2, P12-T3), NFR-10 (P0, all).

### 3.2 Acceptance criteria → verifying phase
| AC | Phase | AC | Phase |
|---|---|---|---|
| AC-03.1–03.3 | P2 | AC-09.1 | P3 |
| AC-04.1–04.3 | P2 (+P1 for 04.3) | AC-09.2 | P4 |
| AC-05.1 | P3 (routing), P7 | AC-10.1 | P4 |
| AC-05.2 | P7, P9 | AC-11.1 | P5 |
| AC-05.3 | P7, P12 | AC-11.2 | P9 |
| AC-06.1 | P3 (routing), P8 | AC-12.1 | P11 |
| AC-06.2 | P8 | AC-13.1 | P6 |
| AC-07.1–07.3 | P3 (+P1 for 07.2) | AC-13.2 | P1 |
| AC-08.1–08.3 | P4 | AC-14.1–14.2 | P10 |

## 4. Global definition of done (MVP)
1. All MUST acceptance criteria in PRD §8 pass offline; AC-12.1 passes if P11 was built; otherwise the cut is recorded in `reports/<run_id>/limitations.md`.
2. `falcon pip install` / `falcon npm install` / `falcon check` work against real PyPI and npm with active real models and a validation-derived fusion config (or the A14 defaults, clearly reported as uncalibrated).
3. `reports/<run_id>/` exists for the final models with metrics, baselines, ablations, LOLO, N4 false-positive rate and latency; every number in the paper traces to those files.
4. No fake model, synthetic data row or unverified source exists in the shipped code or database.
5. Known limitations (PRD §10, TRD §7.5, §8.5) are written down for the paper.

## 5. Risks and mitigations
| ID | Risk | Mitigation / fallback |
|---|---|---|
| R1 | Too few self-collected positives for stable training/calibration (A21) | Collect over many days and several LLMs; report counts; sigmoid calibration below 1000 validation positives (A15); abort rule A45; state the limit in the paper. |
| R2 | Registry rate limits or response-format drift | Cache, token bucket, recorded fixtures, `live` smoke tests; adapters isolated per ecosystem. |
| R3 | Public name-list sources for N2/N3/N4 unavailable or unlicensed (A20, A33) | Verify at build time; fall back to N1 + whatever verified sources exist; report PyPI-only stress set if npm source is missing. |
| R4 | Label noise: name registered between extraction and freeze (A31) | Double-check at freeze; log dropped names; use them as Model B case studies. |
| R5 | Model B maintainer-history features depend on how many packages Falcon has stored (local graph coverage), so the value distribution can shift as the DB grows | Compute reference features and live features from the same DB policy; record the DB package count in `metrics.json`/`config_json`; retrain Model B when the DB grows materially; list as a limitation. |
| R6 | False positives on new legitimate packages | Measured on N4; thresholds high for B (A14); `REVIEW` prompts rather than hard blocks except `HIGH`. |
| R7 | Model B cannot be evaluated for maliciousness (removed packages, A23) | Report anomaly rates and case studies only; no malicious-detection accuracy claim without an adequate labelled set. |
| R8 | Schedule slip | Cut in the PRD §7 order: P11 → supervised Model B (P8-T6) → A3 embeddings → batch endpoint (CLI loops). Never cut P10. |
| R9 | No access to hosted LLM APIs or local models for probing | `OpenAICompatibleClient` supports local servers; document the models actually used; `ReplayClient` only for tests. |
| R10 | Request-only hallucination list never arrives (A21) | MVP does not depend on it; primary positives are own probes. |
