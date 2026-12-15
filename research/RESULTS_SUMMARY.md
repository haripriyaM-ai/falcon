# Falcon Model A — Research Results Summary (**PILOT DATASET**)

> **Evaluation Mode Notice:** `PILOT DATASET` (`min_stratum_size=10`, smallest `(label x ecosystem)` stratum `npm label=1` = `15` < `20`). Per approved pilot protocol, single `70/15/15` split evaluation is replaced with **seeded 5-fold `StratifiedGroupKFold`** over `train + val + test` pooled (`N4 stress` kept separate), with inner-validation-only selection/calibration and 1,000-resample stratified bootstrap 95% confidence intervals.

---

## 1. Dataset Snapshot & Readiness Audit

| Metric | Value | Source File / Notebook Cell |
| :--- | :--- | :--- |
| Snapshot ID / Name | `1` / `falcon-20261214T070640Z-6a1aa5c6` | [dataset_stats.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/dataset_stats.json) (`snapshot`) · Notebook Sec 1–2 |
| Snapshot Canonical CSV SHA-256 | `6a1aa5c6e8d7bf7e8e9728c2184491783a6cf25ccc00a4bcefc47aa90d812c06` | [dataset_stats.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/dataset_stats.json) · Notebook Sec 1 |
| Split Seed / `include_b_ref` | `42` / `false` | [dataset_stats.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/dataset_stats.json) · Notebook Sec 1 |
| Total Samples (`Role A`) | `2237` (`2188` core + `49` `N4 stress`) | [dataset_stats.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/dataset_stats.json) · [table_dataset_counts.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_dataset_counts.csv) |
| Core Strata (`pypi:1` / `pypi:0` / `npm:1` / `npm:0`) | `24` / `1092` / `15` / `1057` | [results.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/results.json) (`strata_core`) · Notebook Sec 2 |
| `N4 stress` (Held Out) | `49` (`39` PyPI, `10` npm) | [table_dataset_counts.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_dataset_counts.csv) · Notebook Sec 2 |
| Dropped by A31 Freeze Check (`bypass_cache=True`) | `0` (unavailable: `0`) | [dataset_stats.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/dataset_stats.json) (`dropped_by_a31_count`) · Notebook Sec 2 |
| Leakage Check (`BACKEND_SCHEMA §9.3`) | `0` cross-split `group_key` violations | [falcon_experiment.ipynb](file:///c:/Users/admin/Desktop/falcon/research/falcon_experiment.ipynb) (Sec 1 code output) |
| Positive Probe Sources (`pypi` / `npm`) | `ollama-llama32-1b` (23) + `gemini-31-lite` (1) / `ollama-llama32-1b` (15) | [audit.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/audit.json) · [table_probe_source_breakdown.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_probe_source_breakdown.csv) |

---

## 2. Model Selection & Saved Model A Artifact

* **Pooled selected architecture:** `A2` (`HistGradientBoostingClassifier` on `hand_features` + 32-dim `TruncatedSVD` over char `2–5`-gram TF-IDF), selected by mean inner-validation PR-AUC (`0.028` vs `A1=0.026`, `A0=0.025`, `B1=0.020`, `B0=0.017`) — [table_val_model_selection.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_val_model_selection.csv), Notebook Sec 4.
* **Calibration (A15):** Platt `sigmoid` (`n_val_positives = 39 < 1000`), thresholds `a_review = 0.018` (`0.017594`), `a_high = 0.019` (`0.018662`, `high_fallback = true`) — [results.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/results.json) (`saved_model_version`).
* **Active DB record:** `model_versions.id = 1`, `version = 2026-12-15-e414a9`, `artifact_sha256 = 16f6b2c3a195f2c059178ab3f0b3e44477a549ed84ff30b2143b55940445b93d`.

---

## 3. Out-of-Fold Pilot CV Results (`PILOT DATASET`)

Source: [results.json](file:///c:/Users/admin/Desktop/falcon/research/outputs/results.json) (`oof_results`), [table_oof_results.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_oof_results.csv), Notebook Sec 5. *(Note: Brier/ECE also printed to 4 decimals in brackets where 3 decimals round `0.0175`–`0.0176` to `0.018`.)*

| Scope | Model | $n$ ($n_{\text{pos}}$) | PR-AUC (95% CI) | ROC-AUC (95% CI) | Brier | ECE | Prec / Rec / F1 (@ `Thr`) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **Pooled** | `B0` | 2188 (39) | `0.017 [0.015, 0.022]` | `0.489 [0.403, 0.572]` | `0.018` (`0.0175`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **Pooled** | `B1` | 2188 (39) | `0.018 [0.014, 0.029]` | `0.469 [0.385, 0.557]` | `0.018` (`0.0175`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **Pooled** | `A0` | 2188 (39) | `0.022 [0.015, 0.061]` | `0.488 [0.393, 0.585]` | `0.018` (`0.0175`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **Pooled** | `A1` | 2188 (39) | `0.021 [0.015, 0.055]` | `0.492 [0.399, 0.591]` | `0.018` (`0.0175`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **Pooled** | `A2` | 2188 (39) | `0.020 [0.015, 0.032]` | `0.494 [0.395, 0.592]` | `0.018` (`0.0175`) | `0.000` | `0.017 / 0.641 / 0.032` (`0.016`) |
| **Pooled** | `selected` | 2188 (39) | `0.020 [0.015, 0.033]` | `0.505 [0.407, 0.600]` | `0.018` (`0.0175`) | `0.000` | `0.018 / 0.769 / 0.035` (`0.016`) |
| **PyPI** | `B0` | 1116 (24) | `0.021 [0.019, 0.027]` | `0.483 [0.384, 0.582]` | `0.021` (`0.0210`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **PyPI** | `B1` | 1116 (24) | `0.030 [0.022, 0.062]` | `0.573 [0.458, 0.684]` | `0.021` (`0.0210`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **PyPI** | `A0` | 1116 (24) | `0.058 [0.024, 0.199]` | `0.569 [0.446, 0.693]` | `0.021` (`0.0210`) | `0.001` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **PyPI** | `selected` (`A1`) | 1116 (24) | `0.057 [0.023, 0.181]` | `0.556 [0.433, 0.683]` | `0.021` (`0.0210`) | `0.001` | `0.022 / 0.833 / 0.043` (`0.020`) |
| **npm** | `B0` | 1072 (15) | `0.014 [0.013, 0.020]` | `0.499 [0.369, 0.633]` | `0.014` (`0.0138`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **npm** | `B1` | 1072 (15) | `0.050 [0.024, 0.157]` | `0.732 [0.614, 0.846]` | `0.014` (`0.0137`) | `0.000` | `0.000 / 0.000 / 0.000` (`0.500`) |
| **npm** | `A2` | 1072 (15) | `0.083 [0.031, 0.252]` | `0.727 [0.569, 0.867]` | `0.014` (`0.0138`) | `0.004` | `0.020 / 0.800 / 0.039` (`0.009`) |
| **npm** | `selected` (`A2`) | 1072 (15) | `0.086 [0.031, 0.256]` | `0.688 [0.528, 0.838]` | `0.014` (`0.0137`) | `0.003` | `0.017 / 0.667 / 0.034` (`0.009`) |
| **Source-Matched Pooled** | `selected` (`A0`) | 2184 (39) | `0.018 [0.015, 0.028]` | `0.479 [0.390, 0.567]` | `0.018` (`0.0176`) | `0.000` | `0.018 / 0.795 / 0.035` (`0.016`) |
| **Source-Matched PyPI** | `A0` / `selected` | 1115 (24) | `0.022` / `0.020` | `0.509` / `0.460` | `0.021` | `0.001` | `0.018 / 0.500 / 0.035` (`selected`) |
| **Source-Matched npm** | `B1` / `selected` (`A2`) | 1069 (15) | `0.050` / `0.057` | `0.739` / `0.592` | `0.014` | `0.002` | `0.016 / 0.800 / 0.031` (`selected`) |

---

## 4. Baseline Comparison, Hard Slice, Stress N4, and Ablations

* **Baseline vs Proposed ([table_baseline_comparison.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_baseline_comparison.csv), Notebook Sec 6):**
  * **Pooled (`selected` vs `B0` / `B1`):** $\Delta\text{PR-AUC} = +0.003$ (`+15.6%`, 95% CI `[-0.002, +0.015]`) vs `B0` and $+0.003$ (`+14.7%`, CI `[-0.008, +0.016]`) vs `B1` — **not statistically significant**.
  * **PyPI (`selected` vs `B0` / `B1`):** $\Delta\text{PR-AUC} = +0.036$ (`+174.8%`, CI `[+0.001, +0.162]`, significant over `B0`), vs `B1` $+0.027$ (`+89.4%`, CI `[-0.009, +0.139]`, **not significant**).
  * **npm (`selected` vs `B0` / `B1`):** $\Delta\text{PR-AUC} = +0.072$ (`+515.1%`, CI `[+0.015, +0.242]`, significant over `B0`), $\Delta\text{ROC-AUC} = +0.188$ (`+37.7%`, CI `[+0.003, +0.382]`, significant over `B0`), vs `B1` $\Delta\text{PR-AUC} = +0.036$ (`CI [-0.048, +0.192]`, **not significant**).
  * **Source-Matched npm (`selected` vs `B0` / `B1`):** Significant PR-AUC gain over `B0` ($+0.043$, CI `[+0.001, +0.216]`), **not significant** PR-AUC over `B1` ($+0.007$, CI `[-0.061, +0.109]`), while `B1` exceeded `selected` on ROC-AUC (`0.739` vs `0.592`, diff `-0.148`, CI `[-0.302, -0.012]`).
* **Hard Slice — Positives vs N1 Only ([table_hard_slice_n1.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_hard_slice_n1.csv), Notebook Sec 7):**
  * Pooled N1 (`n=268, pos=39`): `selected` PR-AUC `0.140 [0.119, 0.196]` (`B0=0.140`, `A0=0.155`).
  * Source-Matched Pooled N1 (`n=264, pos=39`): `selected` PR-AUC `0.146 [0.124, 0.207]` (`B0=0.147`, `A1=0.153`).
  * npm N1 (`n=82, pos=15`): `selected` PR-AUC `0.463 [0.285, 0.696]` (`B1=0.458`, `B0=0.193`). Source-Matched npm N1 (`n=79, pos=15`): `selected` `0.329 [0.208, 0.556]` (`B1=0.454`, `B0=0.203`).
* **N4 Stress Split ([table_stress_n4.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_stress_n4.csv), Notebook Sec 8):**
  * Final pooled `A2` scored all `49` N4 stress packages tightly near the `0.018` prior (`mean=0.0176`, `max=0.0176`): `FPR @ a_high (0.019) = 0.000`, `FPR @ 0.50 = 0.000`, and `FPR @ a_review (0.018) = 1.000` (because `mean_score=0.01762 > a_review=0.01759`).
* **Ablations ([table_ablations.csv](file:///c:/Users/admin/Desktop/falcon/research/outputs/table_ablations.csv), Notebook Sec 11):**
  * Full pooled `A2` PR-AUC `0.020` (`ROC-AUC=0.494`). Removing all hand features (`ngrams_only`) gave `0.030` ($\Delta=+0.011$); removing token stats gave `0.029` ($\Delta=+0.010$); removing n-grams (`no_ngrams`) gave `0.024` ($\Delta=+0.004$), indicating overfitting of combined high-dimensional hand + SVD features at `n_pos=39` across pooled ecosystems.

