"""Generate research/falcon_experiment.ipynb covering Sections 1-12 (R3)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import nbformat as nbf

REPO_ROOT = Path(__file__).resolve().parent.parent
NB_PATH = REPO_ROOT / "research" / "falcon_experiment.ipynb"


def _md(text: str) -> Any:
    return nbf.v4.new_markdown_cell(text.strip() + "\n")  # type: ignore[no-untyped-call]


def _code(text: str) -> Any:
    return nbf.v4.new_code_cell(text.strip() + "\n")  # type: ignore[no-untyped-call]


def build_notebook() -> Path:
    nb = nbf.v4.new_notebook()  # type: ignore[no-untyped-call]
    cells: list[Any] = []

    cells.append(
        _md(
            """
# Falcon Model A — Package Hallucination Likelihood Experiment
## PILOT DATASET (Smallest Stratum = 15 < 20; 5-Fold StratifiedGroupKFold)

> **Status Notice:** This experiment operates in **PILOT MODE** because the
> smallest `(label x ecosystem)` stratum (`npm label=1`) has **15**
> freeze-verified positives (`10 <= 15 < 20`). Per approved pilot rules, the
> single `70/15/15` split is replaced by **seeded 5-fold
> `StratifiedGroupKFold`** over `train + val + test` pooled (keeping N4
> `stress` strictly held out), with inner-validation-only model selection /
> calibration and out-of-fold evaluation with 1,000-resample 95% bootstrap
> confidence intervals.

---

## 1. Problem Definition

Large language model (LLM) coding assistants occasionally recommend software
package names that **do not exist** on public package registries (PyPI or npm)
— a phenomenon termed **package hallucination**. Attackers can subsequently
register recurring hallucinated identifiers and upload malicious payloads
(**slopsquatting**).

* **Target task (Model A):** Binary classification over normalized package
  identifiers (`not_found` candidates) using **name-only features** (zero
  registry metadata) to estimate `P(H | x)`: how strongly a non-resolving name
  resembles LLM hallucination patterns rather than real packages.
* **Conceptual boundary:** **Hallucinated $\\neq$ Malicious.** Non-existence or
  a high hallucination-likelihood score does not prove malicious intent (a
  non-resolving name may also be a typo or private package). An existing
  package (`resolves`) may still be risky, which belongs to downstream Model B
  (out of scope except the R5 live CLI check demo).
* **Baseline & Proposed Models:**
  * **B0:** Empirical majority/prior class predictor (`DummyClassifier`).
  * **B1:** Hand-crafted heuristic Logistic Regression (`length`,
    `digit_count`, `hyphen_underscore_count`, `vowel_ratio`, and
    `nearest_n2_edit_dist` computed strictly from TRAIN N2 popular names).
  * **A0:** Full structural + train-only token-frequency + nearest-N2 LR.
  * **A1:** `A0` hand features + char n-gram TF-IDF (`2–5`) + LR.
  * **A2:** `A0` hand features + `TruncatedSVD(32)` char TF-IDF +
    `HistGradientBoostingClassifier`.
"""
        )
    )

    cells.append(
        _code(
            """
import json
import os
import random
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from IPython.display import Image, Markdown, display
from sklearn.metrics import precision_recall_curve, roc_curve

from falcon.data.splits import check_db_split_leakage
from falcon.models.experiment_a import load_snapshot_samples
from falcon.models.features_a import fit_feature_spec_a
from falcon.storage.db import get_engine

os.environ.setdefault("OMP_NUM_THREADS", "1")
REPO_ROOT = (
    Path("..").resolve() if Path("config.json").is_file() else Path(".").resolve()
)
OUT_DIR = REPO_ROOT / "research" / "outputs"
OUT_DIR.mkdir(parents=True, exist_ok=True)

cfg = json.loads((REPO_ROOT / "research" / "config.json").read_text(encoding="utf-8"))
engine = get_engine(REPO_ROOT / cfg["db_path"])

dataset_stats = json.loads((OUT_DIR / "dataset_stats.json").read_text(encoding="utf-8"))
r2_data = json.loads((OUT_DIR / "r2_experiment_full.json").read_text(encoding="utf-8"))
demo_results = json.loads((OUT_DIR / "demo_results.json").read_text(encoding="utf-8"))

snap_id, snap_name, snap_cfg, samples = load_snapshot_samples(engine)
leak_count = check_db_split_leakage(engine, snap_id)


def save_table(df: pd.DataFrame, stem: str, caption: str) -> None:
    csv_p = OUT_DIR / f"{stem}.csv"
    tex_p = OUT_DIR / f"{stem}.tex"
    df.to_csv(csv_p, index=False)
    tex_str = df.to_latex(
        index=False, escape=True, caption=f"PILOT DATASET: {caption}"
    )
    tex_p.write_text(tex_str, encoding="utf-8")


snap_sha = dataset_stats["snapshot"]["sha256"]
mv = r2_data["saved_model_version"]
print(f"PILOT DATASET active: {r2_data['pilot']} | Protocol: {r2_data['eval_protocol']}")
print(f"Snapshot: {snap_name} (id={snap_id}, SHA-256={snap_sha})")
print(f"BACKEND_SCHEMA §9.3 leakage violations: {leak_count}")
print(f"Saved Model A version: {mv['version']} (variant={mv['variant']})")
"""
        )
    )

    cells.append(
        _md(
            """
---

## 2. Data: Sources, Composition, and Real Class Examples

All samples come from immutable DB snapshot `falcon-20261214T070640Z-6a1aa5c6`:
* **Included final LLM sources** (`research/config.json`): `gemini-38-flash`,
  `gemini-31-lite`, `ollama-llama32-3b`, `ollama-qwen25-3b`, `ollama-llama32-1b`,
  `ollama-qwen25-15b`. Exploratory sources (`gemini`, `gemma`, `gemini-flash-lite`)
  are excluded.
* **Positives (`label=1`, `probe`):** Distinct normalized names returning
  `not_found` at probe time AND still `not_found` at snapshot freeze with
  `bypass_cache=True` (A31). Dropped by A31: **0** (all 24 PyPI and 15 npm
  positives remained unregistered).
* **Negatives (`label=0`):** `N1` (LLM-suggested resolving packages keeping
  `source_llm_id`), `N2` (500 popular/ecosystem), `N3` (500 random/ecosystem),
  and `N4` (`stress` split: 39 PyPI + 10 npm recent packages, held out).
* **`B_REF`:** Model B reference crawl skipped (`include_b_ref=False`).
"""
        )
    )

    cells.append(
        _code(
            """
comp_rows = []
for r in dataset_stats["role_a_by_eco_split_label_source"]:
    comp_rows.append(
        {
            "Dataset Mode": "PILOT DATASET",
            "Ecosystem": r["ecosystem"],
            "Label": r["label"],
            "Source Kind": r["source_kind"],
            "Split": r["split"],
            "Count": r["count"],
        }
    )
df_comp = pd.DataFrame(comp_rows)
save_table(
    df_comp,
    "table_dataset_counts",
    "Snapshot sample counts by ecosystem, label, source_kind, and split",
)
display(Markdown("### PILOT DATASET — Snapshot Counts (`falcon data stats`)"))
display(df_comp)

probe_rows = [
    r
    for r in dataset_stats["detailed_breakdown"]
    if r["source_kind"] in ("probe", "n1_llm_resolving")
]
df_probe_src = pd.DataFrame(probe_rows)
save_table(
    df_probe_src,
    "table_probe_source_breakdown",
    "Probe positives and N1 negatives by LLM source",
)
display(Markdown("### PILOT DATASET — Probe Source Provenance (`probe` & `n1`)"))
display(df_probe_src)

display(Image(filename=str(OUT_DIR / "fig_dataset_composition.png"), width=700))

rng_ex = random.Random(42)
pos_pool = [s for s in samples if s.label == 1]
neg_pool = [s for s in samples if s.label == 0 and s.split != "stress"]
ex_pos = rng_ex.sample(pos_pool, min(10, len(pos_pool)))
ex_neg = rng_ex.sample(neg_pool, min(10, len(neg_pool)))
ex_rows = [
    {
        "Dataset Mode": "PILOT DATASET",
        "Class": "Positive (Hallucinated)" if s.label == 1 else "Negative (Valid)",
        "Ecosystem": s.ecosystem,
        "Normalized Name": s.normalized_name,
        "Source Kind": s.source_kind,
        "Source LLM": s.source_llm_name or "(public registry)",
        "Split (70/15/15 Tag)": s.split,
    }
    for s in (ex_pos + ex_neg)
]
df_ex = pd.DataFrame(ex_rows)
save_table(
    df_ex,
    "table_examples_per_class",
    "10 random real positive and 10 random real negative examples from falcon.db",
)
display(Markdown("### 10 Random Real Examples Per Class (from `var/falcon.db`)"))
display(df_ex)
"""
        )
    )

    cells.append(
        _md(
            """
---

## 3. Preprocessing, Grouping, and Name-Only Features

* **Identifier normalization & grouping (`group_key`):** PyPI identifiers follow
  PEP 503 (`[-_.]+` $\\to$ `-`, lowercase); npm identifiers are lowercased
  preserving `@scope/pkg`. To prevent train/test leakage across naming variants
  (`foo-bar`, `foo_bar`, `foobar`), `group_key` strips `-`, `_`, `.`. Every fold
  uses `StratifiedGroupKFold` grouped on `(ecosystem, group_key)`.
* **Zero registry metadata:** No download counts, release timestamps,
  maintainer history, or cache status enter Model A features.
* **Train-only fitting (`FeatureSpecA`):** Within every inner/outer fold,
  `n2_popular_by_ecosystem`, `token_log_df`, TF-IDF vocabularies, SVD
  projections, and `StandardScaler` statistics fit strictly on that fold's
  training split.
"""
        )
    )

    cells.append(
        _code(
            """
core_samples = [s for s in samples if s.split != "stress"]
full_spec_demo = fit_feature_spec_a(
    core_samples, ecosystems=("pypi", "npm"), include_ecosystem_flag=True
)
print("Hand-crafted features:", full_spec_demo.hand_feature_names)
n2_sizes = {k: len(v) for k, v in full_spec_demo.n2_popular_by_ecosystem.items()}
vocab_sizes = {k: len(v) for k, v in full_spec_demo.token_log_df.items()}
print("Train-only N2 popular reference sizes:", n2_sizes)
print("Train-only token vocabulary sizes (label==0):", vocab_sizes)
"""
        )
    )

    cells.append(
        _md(
            """
---

## 4. Training and Inner-Validation Model Selection

Inside each of the 5 outer `StratifiedGroupKFold` folds, a 4-fold inner
`StratifiedGroupKFold` evaluates `B0`, `B1`, `A0`, `A1`, and `A2` strictly on
outer-training data. The winning proposed variant (`A0`, `A1`, or `A2`) is
selected by **mean inner-validation PR-AUC** (ties broken toward simpler),
calibrated with **Platt sigmoid scaling** ($n_{\\text{val pos}} < 1000$ per
A15), and assigned validation-derived thresholds (`a_review`, `a_high`).
"""
        )
    )

    cells.append(
        _code(
            """
scopes = [
    ("pooled", "Pooled (PyPI + npm)"),
    ("pypi", "PyPI Only"),
    ("npm", "npm Only"),
    ("source_matched_pooled", "Source-Matched Pooled"),
    ("source_matched_pypi", "Source-Matched PyPI"),
    ("source_matched_npm", "Source-Matched npm"),
]
val_rows = []
for key, label in scopes:
    vp = r2_data[key]["inner_val_pr_auc_mean"]
    val_rows.append(
        {
            "Dataset Mode": "PILOT DATASET",
            "Scope": label,
            "n_core": r2_data[key]["n_samples"],
            "n_pos": r2_data[key]["n_pos"],
            "Val PR-AUC B0": round(vp["B0"], 3),
            "Val PR-AUC B1": round(vp["B1"], 3),
            "Val PR-AUC A0": round(vp["A0"], 3),
            "Val PR-AUC A1": round(vp["A1"], 3),
            "Val PR-AUC A2": round(vp["A2"], 3),
            "Selected (Overall)": r2_data[key]["selected_variant_overall"],
        }
    )
df_val = pd.DataFrame(val_rows)
save_table(
    df_val,
    "table_val_model_selection",
    "Inner-validation PR-AUC model selection across scopes",
)
display(Markdown("### PILOT DATASET — Inner Validation Model Selection Table"))
display(df_val)
"""
        )
    )

    cells.append(
        _md(
            """
---

## 5. Final Out-of-Fold Pilot CV Results (with 95% Bootstrap CIs)

All metrics below are computed on pooled out-of-fold predictions across the 5
outer folds (zero overlap with feature fitting, selection, calibration, or
threshold selection). Bootstrap 95% CIs use `1,000` stratified resamples.

> **Small-Stratum CI Warning:** Both `npm` ($n_{\\text{pos}}=15 < 30$) and
> `pypi` ($n_{\\text{pos}}=24 < 30$) have fewer than 30 positives, producing
> wide bootstrap CIs (e.g., `npm` selected PR-AUC CI `[0.031, 0.256]`).
"""
        )
    )

    cells.append(
        _code(
            """
def _fmt_ci(ci_dict: dict, metric: str, decimals: int = 3) -> str:
    if metric not in ci_dict:
        return "N/A"
    c = ci_dict[metric]
    return (
        f"{c['point']:.{decimals}f} "
        f"[{c['ci_low']:.{decimals}f}, {c['ci_high']:.{decimals}f}]"
    )


oof_rows = []
for sc_key, sc_label in scopes:
    sc = r2_data[sc_key]
    for model_name in ("B0", "B1", "A0", "A1", "A2", "selected"):
        m = sc["oof_metrics"][model_name]
        ci = sc["oof_ci_95"][model_name]
        oof_rows.append(
            {
                "Dataset Mode": "PILOT DATASET",
                "Scope": sc_label,
                "Model": model_name,
                "n": m["n"],
                "n_pos": m["n_pos"],
                "PR-AUC (95% CI)": _fmt_ci(ci, "pr_auc", 3),
                "ROC-AUC (95% CI)": _fmt_ci(ci, "roc_auc", 3),
                "Brier (95% CI)": _fmt_ci(ci, "brier", 4),
                "ECE": round(m["ece"], 4),
                "Thr": round(m["threshold"], 4),
                "Prec": round(m["precision"], 3),
                "Rec": round(m["recall"], 3),
                "F1": round(m["f1"], 3),
                "TP/FP/FN/TN": f"{m['tp']}/{m['fp']}/{m['fn']}/{m['tn']}",
            }
        )
df_oof = pd.DataFrame(oof_rows)
save_table(
    df_oof,
    "table_oof_results",
    "Out-of-fold 5-fold pilot CV results with 95% bootstrap CIs",
)
display(Markdown("### PILOT DATASET — Out-of-Fold Pilot CV Results"))
display(df_oof)

fig, axes = plt.subplots(1, 3, figsize=(12.5, 4.0), dpi=300)
cm_specs = [
    ("pooled", "Pooled (n=2,188)"),
    ("pypi", "PyPI (n=1,116)"),
    ("npm", "npm (n=1,072)"),
]
for ax, (sk, title) in zip(axes, cm_specs):
    m = r2_data[sk]["oof_metrics"]["selected"]
    cm = np.array([[m["tn"], m["fp"]], [m["fn"], m["tp"]]])
    ax.imshow(cm, cmap="Blues")
    ax.set_xticks([0, 1])
    ax.set_xticklabels(["Pred 0", "Pred 1"])
    ax.set_yticks([0, 1])
    ax.set_yticklabels(["True 0", "True 1"])
    ax.set_title(f"PILOT DATASET — {title}\\n(thr={m['threshold']:.4f})")
    for i in range(2):
        for j in range(2):
            color = "white" if cm[i, j] > cm.max() * 0.5 else "black"
            ax.text(
                j, i, str(cm[i, j]),
                ha="center", va="center", color=color, fontsize=11, fontweight="bold",
            )
fig.tight_layout()
fig.savefig(OUT_DIR / "fig_confusion_matrix.png", dpi=300)
plt.close(fig)

colors = {
    "B0": "#718096",
    "B1": "#d69e2e",
    "A0": "#3182ce",
    "A1": "#805ad5",
    "A2": "#e53e3e",
    "selected": "#1a202c",
}
scope_figs = [("pooled", "Pooled"), ("pypi", "PyPI"), ("npm", "npm")]

fig, axes = plt.subplots(1, 3, figsize=(14.0, 4.4), dpi=300)
for ax, (sk, title) in zip(axes, scope_figs):
    y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
    for m_name in ("B0", "B1", "A0", "A1", "A2", "selected"):
        p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
        prec_c, rec_c, _ = precision_recall_curve(y_t, p)
        ap = r2_data[sk]["oof_metrics"][m_name]["pr_auc"]
        ls = "--" if m_name in ("B0", "B1") else ("-" if m_name == "selected" else ":")
        lw = 2.2 if m_name == "selected" else 1.4
        ax.plot(
            rec_c, prec_c, label=f"{m_name} ({ap:.3f})",
            color=colors[m_name], linestyle=ls, linewidth=lw,
        )
    ax.set_title(f"PILOT DATASET — PR Curve ({title})")
    ax.set_xlabel("Recall")
    ax.set_ylabel("Precision")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, max(0.35, min(1.0, float(np.mean(y_t)) * 15)))
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
fig.tight_layout()
fig.savefig(OUT_DIR / "fig_pr_curve.png", dpi=300)
plt.close(fig)

fig, axes = plt.subplots(1, 3, figsize=(14.0, 4.4), dpi=300)
for ax, (sk, title) in zip(axes, scope_figs):
    y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
    for m_name in ("B0", "B1", "A0", "A1", "A2", "selected"):
        p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
        fpr_c, tpr_c, _ = roc_curve(y_t, p)
        ra = r2_data[sk]["oof_metrics"][m_name]["roc_auc"]
        ls = "--" if m_name in ("B0", "B1") else ("-" if m_name == "selected" else ":")
        lw = 2.2 if m_name == "selected" else 1.4
        ax.plot(
            fpr_c, tpr_c, label=f"{m_name} ({ra:.3f})",
            color=colors[m_name], linestyle=ls, linewidth=lw,
        )
    ax.plot([0, 1], [0, 1], "k:", alpha=0.35, linewidth=0.9)
    ax.set_title(f"PILOT DATASET — ROC Curve ({title})")
    ax.set_xlabel("False Positive Rate")
    ax.set_ylabel("True Positive Rate")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
fig.tight_layout()
fig.savefig(OUT_DIR / "fig_roc_curve.png", dpi=300)
plt.close(fig)

fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.0), dpi=300)
dist_specs = [
    ("pooled", "selected", "Pooled (selected=A2)"),
    ("pypi", "A0", "PyPI (best val=A0)"),
    ("npm", "A2", "npm (best val=A2)"),
]
for ax, (sk, m_name, title) in zip(axes, dist_specs):
    y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
    p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
    p_pos = p[y_t == 1]
    p_neg = p[y_t == 0]
    bins = np.linspace(max(0.0, float(p.min())), min(1.0, float(p.max()) + 1e-4), 25)
    ax.hist(
        p_neg, bins=bins, density=True, alpha=0.55,
        label=f"Valid (n={len(p_neg)})", color="#2b6cb0",
    )
    ax.hist(
        p_pos, bins=bins, density=True, alpha=0.65,
        label=f"Hallucinated (n={len(p_pos)})", color="#e53e3e",
    )
    ax.set_title(f"PILOT DATASET — Score Density\\n{title}")
    ax.set_xlabel("Calibrated P(H | x)")
    ax.set_ylabel("Density")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.25)
fig.tight_layout()
fig.savefig(OUT_DIR / "fig_score_distribution.png", dpi=300)
plt.close(fig)

for fname in (
    "fig_confusion_matrix.png",
    "fig_pr_curve.png",
    "fig_roc_curve.png",
    "fig_score_distribution.png",
):
    display(Image(filename=str(OUT_DIR / fname), width=760))
"""
        )
    )

    cells.append(
        _md(
            """
---

## 6. Baseline vs Proposed Model Comparison

Paired 1,000-resample stratified bootstrap difference intervals quantify
absolute and relative gains over `B0` (prior baseline) and `B1` (simple
5-feature heuristic LR). Where the 95% confidence interval spans zero, we state
plainly that the difference is **not statistically significant**.
"""
        )
    )

    cells.append(
        _code(
            """
cmp_rows = []
for sc_key, sc_label in scopes:
    sc = r2_data[sc_key]
    for cmp_key, cmp_data in sc["comparisons"].items():
        for metric in ("pr_auc", "roc_auc", "brier"):
            d = cmp_data.get(metric)
            if not d:
                continue
            rel_str = f"{d['rel_diff']*100:+.1f}%" if d["rel_diff"] is not None else "N/A"
            sig_str = "Yes" if d["significant_95"] else "No (not significant)"
            cmp_rows.append(
                {
                    "Dataset Mode": "PILOT DATASET",
                    "Scope": sc_label,
                    "Comparison": cmp_key,
                    "Metric": metric,
                    "Abs Diff": round(d["abs_diff"], 4),
                    "Rel Diff": rel_str,
                    "95% CI": f"[{d['ci_low']:+.4f}, {d['ci_high']:+.4f}]",
                    "Significant (p<0.05)": sig_str,
                }
            )
df_cmp = pd.DataFrame(cmp_rows)
save_table(
    df_cmp,
    "table_baseline_comparison",
    "Paired bootstrap differences between proposed models and baselines B0/B1",
)
display(Markdown("### PILOT DATASET — Baseline vs Proposed Comparison"))
display(df_cmp)
"""
        )
    )

    cells.append(
        _md(
            """
---

## 7. Hard Slice: Positives vs N1 LLM-Resolving Negatives Only

Restricting negatives strictly to **N1** (`n1_llm_resolving`) tests separation
among real vs hallucinated packages both produced by LLMs. Comparing **Pooled
N1** vs **Source-Matched N1** (restricting N1 negatives to exact positive-
producing LLM sources) exposes whether classifiers exploit LLM identity.
"""
        )
    )

    cells.append(
        _code(
            """
hard_rows = []
hard_scopes = [
    ("pooled", "Hard Slice: Pooled (Probe vs All N1)"),
    ("source_matched_pooled", "Hard Slice: Source-Matched Pooled"),
    ("pypi", "Hard Slice: PyPI (Probe vs PyPI N1)"),
    ("npm", "Hard Slice: npm (Probe vs npm N1)"),
    ("source_matched_npm", "Hard Slice: Source-Matched npm"),
]
for sc_key, sc_label in hard_scopes:
    hs = r2_data[sc_key].get("hard_slice_n1_only", {})
    for m_name in ("B0", "B1", "A0", "A1", "A2", "selected"):
        if m_name not in hs:
            continue
        m = hs[m_name]["metrics"]
        ci = hs[m_name]["ci_95"]
        hard_rows.append(
            {
                "Dataset Mode": "PILOT DATASET",
                "Slice": sc_label,
                "Model": m_name,
                "n": m["n"],
                "n_pos": m["n_pos"],
                "PR-AUC (95% CI)": _fmt_ci(ci, "pr_auc", 3),
                "ROC-AUC (95% CI)": _fmt_ci(ci, "roc_auc", 3),
                "Brier": round(m["brier"], 4),
            }
        )
df_hard = pd.DataFrame(hard_rows)
save_table(
    df_hard,
    "table_hard_slice_n1",
    "Hard slice evaluation: positives vs N1 negatives only",
)
display(Markdown("### PILOT DATASET — Hard Slice (Positives vs N1 Only)"))
display(df_hard)
"""
        )
    )

    cells.append(
        _md(
            """
---

## 8. Stress Split: N4 Recently Published Legitimate Packages

The `stress` split holds newly created real packages (`39` PyPI, `10` npm),
never seen in training, CV, or calibration. We report the false-positive rate
(FPR) of the final saved pooled Model A (`A2`) at `a_review`, `a_high`, and
`0.5`.
"""
        )
    )

    cells.append(
        _code(
            """
stress_rows = []
for sc in ("pooled", "pypi", "npm"):
    st = r2_data["stress_n4"][sc]
    stress_rows.append(
        {
            "Dataset Mode": "PILOT DATASET",
            "Ecosystem Scope": sc,
            "n_stress": st["n"],
            "a_review": round(st["a_review"], 4),
            "FPR @ a_review": round(st["fpr_at_a_review"], 3),
            "a_high": round(st["a_high"], 4),
            "FPR @ a_high": round(st["fpr_at_a_high"], 3),
            "FPR @ 0.50": round(st["fpr_at_0_5"], 3),
            "Mean Score": round(st["mean_score"], 4),
            "Max Score": round(st["max_score"], 4),
        }
    )
df_stress = pd.DataFrame(stress_rows)
save_table(
    df_stress,
    "table_stress_n4",
    "False-positive rates on held-out N4 recent legitimate packages",
)
display(Markdown("### PILOT DATASET — N4 Stress Split Results"))
display(df_stress)
"""
        )
    )

    cells.append(
        _md(
            """
---

## 9. Calibration: Reliability Diagram

Because fewer than 1,000 validation positives are present
($n_{\\text{pos}}=39 < 1000$), Platt sigmoid calibration is used per Assumption
A15. Under weak pooled discrimination at `1.78%` prior, Platt scaling hugs
`~0.0176` (`Brier=0.0175`, `ECE=0.0003`); per-ecosystem models (`PyPI A0`,
`npm A2`) spread probabilities more noticeably across quantile bins.
"""
        )
    )

    cells.append(
        _code(
            """
fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.2), dpi=300)
cal_specs = [
    ("pooled", "selected", "Pooled (selected=A2)"),
    ("pypi", "A0", "PyPI (A0)"),
    ("npm", "A2", "npm (A2)"),
]
for ax, (sk, m_name, title) in zip(axes, cal_specs):
    y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
    p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
    qs = np.unique(np.quantile(p, np.linspace(0.0, 1.0, 6)))
    bin_confs, bin_accs = [], []
    for i in range(len(qs) - 1):
        hi_cond = p <= qs[i + 1] if i == len(qs) - 2 else p < qs[i + 1]
        mask = (p >= qs[i]) & hi_cond
        if np.sum(mask) > 0:
            bin_confs.append(float(np.mean(p[mask])))
            bin_accs.append(float(np.mean(y_t[mask])))
    lim = max(0.05, float(max(bin_confs + bin_accs)) * 1.15) if bin_confs else 0.1
    ax.plot([0, lim], [0, lim], "k--", alpha=0.4, label="Perfect calibration")
    ax.plot(
        bin_confs, bin_accs, "o-", color="#2b6cb0", linewidth=1.8,
        label=f"{m_name} (quantile bins)",
    )
    ece_v = r2_data[sk]["oof_metrics"][m_name]["ece"]
    ax.set_title(f"PILOT DATASET — Reliability\\n{title} (ECE={ece_v:.4f})")
    ax.set_xlabel("Mean Predicted P(H | x)")
    ax.set_ylabel("Empirical Positive Fraction")
    ax.set_xlim(0, lim)
    ax.set_ylim(0, lim)
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
fig.tight_layout()
fig.savefig(OUT_DIR / "fig_calibration.png", dpi=300)
plt.close(fig)
display(Image(filename=str(OUT_DIR / "fig_calibration.png"), width=760))
"""
        )
    )

    cells.append(
        _md(
            """
---

## 10. Error Analysis: Top False Positives, False Negatives, and Char N-Grams

We inspect the 15 highest-scoring negative packages and 15 lowest-scoring
positive packages from pooled OOF predictions, plus the top weighted char
n-grams (`2–5`) learned by `A1`.
"""
        )
    )

    cells.append(
        _code(
            """
df_fp = pd.DataFrame(r2_data["error_analysis"]["top_false_positives"])
df_fp.insert(0, "Dataset Mode", "PILOT DATASET")
df_fp["prob"] = df_fp["prob"].round(4)
save_table(
    df_fp,
    "table_error_analysis_fp",
    "Top 15 false positives (highest-scored valid packages)",
)
display(Markdown("### PILOT DATASET — Top 15 False Positives"))
display(df_fp)

df_fn = pd.DataFrame(r2_data["error_analysis"]["top_false_negatives"])
df_fn.insert(0, "Dataset Mode", "PILOT DATASET")
df_fn["prob"] = df_fn["prob"].round(4)
save_table(
    df_fn,
    "table_error_analysis_fn",
    "Top 15 false negatives (lowest-scored hallucinated packages)",
)
display(Markdown("### PILOT DATASET — Top 15 False Negatives"))
display(df_fn)

pos_ng = r2_data["top_ngrams"]["top_positive_hallucination_ngrams"]
neg_ng = r2_data["top_ngrams"]["top_negative_real_ngrams"]
ng_rows = []
for i in range(max(len(pos_ng), len(neg_ng))):
    ng_rows.append(
        {
            "Dataset Mode": "PILOT DATASET",
            "Rank": i + 1,
            "Pos N-Gram (Hallucinated)": pos_ng[i]["ngram"] if i < len(pos_ng) else "",
            "Pos Weight": round(pos_ng[i]["weight"], 3) if i < len(pos_ng) else None,
            "Neg N-Gram (Real)": neg_ng[i]["ngram"] if i < len(neg_ng) else "",
            "Neg Weight": round(neg_ng[i]["weight"], 3) if i < len(neg_ng) else None,
        }
    )
df_ng = pd.DataFrame(ng_rows)
save_table(
    df_ng,
    "table_top_ngrams",
    "Top 15 positive and negative char n-gram weights (A1)",
)
display(Markdown("### PILOT DATASET — Top Weighted Character N-Grams (A1)"))
display(df_ng)
"""
        )
    )

    cells.append(
        _md(
            """
---

## 11. Ablations

Starting from the selected pooled architecture (`A2`), each ablation disables
one feature group under the identical 5-fold nested `StratifiedGroupKFold` CV
protocol. Removing hand features (`ngrams_only`) or token stats slightly
*increases* PR-AUC (`0.020 -> 0.030`), reflecting overfitting when combining 47
dense features on $n_{\\text{pos}}=39$ across two heterogeneous ecosystems.
"""
        )
    )

    cells.append(
        _code(
            """
ab_rows = []
for k, v in r2_data["ablations"].items():
    m = v["metrics"]
    ci = v["ci_95"]
    ab_rows.append(
        {
            "Dataset Mode": "PILOT DATASET",
            "Ablation": k,
            "Description": v["description"],
            "PR-AUC": round(m["pr_auc"], 3),
            "Delta PR-AUC": round(v["delta_pr_auc"], 4),
            "ROC-AUC": round(m["roc_auc"], 3),
            "Delta ROC-AUC": round(v["delta_roc_auc"], 4),
            "Brier": round(m["brier"], 4),
            "PR-AUC 95% CI": _fmt_ci(ci, "pr_auc", 3),
        }
    )
df_ab = pd.DataFrame(ab_rows)
save_table(df_ab, "table_ablations", "Feature ablation study on pooled 5-fold pilot CV")
display(Markdown("### PILOT DATASET — Ablations"))
display(df_ab)

fig, ax = plt.subplots(figsize=(9.5, 4.4), dpi=300)
y_pos = np.arange(len(df_ab))
vals = df_ab["Delta PR-AUC"].values
bar_colors = ["#2f855a" if val >= 0 else "#c53030" for val in vals]
ax.barh(y_pos, vals, color=bar_colors, alpha=0.85)
ax.axvline(0.0, color="black", linewidth=0.9)
ax.set_yticks(y_pos)
ax.set_yticklabels(df_ab["Ablation"].values, fontsize=9)
ax.invert_yaxis()
ax.set_xlabel("Change in OOF PR-AUC vs Full Selected Pooled Model (A2)")
ax.set_title("PILOT DATASET — Feature Group Ablation Impact (Pooled A2)")
ax.grid(axis="x", alpha=0.3)
fig.tight_layout()
fig.savefig(OUT_DIR / "fig_ablation.png", dpi=300)
plt.close(fig)
display(Image(filename=str(OUT_DIR / "fig_ablation.png"), width=740))
"""
        )
    )

    cells.append(
        _md(
            """
---

## 12. R5 Real CLI Demo (`falcon check`) & Research Limitations

### 12.1 Live CLI End-to-End Check Transcript Summary (12 Real Names)
Verbatim outputs from executing `falcon check <name> -e <eco> --no-cache`
(`research/outputs/demo_transcript.txt`). On all 4 `test` positives,
`falcon check` confirmed `not_found` and scored with the active Model A (`A2`,
`0.018`), printing top-3 `A_FEAT_*` evidence items; `fusion_configs` uses A14
placeholder thresholds (`0.50/0.80`), yielding `LOW (NOT_FOUND_LOW_SIGNAL)`. On
the 8 resolving packages (`N2`, `N1`, `N4`), `falcon check` verified `resolves`
and exited `30` (`MODEL_NOT_AVAILABLE`) because Model B training is deferred.
"""
        )
    )

    cells.append(
        _code(
            """
df_demo = pd.DataFrame(
    [
        {
            "Dataset Mode": "PILOT DATASET",
            "Bucket": r["bucket"],
            "Ecosystem": r["ecosystem"],
            "Package Name": r["name"],
            "Exit Code": r["exit_code"],
            "Category": r["category"],
            "One-Line Verdict": r["one_line_verdict"],
            "Evidence": r["evidence"],
        }
        for r in demo_results
    ]
)
save_table(
    df_demo,
    "table_r5_cli_demo",
    "Real falcon check CLI outputs on 12 snapshot packages",
)
display(df_demo)
"""
        )
    )

    cells.append(
        _md(
            """
### 12.2 Limitations (Required Disclosure)
1. **Pilot dataset size:** With `24` PyPI positives and `15` npm positives
   (`< 30` positives/stratum), power is limited and CIs are wide; several
   proposed-vs-baseline comparisons are not statistically significant.
2. **LLM source skew:** `ollama-llama32-1b` generated `38/39` positives (`23`
   PyPI, `15` npm) and `gemini-31-lite` generated `1/39` (`pypi`), while the
   remaining included sources contributed `0`. Source-matched evaluation
   controls for LLM-identity cues.
3. **Ecosystem heterogeneity:** Pooling PyPI and npm reduced PR-AUC (`0.020`)
   vs separate per-ecosystem models (`PyPI A0=0.058`, `npm A2=0.086`,
   `npm B1=0.050`).
4. **Label noise & temporal drift:** A31 `bypass_cache=True` freeze checks
   dropped `0` names, though registries and LLMs evolve continuously.
5. **Name-only ceiling:** Lexical classifiers cannot inspect package source, and
   some LLM hallucinations (`concurrent-futures`, `glob`) are stdlib names
   mis-specified as packages rather than synthetic-looking strings.
6. **Hallucinated $\\neq$ Malicious:** Model A scores resemblance to observed LLM
   hallucinations under the dataset prior (`dataset-calibrated score`), never
   maliciousness or human publication intent.
"""
        )
    )

    cells.append(
        _code(
            """
results_summary_payload = {
    "pilot": bool(r2_data["pilot"]),
    "eval_protocol": r2_data["eval_protocol"],
    "snapshot": dataset_stats["snapshot"],
    "strata_core": dataset_stats["strata_core"],
    "dropped_by_a31_count": dataset_stats["dropped_by_a31_count"],
    "include_b_ref": dataset_stats["include_b_ref"],
    "positive_probe_sources": r2_data["positive_probe_sources"],
    "saved_model_version": r2_data["saved_model_version"],
    "validation_selection": {
        sc_key: r2_data[sc_key]["inner_val_pr_auc_mean"]
        for sc_key, _ in scopes
    },
    "selected_variant_by_scope": {
        sc_key: r2_data[sc_key]["selected_variant_overall"]
        for sc_key, _ in scopes
    },
    "oof_results": {
        sc_key: {
            m: {
                "metrics": {
                    k: v
                    for k, v in r2_data[sc_key]["oof_metrics"][m].items()
                    if k != "metrics_at_0_5"
                },
                "ci_95": r2_data[sc_key]["oof_ci_95"][m],
            }
            for m in ("B0", "B1", "A0", "A1", "A2", "selected")
        }
        for sc_key, _ in scopes
    },
    "comparisons": {sc_key: r2_data[sc_key]["comparisons"] for sc_key, _ in scopes},
    "hard_slice_n1_only": {
        sc_key: r2_data[sc_key]["hard_slice_n1_only"]
        for sc_key, _ in scopes
    },
    "stress_n4": r2_data["stress_n4"],
    "ablations": r2_data["ablations"],
    "r5_demo_summary": [
        {
            "bucket": r["bucket"],
            "ecosystem": r["ecosystem"],
            "name": r["name"],
            "exit_code": r["exit_code"],
            "category": r["category"],
            "one_line_verdict": r["one_line_verdict"],
        }
        for r in demo_results
    ],
}
(OUT_DIR / "results.json").write_text(
    json.dumps(results_summary_payload, indent=2), encoding="utf-8"
)
print(f"Wrote {OUT_DIR / 'results.json'}")
"""
        )
    )

    nb["cells"] = cells
    nb["metadata"] = {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python", "version": "3.13"},
    }
    NB_PATH.write_text(
        nbf.writes(nb), encoding="utf-8"  # type: ignore[no-untyped-call]
    )
    print(f"Created notebook: {NB_PATH}")
    return NB_PATH


if __name__ == "__main__":
    build_notebook()
