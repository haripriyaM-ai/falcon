# Falcon Research Reproduction Guide (`research/`)

This directory contains the reproducible **Model A Hallucination-Likelihood** pilot experiment scripts, configuration, executed notebook, and exported paper artifacts (figures at 300 dpi, CSV/LaTeX tables, and JSON metrics).

## Prerequisites
- Python `>= 3.11` (verified on Python `3.13.7`)
- Install core + ML + notebook dependencies:
  ```bash
  pip install -e ".[ml,dev]" matplotlib nbconvert
  ```
- Existing SQLite snapshot database at `var/falcon.db` (configured in `research/config.json`).

## Reproducing from a Clean DB Snapshot (Steps R0–R5)

1. **R0 — Audit Included Probe Observations:**
   ```bash
   python research/00_audit.py
   ```
   Verifies `included_sources` counts in `var/falcon.db` and writes `research/outputs/audit.{json,csv}`.

2. **R1 — Build Leakage-Checked Dataset Snapshot & Export Composition Stats:**
   *(Use `--min-stratum-size 10` for PILOT MODE when `10 <= min_stratum < 20`; default is `20`.)*
   ```bash
   python -m falcon.cli.main data build --min-stratum-size 10
   python -m falcon.cli.main data stats
   python research/01_dataset_stats.py
   ```
   Writes `research/outputs/dataset_stats.{json,csv}` and `fig_dataset_composition.png`.

3. **R2 — Run Nested 5-Fold Pilot CV, Source-Matched Evaluation, Ablations & Save Model A:**
   ```bash
   python research/02_run_r2.py
   ```
   Fits name-only `FeatureSpecA` strictly per training fold, evaluates `B0`, `B1`, `A0`, `A1`, `A2`, runs source-matched and N4 stress evaluations plus feature ablations, saves the active Model A bundle under `models/a/<version>/` and registers `model_versions` in `var/falcon.db`, and writes `research/outputs/r2_experiment_full.json`.

4. **R5 — Run Real 12-Package CLI Check Demo:**
   ```bash
   python research/05_demo.py
   ```
   Executes `falcon check <name> -e <eco> --no-cache` against live registries on 4 test positives, 4 popular packages, 2 N1 packages, and 2 N4 stress packages, writing `research/outputs/demo_transcript.txt` and `demo_results.json`.

5. **R3 & R4 — Build & Execute Experiment Notebook + Generate Figures, Tables & `results.json`:**
   ```bash
   python research/build_notebook.py
   jupyter nbconvert --to notebook --execute --inplace --ExecutePreprocessor.timeout=120 research/falcon_experiment.ipynb
   jupyter nbconvert --to html research/falcon_experiment.ipynb --output-dir research/outputs
   ```
   Generates all 300 dpi figures (`fig_*.png`), CSV and LaTeX tables (`table_*.csv`, `table_*.tex`), `research/outputs/falcon_experiment.html`, and `research/outputs/results.json`.

## Verification Gates
Run all offline quality checks and tests:
```bash
ruff check .
mypy src/falcon/domain src/falcon/pipeline.py src/falcon/fusion.py
mypy src/falcon
pytest -m "not live"
```
*(Note: On Windows sandboxes, FastAPI `TestClient` tests and `jupyter nbconvert --execute` require running outside the socket sandbox.)*

