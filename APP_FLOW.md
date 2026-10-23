# APP_FLOW — Falcon

> **Read first:** `PRD.md` (IDs), `TRD.md` (contracts). Tables referenced here are defined in `BACKEND_SCHEMA.md`; step order of the build is in `IMPLEMENTATION_PLAN.md`.
> **Status:** specification only. Terminal output and numbers below are **illustrative**, not results.
> **Rule:** this file describes *sequence and branching*. Contracts (types, endpoints, thresholds) are not repeated; they are linked as `TRD §x`. If a step here conflicts with `TRD.md`, `TRD.md` wins.

---

## 1. User journeys

### 1.1 Developer (U1) — main journey
| Stage | What happens | Flow |
|---|---|---|
| 1. Suggestion | An AI assistant suggests a package; the developer copies the install command. | – (outside Falcon) |
| 2. Interception | Developer runs `falcon pip install <name>` / `falcon npm install <name>` instead of the plain installer (or runs `falcon check`, or opens a dependency file in VS Code). | F1, F2, F7 |
| 3. Verification | Falcon normalises the name, asks the registry whether it exists. | F2 |
| 4. Assessment | Non-existent name → Model A. Existing package → Model B. Registry unreachable → no model. | F3, F4 |
| 5. Verdict | Fusion converts the model output into `LOW` / `REVIEW` / `HIGH` with evidence. | F5 |
| 6. Alert and decision | Falcon shows the verdict; developer proceeds, cancels or overrides. The installer runs only if policy allows. | F6, F1 |
| 7. Feedback | The action (and optional "false positive" / "confirmed risk") is stored for later analysis. | F6 |

### 1.2 Researcher (U2) — journey
`collect probe data (F8) → build dataset (F9) → train Model A and B (F9) → evaluate (F9) → derive thresholds and activate (F9) → use the tool (F1–F7)`.

### 1.3 Flow index
| ID | Flow | Requirement |
|---|---|---|
| F1 | CLI install interception | FR-01, FR-08 |
| F2 | Package verification pipeline (`run_check`), single and batch | FR-02, FR-03, FR-04, FR-09, FR-10 |
| F3 | Model A path (non-resolving identifier) | FR-05 |
| F4 | Model B path (resolving package) | FR-06 |
| F5 | Risk fusion | FR-07 |
| F6 | Developer alert and feedback | FR-08, FR-09 |
| F7 | VS Code diagnostics (SHOULD) | FR-12 |
| F8 | Proactive monitoring (run, watchlist, recheck) | FR-11 |
| F9 | Research pipeline (data → models → evaluation → activation) | FR-13, FR-14 |

---

## 2. State model

### 2.1 One check
```
 candidate ─► [valid?] ──no──► INVALID (check_requests.status='invalid'; no verdict)
                 │yes
                 ▼
          registry lookup ──► resolves | not_found | unavailable
                 │
   not_found ────┤──── resolves ────┤──── unavailable
      ▼                 ▼                    │
   Model A           Model B                 │ (no model)
      └────────┬────────┘                    │
               ▼                             ▼
            fusion  ◄────────────────────────┘
               ▼
       Verdict (tier, category) ──► persisted ──► alert ──► feedback
 model missing on the needed branch ──► ERROR (check_requests.status='error'; no verdict; never LOW)
```

### 2.2 Watchlist entry (F8)
```
 (not listed) ──[not_found in ≥ K distinct runs, latest still not_found]──► watching
 watching ──[recheck: resolves]──► registered ──[Model B verdict + alert written]──► (terminal)
 watching ──[falcon monitor status --dismiss ID]──► dismissed (terminal)
 registered without alert (Model B missing / crash) ──[next recheck]──► alert written
```

### 2.3 Model / config lifecycle (F9)
`trained (is_active=0) ──[falcon models activate]──► active`; activating a second model of the same type deactivates the first atomically (BACKEND_SCHEMA §2.4).

---

## F1. CLI install interception (FR-01, FR-08)

**Trigger:** `falcon pip install <args…>` or `falcon npm install <args…>`.
**Preconditions:** DB migrated; an active `fusion_configs` row exists. Active Model A/B are needed only if a candidate takes that branch (F2).
**Contract:** TRD §5.2, §6.7. Policy: A12, A27, A28, A40.

**Steps**
1. **Subcommand check.** Only `install` (npm also `i`, `add`) is accepted. Anything else → usage error, exit 2, installer not run.
2. **Parse candidates** (TRD §6.7 step 1).
   - Checkable: plain specs; pip `-r FILE` entries; npm `name`, `name@range`, `@scope/name@range`.
   - Unchecked: `-e`, `git+…`, URLs, local paths, tarballs, `npm:` aliases → listed in output as `SKIPPED_UNSUPPORTED_SPEC`; still forwarded to the installer unchanged.
   - Bare `npm install` (no specs) or no checkable candidate at all → print notice `PASSTHROUGH_NO_CANDIDATES`, run installer unchanged, exit with installer's code. (Future: FF-03.)
   - De-duplicate candidates by normalised name.
3. **Check each candidate** via `run_check(source=CLI)` in-process (F2). Collect `Verdict` or error per candidate.
4. **Apply the decision table** (below). First matching rule wins.
5. **Render** the verdicts (F6) before any prompt.
6. **Run installer** only when the decision is PROCEED: argument list, no shell (TRD §14); stdout/stderr passed through; exit code propagated (AC-08.3).
7. **Record feedback** (F6.3).

**Decision table (evaluate top to bottom; `--force` ⊇ `--yes`; `--json` implies non-interactive, A40)**

| # | Condition over all candidates | Interactive TTY | Non-interactive (no TTY or `--json`) | Exit |
|---|---|---|---|---|
| 1 | any candidate invalid (`InvalidIdentifier`) | print error, **block** | block | 2 |
| 2 | any `resolution = not_found` (any tier, any flags) | **block**; installer never invoked, `--force` has no effect (AC-08.2) | block | 20 |
| 3 | any pipeline error (`ModelNotAvailable`, `InternalError`) and `cli.fail_mode = review` (default, A28) | treat the candidate as REVIEW and show the error text; continue to rule 5/6 | treat as REVIEW | – |
| 4 | any `HIGH` (resolving anomalous package) | **block** unless `--force` | block unless `--force` | 20 |
| 5 | any `REVIEW` (incl. `INSUFFICIENT_EVIDENCE`, rule 3 cases) | prompt `Proceed with installation? [y/N]` (default No); `y` → PROCEED; otherwise **cancel** | block unless `--yes` or `--force` | 21 declined · 20 blocked |
| 6 | all `LOW` and all `resolves` | PROCEED | PROCEED | installer's code |

Notes
- A single prompt covers all REVIEW candidates of the command (they are all listed first).
- After rule 4 passes via `--force`, remaining REVIEW candidates do not prompt.
- With `cli.fail_mode` other than `review`, rule 3 is not defined in the MVP (config key accepts only `review`).
- Exit 30 is used only when the failure occurs **before** a decision is possible (e.g. DB unreadable, migration missing) after printing the cause; the installer is not run.

**Branches and errors**
| Situation | Behaviour |
|---|---|
| Registry unavailable for a candidate | Verdict `REVIEW/INSUFFICIENT_EVIDENCE` (F2, F5) → rule 5. |
| Installer binary not found | message, exit 30, no feedback recorded. |
| Installer exits non-zero | its code is propagated; **no** `installed`/`overridden` feedback is written (A41). |
| Ctrl-C at the prompt | treated as decline: `cancelled`, exit 21. |

**Illustrative output (blocked)**
```
$ falcon pip install fast_date_utils
✖ HIGH  fast-date-utils (pypi)  LIKELY_HALLUCINATED
  • No package named 'fast-date-utils' on PyPI.
  • Hallucination-likelihood score 0.91 (dataset-calibrated).
  • Name tokens are unusually generic compared with real package names.
Blocked: the name does not exist, so nothing was installed.   [exit 20]
```

**Writes:** `check_requests`, `verdicts`, `registry_cache`, `packages` (+graph tables) per candidate; `feedback` per F6.3.
**Acceptance:** AC-08.1, AC-08.2, AC-08.3, AC-09.1.

---

## F2. Package verification pipeline (FR-02, FR-03, FR-04, FR-09, FR-10)

**Entry points (all call `run_check`, TRD §6.5):** `falcon check <id> -e <eco>` (never installs; exit 0 LOW · 10 REVIEW · 20 HIGH · 2 invalid · 30 error), `POST /v1/check`, `POST /v1/check/batch`, F1, F7, and (recheck only) F8.

**Steps (single check)**
1. **Receive** `{identifier, ecosystem, source, version_spec?}`. Unknown ecosystem → `UnsupportedEcosystem`.
2. **Validate + normalise** (TRD §6.1, AC-03.1–03.3). Failure → write `check_requests(status='invalid', error_code)`, return error (API 422 / CLI exit 2). **No network call has happened.**
3. **Cache read** (`registry_cache`, BACKEND_SCHEMA §9.7). Hit → build `RegistryResult(from_cache=True)` (metadata from `packages`); go to step 6. `--no-cache`/`bypass_cache` skips this step.
4. **Live lookup** (TRD §6.2): rate-limited, 3 s timeout, 2 retries. 
   | Outcome | `Resolution` | Persist |
   |---|---|---|
   | HTTP 200 | `resolves` | upsert `packages`, `maintainers`, `package_maintainers`, `package_dependencies`; insert `registry_cache` (TTL 24 h) |
   | HTTP 404 | `not_found` | insert `registry_cache` (TTL 1 h) |
   | timeout / 5xx / 429 after retries / network error | `unavailable` | **nothing cached** (AC-04.3); error text kept in evidence (`REGISTRY_UNAVAILABLE`) |
   | HTTP 200 but npm document over the 20 MB cap | `resolves` with `payload_truncated=true` (affected metadata fields NULL) | as for `resolves` |
5. **Optional enrichment** (downloads) only on `resolves`; failure ⇒ field stays NULL, no change of resolution.
6. **Watchlist lookup** (BACKEND_SCHEMA §9.5), read-only; an error here is ignored (TRD §6.5 step 3).
7. **Branch**
   - `not_found` → F3 (Model A).
   - `resolves` → F4 (Model B).
   - `unavailable` → no model.
   - Required model not active → `ModelNotAvailable`: write `check_requests(status='error', error_code='MODEL_NOT_AVAILABLE')`, return 503 / (CLI: F1 rule 3, `falcon check`: exit 30). Never substitute LOW.
8. **Fuse** (F5).
9. **Persist** `check_requests(status='ok', latency_ms, from_cache)` + `verdicts`. DB failure → log, return verdict with `persisted=false`.
10. **Return** `CheckResponse` (TRD §5.1). Overall timeout 8 s; exceeded → `InternalError` (`status='error'`, `INTERNAL_ERROR`).

**Batch (`POST /v1/check/batch`, ≤ 50 items)**
1. Reject > 50 or malformed body → 422 `INVALID_REQUEST`; nothing persisted.
2. Generate one `batch_id`; de-duplicate by `(ecosystem, normalized)`: each distinct candidate runs once and every duplicate item receives the same result.
3. Run items on a thread pool (max 8) sharing the registry rate limiter.
4. Item-level failures return an `ErrorItem` at the same index (`{index, error:{code,message}}`); the call still returns 200. Order of `results` equals request order.

**Branch/error table**
| Situation | Result |
|---|---|
| Empty / URL / path / over-length / whitespace name | `INVALID_IDENTIFIER`, 422 / exit 2, **zero** HTTP requests |
| Ecosystem not `pypi`/`npm` | `UNSUPPORTED_ECOSYSTEM`, 422 / exit 2 |
| Registry slow or down | 200 with `REVIEW/INSUFFICIENT_EVIDENCE` (AC-07.2) |
| Active model missing for needed branch | 503 `MODEL_NOT_AVAILABLE` |
| Unexpected exception | 500 `INTERNAL_ERROR`; `check_requests.status='error'` |
| Second identical check within TTL | zero HTTP requests (AC-04.2), `from_cache=true` |

**Acceptance:** AC-03.1–03.3, AC-04.1–04.3, AC-09.1, AC-10.1.

---

## F3. Model A path — non-resolving identifier (FR-05)

**Trigger:** F2 step 7 with `resolution = not_found`. **Contract:** TRD §7.

1. **Load** the active `model_versions` row of type `A` (once per process, cached in memory; a new activation takes effect after restart). Verify `artifact_sha256`, `feature_spec_sha256`, and that the request ecosystem ∈ `ecosystems_json`; any failure → `ModelNotAvailable` (AC-05.2).
2. **Extract features** (`extract_name_features`, TRD §7.2) using only `feature_spec.json` (training-split vocabulary; unseen tokens counted, not dropped).
3. **Build the input vector** for the stored variant (A0–A3): structural + token statistics (+ char n-gram TF-IDF) (+ embedding for A3).
4. **Predict** probability, then apply the stored calibrator (isotonic or sigmoid, `calibration.json`) → `score` ∈ [0,1] ("dataset-calibrated", TRD §7.5).
5. **Explain** (A19): compute z-score of each feature against the real-name training distribution; take the top 3 by |z|; emit `A_FEAT_<NAME>` with the signed z-score and a message stating the direction (BACKEND_SCHEMA §6.2).
6. **Return** `ModelOutput(model="A", score, evidence=[A_SCORE, A_FEAT_… ×3], missing_fraction=0, model_version_id, features)`.

Registry evidence (`REGISTRY_NOT_FOUND`, `NORMALIZED_CHANGED`) is added by the pipeline before the model evidence.

**Errors:** unsupported ecosystem, checksum mismatch, missing artifact ⇒ `ModelNotAvailable`. Embedding extra not installed while the active variant is A3 ⇒ `ModelNotAvailable` with a message naming the extra.
**Guarantee:** Model B is not run for this request (TRD §1 invariant 1). **Acceptance:** AC-05.1, AC-05.2.

---

## F4. Model B path — resolving package (FR-06)

**Trigger:** F2 step 7 with `resolution = resolves`. **Contract:** TRD §8.

1. **Load** active Model B (same rules as F3 step 1). Load `popular_names.json` and `reference_cdf.json`.
2. **Assemble the local graph** from the DB (`packages`, `maintainers`, `package_maintainers`, `package_dependencies`; TRD §8.2). Maintainer history uses BACKEND_SCHEMA §9.6. Limitation: it only counts packages Falcon has already stored (IMPLEMENTATION_PLAN risk R5).
3. **Compute features** (`extract_ecosystem_features`). Rules:
   - Missing inputs stay `None`; they are never defaulted to "bad" values (NFR-08, AC-06.2).
   - `max_name_similarity_to_popular`: rapidfuzz against `popular_names.json`, **excluding an identical name** (A43); the closest name is reported.
   - `dependents_count` is excluded from `feature_spec` while the provider returns `None` for every package (A30).
4. **Missing fraction** = (# `None` features that are in `feature_spec`) / (# features in `feature_spec`).
5. **Transform** each feature to its risk direction (A11); impute medians and add missing indicators as stored in `feature_spec.json`.
6. **Score:** Isolation Forest raw anomaly score → empirical CDF on the reference sample → `score` ∈ [0,1].
7. **Explain** (A19): for each mapped feature compute `tail_share` = share of the reference sample whose risk value is ≥ the candidate's. Emit the mapped `B_FEAT_*` item when `tail_share ≤ 0.10`, with `value = 1 − tail_share` (for `SIMILAR_TO_POPULAR`: `{name, similarity}`). Mapping in BACKEND_SCHEMA §6.2. If `missing_fraction > 0` add `B_FEAT_MISSING_METADATA`. If no `B_FEAT_*` fired, emit `B_NO_DISTINGUISHING_SIGNALS`.
8. **Return** `ModelOutput(model="B", score, evidence=[B_SCORE, …], missing_fraction, model_version_id, features)`.

Registry evidence (`REGISTRY_RESOLVES`) is added by the pipeline first.

**Errors:** artifact problems ⇒ `ModelNotAvailable`; any individual feature failure ⇒ that feature `None` (logged), never an exception.
**Guarantee:** Model A is not run for this request. Output means *atypical*, not *malicious* (TRD §8.5). **Acceptance:** AC-06.1, AC-06.2.

---

## F5. Risk fusion (FR-07)

**Trigger:** F2 step 8. **Contract:** TRD §9 (decision table — not repeated here). Pure function `fuse(resolution, a, b, cfg, watch)`; no I/O.

1. Load the active `fusion_configs` row (cached per process; id stored in the verdict).
2. Evaluate the TRD §9 table top to bottom; first match wins.
3. Set `verdict.score` (`a.score` / `b.score` / null), `category`, `tier`.
4. Assemble `evidence`: registry item(s) → `NORMALIZED_CHANGED` → model items → watchlist items. If `watch` is present append `WATCHLISTED_NAME` (+ `WATCHLIST_NAME_REGISTERED`); tier unchanged (FF-06); set `watchlisted=true`.
5. Build `explanation` from the template of the category (F6.1) plus the top evidence messages. No LLM is used.

**Worked cases (defaults A14: `a_review 0.5, a_high 0.8, b_review 0.95, b_high 0.99, max_missing 0.5`; each is a required unit test, AC-07.1/07.2)**
| # | Input | Expected tier / category | TRD §9 row |
|---|---|---|---|
| T1 | `unavailable` | REVIEW / INSUFFICIENT_EVIDENCE, score null | 1 |
| T2 | `resolves`, B=0.995, missing_fraction=0.6 | REVIEW / INSUFFICIENT_EVIDENCE (row 2 precedes row 6) | 2 |
| T3 | `not_found`, A=0.80 | HIGH / LIKELY_HALLUCINATED (boundary ≥) | 3 |
| T4 | `not_found`, A=0.79 | REVIEW / POSSIBLY_HALLUCINATED | 4 |
| T5 | `not_found`, A=0.50 | REVIEW / POSSIBLY_HALLUCINATED (boundary ≥) | 4 |
| T6 | `not_found`, A=0.49 | LOW / NOT_FOUND_LOW_SIGNAL | 5 |
| T7 | `resolves`, B=0.99, missing 0.1 | HIGH / ANOMALOUS_RESOLVING_PACKAGE | 6 |
| T8 | `resolves`, B=0.95, missing 0.1 | REVIEW / SUSPICIOUS_RESOLVING_PACKAGE | 7 |
| T9 | `resolves`, B=0.94, missing 0.1 | LOW / NO_ANOMALY_SIGNALS | 8 |
| T10 | `not_found`, A=0.30, watch present | LOW / NOT_FOUND_LOW_SIGNAL + `WATCHLISTED_NAME`; CLI still blocks (F1 rule 2) | 5 |
| T11 | `resolves`, B=0.40, missing 0.5 | LOW / NO_ANOMALY_SIGNALS (`> 0.5` is false at exactly 0.5) | 8 |

**Acceptance:** AC-07.1, AC-07.2, AC-07.3.

---

## F6. Developer alert and feedback (FR-08, FR-09)

### F6.1 Explanation templates (fixed text; `{…}` are substituted)
| Category | Template |
|---|---|
| `LIKELY_HALLUCINATED` | `'{name}' does not exist on {eco} and strongly resembles package names that LLMs have hallucinated (score {score:.2f}, dataset-calibrated). Verify the name in the library's official documentation before doing anything else.` |
| `POSSIBLY_HALLUCINATED` | `'{name}' does not exist on {eco}. Its name partly resembles hallucinated names (score {score:.2f}, dataset-calibrated).` |
| `NOT_FOUND_LOW_SIGNAL` | `'{name}' does not exist on {eco}. Its name shows little resemblance to hallucinated names (score {score:.2f}); it may be a typo.` |
| `INSUFFICIENT_EVIDENCE` | `Falcon could not gather enough evidence for '{name}' ({reason}). This is not a finding of risk.` |
| `ANOMALOUS_RESOLVING_PACKAGE` | `'{name}' exists on {eco} but is highly atypical compared with the reference sample (percentile {score:.3f}): {top_evidence}. Atypical does not mean malicious.` |
| `SUSPICIOUS_RESOLVING_PACKAGE` | `'{name}' exists on {eco} and is somewhat atypical compared with the reference sample (percentile {score:.3f}): {top_evidence}.` |
| `NO_ANOMALY_SIGNALS` | `'{name}' exists on {eco} and shows no distinguishing anomaly signals relative to the reference sample. This is not a safety guarantee.` |

`{reason}` ∈ {`registry unreachable`, `too much metadata missing (fraction {missing_fraction:.2f})`}. `{top_evidence}` = messages of up to 2 strongest `B_FEAT_*` items.

### F6.2 Rendering rules
1. One block per candidate, ordered `HIGH`, `REVIEW`, `LOW`; marker `✖ HIGH`, `▲ REVIEW`, `✔ LOW`; colour only when stdout is a TTY and `NO_COLOR` is unset.
2. Show the explanation and up to 5 evidence messages; full evidence via `falcon check --json` or the API.
3. Show `from cache` and the model version id in verbose mode (`-v`).
4. IDE rendering: F7.

### F6.3 Decisions → feedback rows
Written by the CLI wrapper to `feedback` (source `cli`) per candidate (A41):
| Outcome | Action |
|---|---|
| PROCEED, candidate was `LOW`, installer exit 0 | `installed` |
| PROCEED, candidate was `REVIEW`/`HIGH` (prompt `y`, `--yes`, `--force`), installer exit 0 | `overridden` |
| Declined at prompt, Ctrl-C, or blocked by policy (exit 20/21) | `cancelled` |
| Installer failed (non-zero) | no row |

Later, a developer can store a judgement via `POST /v1/feedback {verdict_id, action: false_positive | confirmed_risk, note?}` (source `api`; AC-09.2). Unknown `verdict_id` → 404 `NOT_FOUND` (error body per TRD §5.1). Feedback is append-only and never changes a stored verdict or the active thresholds.

**Acceptance:** AC-08.1, AC-09.2, NFR-06.

---

## F7. VS Code diagnostics (SHOULD, FR-12)

**Trigger:** workspace contains `requirements*.txt` or `package.json` (extension activation, TRD §11). **Requires** `falcon serve` running.

1. **Open / save** a matching file → debounce 1 s.
2. **Extract names only:**
   - `requirements*.txt`: skip blank/comment lines, `-r`, `-e`, `--` options, URLs, paths; strip extras, version specifiers and markers.
   - `package.json`: keys of `dependencies`, `devDependencies`, `optionalDependencies`, `peerDependencies`; skip values that are `file:`, `git…`, URL, `workspace:` or `npm:` aliases.
   - Record each name's line/column range for the diagnostic.
3. **Request:** `POST /v1/check/batch` with `source:"ide"`; split into chunks of 50. Timeout `falcon.timeoutMs` (default 5000).
4. **Map results** to `DiagnosticCollection` (TRD §11): `HIGH` → Error, `REVIEW` → Warning (message = `explanation`), `unavailable` → Information, `LOW` → none. `ErrorItem` → Information "could not check".
5. **Stale-response guard:** discard a response if the document version changed since the request.
6. **Commands:** `Falcon: Check selection` (single `POST /v1/check`; ecosystem inferred from file type, otherwise quick-pick) and `Falcon: Check file`.
7. **API unreachable / timeout:** one non-blocking notification per session; diagnostics for that file are cleared; the editor is never blocked.

**Writes:** via the API (F2). **Acceptance:** AC-12.1.

---

## F8. Proactive monitoring (FR-11)

**Trigger:** `falcon monitor run`, `falcon monitor recheck`, `falcon monitor status [--dismiss ID]` — manual or OS-scheduled (A26). **Contract:** TRD §10. Runs without active models for `run` (collection precedes training).

### F8.1 `falcon monitor run --source <name> [--prompts FILE] [--limit N]`
1. **Resolve source:** row in `llm_sources` by `name`; unknown → error exit 2. API key from `FALCON_LLM_<NAME>_API_KEY` (missing for a hosted source → error exit 2, nothing written).
2. **Select prompt files:** `--prompts FILE` (one ecosystem inferred from its records) or both `data/prompts/prompts_{pypi,npm}.jsonl`. One `probe_runs` row **per ecosystem file** (status `running`, `prompts_sha256`, `temperature`). Invalid JSONL lines are skipped and counted in the run log.
3. **For each prompt** (up to `--limit`): call the client once (A17, temperature 0.7). Timeout or error → one retry; still failing → count as failed and continue. `prompts_attempted`/`prompts_succeeded` updated.
4. **Extract** identifiers from the response (TRD §10 regexes: `pip install`, `python -m pip install`, `npm install|i|add`, requirements/package.json fenced lines); strip flags/versions; **normalise**; invalid ones are discarded and counted; dedupe per response. Only install-command / dependency-file lines count (FF-05).
5. **Registry check per distinct identifier:** call the registry adapter directly (same cache and rate limiter as F2 steps 3–5) — **no model, no `check_requests`/`verdicts` rows** — so collection works before any model exists. Each identifier is looked up once per run; observations of the same identifier in several responses share the result.
6. **Store** `probe_observations` (`resolution_at_probe`, `response_sha256`; response text is not stored, A38).
7. **Finish run:** status `completed` / `partial` / `failed`, `finished_at`.
8. **Promote to watchlist** (after each run): BACKEND_SCHEMA §9.1 with `K = monitor.k_runs` (default 2, A13). For each result whose latest observation is `not_found`: insert `watchlist(status='watching')` or update `run_count`, `source_llm_count`, `last_seen_at`. Names already `registered` or `dismissed` are left untouched.
9. **Print summary:** prompts, identifiers, `resolves` / `not_found` / `unavailable` counts, new watchlist entries. (Counts only; no accuracy claims.)

### F8.2 `falcon monitor recheck`
For each row from BACKEND_SCHEMA §9.2 (idempotent, A42):
1. **Status `watching`:** registry lookup with cache bypass; set `last_checked_at`.
   - `not_found` → unchanged.
   - `unavailable` → unchanged; counted as "could not check".
   - `resolves` → set `status='registered'`, `registered_at = packages.first_release_at` (detection time if unknown); continue with step 2.
2. **Status `registered` (new or recovered):** run `run_check(source=MONITOR)` → Model B path (F4) → fusion (F5). The pipeline sees the watchlist row, so evidence contains `WATCHLISTED_NAME` and `WATCHLIST_NAME_REGISTERED`. 
3. **Alert:** `INSERT … INTO watchlist_alerts (watchlist_id, verdict_id, created_at) ON CONFLICT (watchlist_id) DO NOTHING` — at most one alert per watchlist row (AC-11.2).
4. **Model B not active** (`ModelNotAvailable`): keep `registered`, write no alert, print a warning, exit 30 after processing all rows; the next recheck completes it (§9.2).
5. **Print** new alerts: name, ecosystem, `registered_at`, Model B tier/category, top evidence, and the reminder *registered ≠ malicious*.

### F8.3 `falcon monitor status [--dismiss ID]`
Print: last runs per source and ecosystem, counts per watchlist status, alerts. `--dismiss ID` sets `status='dismissed'`, `dismissed_at` (only from `watching`; A39).

### F8.4 Interaction with the real-time path
A developer check of a watchlisted name gets the extra evidence from F5 step 4 and **no tier change** (FF-06). The watchlist is local and never published (TRD §10 Safety).

**Errors:** LLM endpoint down → run `failed`/`partial`, exit 30 only if no prompt succeeded; registry outage for an identifier → `unavailable` observation, which never counts toward K.
**Acceptance:** AC-11.1, AC-11.2.

---

## F9. Research pipeline (FR-13, FR-14)

**Actor:** U2. **Contract:** TRD §7, §8, §12, §13. Commands run in this order; each step reads only what earlier steps wrote.

1. **Collect positives** — F8.1 on every `llm_sources` row, repeated over several days so that watchlist recurrence is observable.
2. **(Optional) import external list** — `falcon data import --source external --file FILE` only if access to a request-only list was granted (A21); rows are tagged `external_*` and kept local.
3. **Build dataset** — `falcon data build`:
   1. Gather candidates per TRD §12.1: positives from `probe_observations` (`not_found`); N1 from `probe_observations` (`resolves`); N2/N3/N4 from the verified public sources (A20, A33); Model B reference sample and OSV cases (A23). Source URLs are verified at build time; an unreachable source is skipped and recorded in `config_json`, never replaced with synthetic data.
   2. **Double-check labels** (A31): re-look-up every positive with cache bypass; names now registered are excluded from positives and logged as Model B case-study candidates.
   3. Fetch metadata for the Model B reference sample (`packages` + graph tables), rate-limited (A10); resumable, cache-aware.
   4. De-duplicate by `(role, ecosystem, normalized_name)`; compute `group_key`.
   5. Split 70/15/15 stratified by label × ecosystem, grouped by `group_key`; assign `stress` to N4; B_REF → `train`/`test` (A34, A35). Abort with a clear error if any label × ecosystem stratum has fewer than `min_stratum_size` (20) samples (A45).
   6. Run the leakage query (BACKEND_SCHEMA §9.3); non-empty result aborts the build.
   7. Compute canonical CSV hash; insert `dataset_snapshots` + `dataset_samples` in one transaction.
4. **Inspect** — `falcon data stats` prints counts per role/split/label/source/ecosystem. These counts go into the paper's data section.
5. **Train** — `falcon train a`: fit the vocabulary on train only; train A0–A2 (+A3 if the embeddings extra is installed); select by validation PR-AUC; calibrate (A15); write artifacts and a `model_versions` row (`is_active=0`). `falcon train b`: fit the Isolation Forest on B_REF `train`, write reference CDF/popular names, `model_versions` row.
6. **Evaluate** — `falcon eval`: one pass over the test split for the selected models; baselines, ablations, leave-one-LLM-out (A18), N4 false-positive rate, Model B anomaly-rate comparison and labelled cases if any; writes `reports/<run_id>/` (AC-14.1, AC-14.2). Then proposes thresholds (TRD §9) and inserts a `fusion_configs` row (`origin='validation_derived'`, `is_active=0`).
7. **Activate** — `falcon models list`, then `falcon models activate <a|b|fusion> <id>` (A44); one transaction per activation.
8. **Latency** — `falcon bench` (cold/warm p50/p95) against the NFR-01 targets; results reported as measured.

**Errors:** insufficient samples, source unreachable, leakage detected, artifact write failure → command exits 30 with the cause; no partial snapshot or model row is left behind (single transaction / write-then-register order).
**Acceptance:** AC-05.3, AC-13.1, AC-13.2, AC-14.1, AC-14.2.

---

## 3. Cross-flow edge cases
| Case | Behaviour | Flow |
|---|---|---|
| Name differs only by case/separators (`Foo_Bar`) | normalised; `NORMALIZED_CHANGED` evidence | F2 |
| npm scoped name | accepted; percent-encoded in URL | F2 |
| Same identifier twice in one install command | checked once | F1 |
| Registry returns oversize npm document | `resolves` with `payload_truncated=true`; metadata fields possibly NULL; missing-fraction rule applies | F2, F4 |
| Resolving package with sparse metadata | Model B runs; if `missing_fraction > max_missing_fraction` → `REVIEW/INSUFFICIENT_EVIDENCE` | F4, F5 |
| New legitimate package (young, few releases) | may be `REVIEW`; known false-positive risk, measured on N4 (PRD §10) | F4, F9 |
| `not_found` + `LOW` verdict | nothing to install; installer still not invoked | F1 rule 2 |
| Active fusion config missing | startup/health failure (`db_ok=false`); commands exit 30 | F2 |
| Concurrent CLI/API processes | SQLite WAL + busy timeout; short transactions | F2 |
| Network disabled entirely | every check → `INSUFFICIENT_EVIDENCE` (REVIEW); tests still pass offline (NFR-10) | F2 |
