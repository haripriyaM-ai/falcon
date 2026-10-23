# PRD — Falcon

> **Project:** Falcon: A Predictive Framework for Detecting Hallucinated Software Dependencies in LLM-Assisted Code Generation
> **Status (2026-10-22):** design and literature review complete. **No component is implemented or validated.** Everything below is a specification, not a result.
> **Companion files:** `TRD.md` (how), `APP_FLOW.md` (flows), `IMPLEMENTATION_PLAN.md` (order of work), `BACKEND_SCHEMA.md` (data).
> **Conventions:** `FR-xx`, `NFR-xx`, `AC-xx.y`, `FF-xx` and `A#` are stable cross-reference IDs. `ASSUMPTION (A#)` marks a default chosen where the project materials were silent; the full register is in `TRD.md` §15. Priorities: **MUST** (MVP), **SHOULD** (MVP if time allows), **FUTURE** (out of MVP).

---

## 1. Problem

1. LLM code-generation tools sometimes recommend package identifiers that do not exist on the target registry (**package hallucination**). Evidence base: Spracklen et al. (USENIX Security 2025) evaluated 16 LLMs over 576,000 code samples and reported average hallucination rates of 5.2% (commercial) and 21.7% (open-source), 205,474 unique hallucinated names, and 43% of hallucinated names recurring across independent queries [Ref 1 in the report].
2. Recurring hallucinated names can be registered by an attacker on PyPI or npm and filled with malicious content, an attack pattern called **slopsquatting** in recent security writing. Krishna et al. 2025 [Ref 2] analyse package hallucination and possible attacks, but their abstract does not use the term; **do not attribute the term or its definition to [Ref 2]** until the originating source is verified (A22).
3. Existing work either *measures* hallucination without a deployable detector [1], [2], or detects malicious packages that are *already published* using metadata, static analysis or behaviour sequences [MalGuard, AMALFI, Cerebro — Refs 3–5]. A non-existent name has no package content to scan; a freshly registered name has little ecosystem history.
4. **Gap addressed:** no reviewed work combines (a) a predictive, name-level hallucination assessment for non-resolving identifiers with (b) an ecosystem-level anomaly assessment for resolving packages, delivered at the developer's point of installation.
5. **Conceptual boundary:** *hallucinated ≠ malicious*. Hallucination likelihood and ecosystem anomaly are complementary evidence, never ground truth.

## 2. Goal and non-goals

**Goal.** A developer-side tool that evaluates a candidate package identifier (PyPI or npm) before installation and returns a tiered, evidence-annotated verdict, plus a separate monitoring process that tracks recurring hallucinated names.

**Non-goals.** Proving that Falcon prevents attacks, outperforming existing systems, or covering supply-chain threats beyond hallucination-driven slopsquatting. No accuracy figure is claimed anywhere until measured (FR-14).

## 3. Users

| ID | User | Need |
|---|---|---|
| U1 | **Developer** (primary) using an AI assistant | Know, before `pip install` / `npm install`, whether a suggested name is likely hallucinated or suspicious, and why. |
| U2 | **Researcher** (the project team) | Reproducible datasets, models, metrics, ablations for the research paper. |
| U3 | Team lead / CI owner | FUTURE (FF-03). Not designed for in MVP. |

## 4. Scope

**In scope:** PyPI and npm; hallucination-driven slopsquatting; candidate identifiers (not package contents); CLI wrapper; local API; VS Code extension (MVP-lite); proactive monitoring; evaluation harness.

**Out of scope:** see §9 Exclusions.

## 5. Functional requirements

| ID | Requirement | Priority | Detail |
|---|---|---|---|
| FR-01 | **CLI install interception.** `falcon pip install …` and `falcon npm install …` extract candidate identifiers, check them, and only then delegate to the real installer. | MUST | TRD §6.7, APP_FLOW F1 |
| FR-02 | **Single and batch check.** `falcon check <id> --ecosystem …` and `POST /v1/check[/batch]` return a verdict for one or many identifiers. | MUST | TRD §5, APP_FLOW F2 |
| FR-03 | **Identifier normalisation and validation** per ecosystem. | MUST | TRD §6.1 |
| FR-04 | **Registry verification** against live PyPI/npm: `resolves` / `not_found` / `unavailable`, with metadata retrieval and caching. | MUST | TRD §6.2 |
| FR-05 | **Model A** — hallucination-likelihood score P(H\|x) for non-resolving identifiers. | MUST | TRD §7, APP_FLOW F3 |
| FR-06 | **Model B** — ecosystem anomaly score A(p\|G) for resolving packages (package/maintainer/dependency/adoption signals). | MUST | TRD §8, APP_FLOW F4 |
| FR-07 | **Risk fusion** into a tiered verdict (`LOW` / `REVIEW` / `HIGH`) with evidence and explanation. | MUST | TRD §9, APP_FLOW F5 |
| FR-08 | **Developer alert** in CLI (and IDE) with explanation, decision prompt, and override handling. | MUST | APP_FLOW F6 |
| FR-09 | **Evidence retention and feedback logging** for every verdict (supports error analysis and recalibration). | MUST | BACKEND_SCHEMA §3 |
| FR-10 | **Local API service** (FastAPI) wrapping the same pipeline used by the CLI. | MUST | TRD §5.1 |
| FR-11 | **Proactive monitoring.** Probe LLMs with a controlled prompt set, extract install-command identifiers, keep a watchlist of recurring non-resolving names, detect later registration, route to Model B, raise an alert. | MUST (manual/OS-scheduled run) | TRD §10, APP_FLOW F8 |
| FR-12 | **VS Code extension (MVP-lite):** diagnostics on `requirements.txt` / `package.json` and a "check selection" command. | SHOULD | TRD §11, APP_FLOW F7 |
| FR-13 | **Dataset building, versioning and model registry** (snapshots, splits, model versions, one active model per type). | MUST | TRD §12, BACKEND_SCHEMA §2 |
| FR-14 | **Evaluation harness** producing metrics, baselines and ablations on held-out data. | MUST | TRD §13 |

### Future enhancements (not MVP)

| ID | Enhancement |
|---|---|
| FF-01 | GNN-based Model B (GraphSAGE/GCN via PyTorch Geometric) once graph size and labels justify it. |
| FF-02 | Additional ecosystems (Cargo, Go, Maven, NuGet). Architecture must allow it (NFR-05). |
| FF-03 | Pre-commit / CI integration and team-level reporting. |
| FF-04 | Live interception of AI completions inside the IDE (feasibility not established). |
| FF-05 | Import-name → distribution-name mapping so monitoring can also use `import` statements. |
| FF-06 | Watchlist influencing the real-time tier (MVP attaches it as non-scoring evidence only). |
| FF-07 | Red-team evaluation against evasive names (hallucination-shaped but legitimate, and vice versa). |
| FF-08 | Embedding-based Model A variants beyond the baseline comparison in TRD §7. |

## 6. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-01 | **Latency.** Warm-cache check must not disrupt the workflow. Target p95 ≤ 500 ms warm, ≤ 3 s cold, measured not assumed (A16). |
| NFR-02 | **Local-first.** Core verification and classification run on the developer's machine; no source code leaves it. Only package identifiers go to the public registries. |
| NFR-03 | **Model-agnostic.** Operates on the identifier, not on which AI assistant produced it. |
| NFR-04 | **Caching.** Registry queries cached to respect public API rate limits (A5). |
| NFR-05 | **Extensibility.** Ecosystems are pluggable adapters behind one interface. |
| NFR-06 | **Interpretability.** Every non-LOW verdict states which evidence (non-resolution, hallucination score, anomaly signals) caused it. |
| NFR-07 | **Temporal versioning and reproducibility.** Datasets, models and fusion configs are versioned; training is seed-controlled; splits are leakage-checked. |
| NFR-08 | **Graceful degradation.** Missing registry data or optional signals never count as proof of maliciousness. |
| NFR-09 | **Security.** API bound to localhost; no `shell=True`; Falcon never downloads or executes package contents; secrets only via environment. |
| NFR-10 | **Testability.** All unit/integration tests run offline using recorded fixtures; live-network tests are opt-in. |

## 7. MVP definition

**MVP = all MUST items:** FR-01 to FR-11, FR-13, FR-14 with Model A (classical features + baseline classifier), Model B v1 (graph-derived features + Isolation Forest; supervised variant optional), rule-based fusion, SQLite storage.

**MVP-if-time (SHOULD):** FR-12 VS Code extension.

**Cut order if schedule slips:** FR-12 → supervised Model B → embedding variant of Model A → batch endpoint (CLI loops instead). Never cut FR-14: without evaluation there is no research contribution.

## 8. Acceptance criteria

| ID | Criterion (all verifiable offline unless marked *live*) |
|---|---|
| AC-03.1 | PyPI names are normalised per PEP 503 (`Foo_Bar.baz` → `foo-bar-baz`). |
| AC-03.2 | npm names are lower-cased and scoped names (`@scope/pkg`) are accepted. |
| AC-03.3 | Empty, over-length (> 214 chars), whitespace-containing, URL, path-like or non-scope-slash identifiers raise `INVALID_IDENTIFIER` and trigger **no** network call. |
| AC-04.1 | Registry adapter maps HTTP 200 → `resolves` (+metadata), 404 → `not_found`, timeout/5xx/network error (after retries) → `unavailable`. |
| AC-04.2 | A second identical check inside the TTL performs zero HTTP requests. |
| AC-04.3 | `unavailable` results are never written to the cache. |
| AC-05.1 | For a `not_found` identifier, only Model A runs; output score ∈ [0,1] with ≥ 1 evidence item. |
| AC-05.2 | Model A artifact loads from `model_versions`, exposes its `feature_spec`, and refuses inputs from an unsupported ecosystem. |
| AC-05.3 | Re-running training with the same seed and dataset snapshot reproduces identical `metrics.json`. |
| AC-06.1 | For a `resolves` identifier, only Model B runs; output score ∈ [0,1] with ≥ 1 evidence item or an explicit "no distinguishing signals" item. |
| AC-06.2 | Model B handles null optional features (downloads, dependents, maintainer history) without error and reports the missing fraction. |
| AC-07.1 | Fusion output matches the decision table in `TRD.md` §9 for every row (table-driven unit test). |
| AC-07.2 | A verdict with `category = INSUFFICIENT_EVIDENCE` is always `REVIEW`; registry `unavailable` never yields `HIGH`. |
| AC-07.3 | Every verdict persists evidence JSON, `model_version_id` and `fusion_config_id`. |
| AC-08.1 | `HIGH` blocks installation unless `--force`; `REVIEW` prompts (default No); `LOW` proceeds (A12). |
| AC-08.2 | A `not_found` identifier never invokes the underlying installer. |
| AC-08.3 | Underlying installer's exit code is propagated when installation proceeds. |
| AC-09.1 | Every pipeline run writes one `check_requests` row and, unless it ended as `invalid` (validation) or `error` (e.g. model not available), one `verdicts` row. |
| AC-09.2 | `POST /v1/feedback` stores the user's action linked to the verdict. |
| AC-10.1 | API binds to `127.0.0.1` by default; OpenAPI schema matches `TRD.md` §5.1. |
| AC-11.1 | `falcon monitor run` stores `probe_runs` and `probe_observations`; identifiers not found in ≥ K distinct runs enter `watchlist` (K per A13). |
| AC-11.2 | `falcon monitor recheck` detects a newly registered watchlisted name, sets status `registered`, runs Model B, and writes a `watchlist_alerts` row. Re-running is idempotent. |
| AC-12.1 | *(SHOULD)* Opening a `requirements.txt` or `package.json` shows Warning/Error diagnostics for `REVIEW`/`HIGH` entries within the configured timeout. |
| AC-13.1 | Building a dataset creates a `dataset_snapshots` row with row count and SHA-256 checksum; the same name never appears in two splits. |
| AC-13.2 | At most one active model per type and one active fusion config (DB constraint). |
| AC-14.1 | `falcon eval` writes metrics, per-subgroup breakdown, and ablation tables for the held-out test split under `reports/<run_id>/`. |
| AC-14.2 | Evaluation includes the baselines and ablations listed in `TRD.md` §13 and reports false-positive rate on a "recently published legitimate packages" subset. |

## 9. Exclusions

- Private/internal registries, maintainer-account takeover, compromised build infrastructure, malicious transitive dependencies unrelated to hallucination, dependency confusion on private registries.
- Ecosystems other than PyPI and npm.
- Scanning, downloading, unpacking, or executing package source/binaries (Model B uses registry metadata only).
- Registering or publishing packages on any registry (Falcon is strictly read-only against registries).
- Training or fine-tuning code-generation LLMs.
- Web application/dashboard as a product surface (the interface is CLI, local API, VS Code extension).
- Synthetic data in training or evaluation. The primary positive class is our own probe outputs (real LLM outputs, FR-11); negatives come from the real registries (TRD §12). The Spracklen et al. hallucinated-name list is **not public** (request-only for verified researchers) and is therefore never a dependency (A21).
- Claims of attack prevention or superiority over existing tools without measured evidence.

## 10. Known limitations to track (mitigations in TRD)

False positives on new legitimate packages; concept drift as LLMs change; adversarial evasion of name patterns; label noise (a name "hallucinated" at collection time may be registered later); PyPI maintainer/adoption signals are weaker than npm's; registry API rate limits; **positive-class data must be self-collected** because the largest published hallucination corpus is request-only (A21); Model A is trained against real package names, so it estimates resemblance to hallucinated names, not "would a human have published this" (TRD §7.5).

## 11. Research deliverables (supported by this product)

Dataset snapshots, trained Model A/B versions, calibration report, baseline-vs-ablation tables, latency measurements, and an honest limitations section. No numeric target is fixed in advance; targets are set after baseline measurement.
