# Falcon

**Falcon: A Predictive Framework for Detecting Hallucinated Software Dependencies in LLM-Assisted Code Generation**

> **PILOT DATASET WARNING:** The bundled experimental results (`research/outputs/`) were evaluated in **PILOT MODE** because the smallest `(label x ecosystem)` stratum (`npm label=1`, `n=15`) falls below the full-scale threshold of `20` (and below `30` positives per ecosystem). Evaluation uses seeded 5-fold nested `StratifiedGroupKFold` CV (`train + val + test` pooled, holding out `N4` stress) with 1,000-resample bootstrap 95% CIs. Bootstrap intervals are wide, several differences against heuristic baseline `B1` are not statistically significant, and **hallucinated $\neq$ malicious** (Model A estimates lexical resemblance to observed LLM hallucinations, never security ground truth; Model B anomaly training is deferred under the research-first scope).

---

## What Falcon Is

LLM coding assistants sometimes hallucinate nonexistent package names (`pip install ...` / `npm install ...`), creating a supply-chain risk (**slopsquatting**) if attackers later register those names. Falcon verifies candidate package names pre-install against live PyPI and npm registries, tracks recurring non-resolving LLM suggestions via proactive monitoring, and scores `not_found` identifiers using strictly name-only ML features (zero registry metadata to prevent leakage).

## Key Verified Claims (Pilot Experiment)

1. **Leakage-controlled real dataset:** Falcon constructs an A31 freeze-verified (`bypass_cache=True`), separator-grouped (`group_key`) snapshot of `2,237` real packages across PyPI (`24` positives / `1,092` core negatives + `39` `N4` stress) and npm (`15` positives / `1,057` core negatives + `10` `N4` stress) with `0` cross-split `group_key` leakage (`BACKEND_SCHEMA.md §9.3`).
2. **Per-ecosystem signal vs. pooling and baselines:** Under nested 5-fold `StratifiedGroupKFold` pilot CV, per-ecosystem Model A variants beat the empirical prior baseline `B0` on PR-AUC (`p < 0.05` via paired bootstrap on `npm` and `PyPI`), whereas pooling PyPI and npm degrades PR-AUC and gains over the 5-feature heuristic logistic baseline `B1` are **not statistically significant**.
3. **Source-matched control & explainable CLI integration:** Restricting `N1` resolving negatives to the exact probe LLMs that produced positives prevents models from winning via LLM-identity shortcuts, and the SHA-256 verified Model A artifact runs inside `falcon check` with live registry verification and top-3 z-score `A_FEAT_*` explanations.

*(See [research/RESULTS_SUMMARY.md](research/RESULTS_SUMMARY.md) and [research/outputs/results.json](research/outputs/results.json) for full metrics, confidence intervals, and ablations.)*

---

## Installation

Requires Python `>= 3.11`:

```bash
pip install -e ".[dev]"
```

To run the ML training, calibration, and research notebook pipeline, also install ML and notebook dependencies:

```bash
pip install -e ".[ml,dev]" matplotlib nbconvert
```

---

## CLI Usage

Run commands via the module entrypoint (or `falcon` script if installed on `PATH`):

```bash
# Check a single package pre-install
python -m falcon.cli.main check <package-name> -e pypi --no-cache
python -m falcon.cli.main check <package-name> -e npm --json

# Intercept pip / npm installs safely
python -m falcon.cli.main pip install <packages...>
python -m falcon.cli.main npm install <packages...>

# Run proactive LLM monitoring probes and inspect watchlist status
python -m falcon.cli.main monitor run --source <source-name> --ecosystem pypi --temperature 1.0 --max-tokens 150
python -m falcon.cli.main monitor status

# Build and inspect leakage-checked dataset snapshots
python -m falcon.cli.main data build --min-stratum-size 10
python -m falcon.cli.main data stats
```

---

## Reproducing the Research Experiment

Full instructions, exact run timestamps, package versions, and dataset SHA-256 checksums are documented in:

- [research/README.md](research/README.md) — step-by-step reproduction guide (`R0`–`R5`) from a DB snapshot
- [research/falcon_experiment.ipynb](research/falcon_experiment.ipynb) — executed 12-section experiment notebook (`research/outputs/falcon_experiment.html`)
- [research/RESULTS_SUMMARY.md](research/RESULTS_SUMMARY.md) — headline tables traced to [research/outputs/results.json](research/outputs/results.json)
- [research/RUN_LOG.md](research/RUN_LOG.md) — complete command log, probe runs, and DB row counts

Run offline checks and tests:

```bash
ruff check .
mypy src/falcon/domain src/falcon/pipeline.py src/falcon/fusion.py
mypy src/falcon
pytest -m "not live"
```

---

## License

TBD — Proprietary / Academic Research Project (`pyproject.toml` placeholder; license terms to be finalized before public distribution).
