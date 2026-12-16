# Falcon Research-First Execution & Reproducibility Log (`R6`)

## 1. Environment & Versions
- **OS:** Windows (Python `3.13.7`)
- **Latest Git Commit Before R3–R6 Commit:** `4749cf7e8a2930a051f0d193ec81032ac01d4efd` (R2 commit; see `git log -1` after R3–R6 commit for final HEAD)
- **Random Seed (`research/config.json` & `dataset_snapshots.split_seed`):** `42`
- **Snapshot ID / Name:** `1` / `falcon-20261214T070640Z-6a1aa5c6`
- **Snapshot Canonical CSV SHA-256:** `6a1aa5c6e8d7bf7e8e9728c2184491783a6cf25ccc00a4bcefc47aa90d812c06`
- **Model A Active Artifact (`model_versions.id = 1`):** `a/2026-12-15-e414a9` (`variant = A2`, `artifact_sha256 = 16f6b2c3a195f2c059178ab3f0b3e44477a549ed84ff30b2143b55940445b93d`, `feature_spec_sha256 = bd5795c385a9adf2268f2634d1a12499f90a9155747bc2e066564e8b62d4c532`)

### Key Installed Package Versions (`pip freeze` excerpt)
```text
scikit-learn==1.9.1
numpy==2.5.1
pandas==3.0.3
scipy==1.18.1
matplotlib==3.11.2
rapidfuzz==3.14.6
joblib==1.6.0
nbconvert==7.18.0
nbformat==5.11.1
typer==0.25.0
sqlalchemy==2.0.46
httpx==0.28.1
pydantic==2.11.7
fastapi==0.128.0
```

## 2. `research/config.json` Contents
```json
{
  "db_path": "var/falcon.db",
  "seed": 42,
  "min_stratum_size": 20,
  "excluded_sources": [
    "gemini",
    "gemma",
    "gemini-flash-lite"
  ],
  "included_sources": [
    "gemini-38-flash",
    "gemini-31-lite",
    "ollama-llama32-3b",
    "ollama-qwen25-3b",
    "ollama-llama32-1b",
    "ollama-qwen25-15b"
  ],
  "ecosystems": [
    "pypi",
    "npm"
  ]
}
```

## 3. Database Row Counts (`var/falcon.db`)
- `llm_sources`: `9`
- `probe_runs`: `36` (`probe_runs` 26–36 belong to included sources)
- `probe_observations`: `679`
- `registry_cache`: `277`
- `dataset_snapshots`: `1`
- `dataset_samples`: `2237`
- `model_versions`: `1`
- `fusion_configs`: `1`
- `check_requests`: `52`
- `verdicts`: `16`

## 4. Exact Execution Order & Timestamps (UTC)

1. **Pre-R0 Monitor Collection & `--max-tokens` Feature:**
   - `2026-12-10T13:00:50Z`–`13:04:20Z` (`Run 32`): `falcon monitor run --source ollama-llama32-1b --ecosystem pypi --limit 5 --max-tokens 300 --timeout 120 --max-retries 1` (`5/5` succeeded)
   - `2026-12-10T13:41:43Z`–`13:46:13Z` (`Run 33`): `falcon monitor run --source ollama-qwen25-15b --ecosystem pypi --limit 5 --max-tokens 300 --timeout 120 --max-retries 1` (`5/5` succeeded)
   - `2026-12-13T18:05:28Z`–`18:41:56Z` (`Run 34`): `python -m falcon.cli.main monitor run --source gemini-31-lite --ecosystem pypi --delay 4 --max-tokens 500 --timeout 120` (`199/200` succeeded, `1 not_found`)
   - `2026-12-14T04:38:46Z`–`05:38:38Z` (`Run 35`): `ollama-llama32-1b` `pypi` (`temperature=1.0`, `max_tokens=150`, `200/200` succeeded)
   - `2026-12-14T05:38:40Z`–`06:49:37Z` (`Run 36`): `ollama-llama32-1b` `npm` (`temperature=1.0`, `max_tokens=150`, `200/200` succeeded)

2. **R0 — Readiness Audit (`edf73b2`):**
   - `2026-12-13T19:06:45Z`: `python research/00_audit.py` (initial STOP report)
   - `2026-12-14T06:51Z`: `python research/00_audit.py` (re-run after `ollama-llama32-1b` collection: `pypi label=1: 24`, `npm label=1: 15` -> entered approved **PILOT MODE**)

3. **R1 — Pilot Dataset Snapshot Build & Stats (`06c1e12`):**
   - `2026-12-14T07:06:40Z`: `python -m falcon.cli.main data build --min-stratum-size 10` -> created snapshot `falcon-20261214T070640Z-6a1aa5c6` (`id=1`, `2237` rows, `dropped_by_a31=0`, `include_b_ref=False`, `pilot=True`)
   - `2026-12-14T07:07Z`: `python -m falcon.cli.main data stats` & `python research/01_dataset_stats.py` -> exported `dataset_stats.json`, `dataset_stats.csv`, `fig_dataset_composition.png`

4. **R2 — Model A Features, Pilot 5-Fold CV, Calibration, Source-Matched & Ablations (`4749cf7`):**
   - `2026-12-15T15:32Z`–`16:07Z`: `python research/02_run_r2.py` -> trained & evaluated 5-fold nested `StratifiedGroupKFold` (`pooled`, `pypi`, `npm`, `source_matched_*`), N4 stress evaluation, 8 ablations, saved `models/a/2026-12-15-e414a9/`, registered active `model_versions.id=1`, wrote `research/outputs/r2_experiment_full.json`

5. **R5 — Live CLI End-to-End Check Demo:**
   - `2026-12-15T17:06:45Z` (initial) & `2026-12-15T17:27Z` (fixed JSON parser): `python research/05_demo.py` -> ran `falcon check <name> -e <eco> --no-cache` and `--json` across 12 real packages from snapshot `id=1`, saving `demo_transcript.txt` and `demo_results.json`

6. **R3 & R4 — Experiment Notebook Execution, Figures, Tables & Results Summary (`13d1f6e`):**
   - `2026-12-15T17:23Z`–`17:25Z` (and re-run after R5 parser fix): `python research/build_notebook.py`
   - `jupyter nbconvert --to notebook --execute --inplace --ExecutePreprocessor.timeout=120 research/falcon_experiment.ipynb`
   - `jupyter nbconvert --to html research/falcon_experiment.ipynb --output-dir research/outputs`
   - Wrote `research/outputs/results.json`, 7 PNG figures at 300 dpi, 12 CSV+LaTeX tables, and `research/RESULTS_SUMMARY.md`

7. **Post-R6 Paper Facts, Evidence Pack, IEEE Figures & Clean-Clone Release Check (`2026-12-16`):**
   - **GitHub Repository URL:** `https://github.com/haripriyaM-ai/falcon` (`https://github.com/haripriyaM-ai/falcon.git`)
   - **Initial GitHub Release Commit / Tag:** `c14771ff03f18f7ea6dfe71e6e259e91059a335a` (`v0.1-pilot`)
   - `2026-12-16T01:00:38Z` (`1a269ed96a1db96f534127d58a5fa047ae4bbb62`): `python research/06_paper_facts.py` -> verified `research/outputs/results.json` match and wrote `research/paper_material/{facts.json,FACTS.md}`
   - `2026-12-16T01:03Z`–`01:10Z` (`1a269ed`): captured raw evidence transcripts `research/evidence/01_monitor_status.txt` .. `07_git_log.txt` and `research/evidence/INDEX.md`
   - `2026-12-16T09:59Z`: `python research/07_ieee_figures.py` -> rendered 3.50 in (`1col`) and 7.16 in (`2col`) 600 dpi PNG + PDF figures, pipeline architecture SVG/PDF/PNG, `CAPTIONS.md`, and `contact_sheet.png` in `research/outputs/ieee/`
   - `2026-12-16T10:06Z`–`10:28Z`: Clean-clone check in `C:\Users\admin\Desktop\falcon_cleancheck` (cloned `https://github.com/haripriyaM-ai/falcon.git` at `c14771f`, fresh Python `3.13.7` `.venv`):
     - `pip install -e ".[dev]"` alone failed collection on 11 test modules (`ModuleNotFoundError: No module named 'joblib'`); `pip install -e ".[ml,dev]"` passed `234 passed, 2 deselected`, `ruff check .` passed, and `mypy src/falcon` passed (43 files).
     - Bare `nbconvert --execute` failed in Cell 1 (`ValueError: No dataset snapshot found in database.`) because `var/falcon.db` is gitignored.
     - With a local read-only backup copy of `var/falcon.db` and `falcon_cleancheck` venv kernel, `python -m jupyter nbconvert --to notebook --execute research/falcon_experiment.ipynb --ExecutePreprocessor.kernel_name=falcon_cleancheck --ExecutePreprocessor.timeout=120 --output-dir _nb_out` succeeded cleanly (`exit_code=0`) with zero numeric differences vs. `research/outputs/results.json` and `research/RESULTS_SUMMARY.md`.
   - `2026-12-16T10:29Z`: Final release-check commit on `master` updates `research/README.md`, `research/RUN_LOG.md`, and adds the evidence pack and IEEE figure scripts/outputs without modifying existing experiment results.

