"""R2: Train, calibrate, evaluate (pilot 5-fold CV + source-matched + ablations), save Model A."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

# Keep OpenMP single-threaded on Windows for fast deterministic HistGradientBoosting fits
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

from falcon.models.experiment_a import (
    evaluate_pilot_cv,
    evaluate_stress_n4,
    extract_top_weighted_ngrams,
    filter_source_matched_samples,
    load_snapshot_samples,
    train_and_save_final_model_a,
)
from falcon.models.features_a import HAND_FEATURE_NAMES
from falcon.storage.db import get_engine

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "research" / "config.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "research" / "outputs"


def _strip_large_oof(res: dict[str, Any]) -> dict[str, Any]:
    """Keep summary metrics, CIs, comparisons, fold records, and hard slice without giant arrays."""
    return {k: v for k, v in res.items() if k != "oof_predictions"}


def _top_errors(oof: dict[str, Any], top_k: int = 15) -> dict[str, list[dict[str, Any]]]:
    names = oof["names"]
    ecos = oof["ecosystems"]
    kinds = oof["source_kind"]
    llms = oof["source_llm"]
    y_true = oof["y_true"]
    probs = oof["probs"]["selected"]

    fps = []
    fns = []
    for i in range(len(names)):
        rec = {
            "normalized_name": names[i],
            "ecosystem": ecos[i],
            "source_kind": kinds[i],
            "source_llm": llms[i],
            "y_true": int(y_true[i]),
            "prob": float(probs[i]),
        }
        if y_true[i] == 0:
            fps.append(rec)
        else:
            fns.append(rec)

    fps.sort(key=lambda r: -r["prob"])
    fns.sort(key=lambda r: r["prob"])
    return {
        "top_false_positives": fps[:top_k],
        "top_false_negatives": fns[:top_k],
    }


def run_r2(
    config_path: Path = DEFAULT_CONFIG,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    models_dir: Path = REPO_ROOT / "models",
    activate: bool = True,
) -> dict[str, Any]:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    seed = int(cfg.get("seed", 42))
    db_rel = Path(cfg.get("db_path", "var/falcon.db"))
    db_path = db_rel if db_rel.is_absolute() else (REPO_ROOT / db_rel)
    engine = get_engine(db_path)

    snap_id, snap_name, snap_cfg, samples = load_snapshot_samples(engine)
    n1_all_sources = snap_cfg.get("n1_all_sources", {})

    print(f"Loaded snapshot '{snap_name}' (id={snap_id}, pilot={snap_cfg.get('pilot')})")

    # 1. Pooled + Per-Ecosystem 5-fold Pilot CV
    pooled_full = evaluate_pilot_cv(
        samples, ecosystems=("pypi", "npm"), seed=seed, n_bootstrap=1000
    )
    pypi_full = evaluate_pilot_cv(samples, ecosystems=("pypi",), seed=seed, n_bootstrap=1000)
    npm_full = evaluate_pilot_cv(samples, ecosystems=("npm",), seed=seed, n_bootstrap=1000)

    # 2. Source-Matched Evaluation (restrict N1 negatives to same probe sources as positives)
    sm_samples, pos_sources_by_eco = filter_source_matched_samples(samples, n1_all_sources)
    sm_pooled = evaluate_pilot_cv(
        sm_samples, ecosystems=("pypi", "npm"), seed=seed, n_bootstrap=1000
    )
    sm_pypi = evaluate_pilot_cv(sm_samples, ecosystems=("pypi",), seed=seed, n_bootstrap=1000)
    sm_npm = evaluate_pilot_cv(sm_samples, ecosystems=("npm",), seed=seed, n_bootstrap=1000)

    # 3. Train and persist final deployable Model A on core pooled dataset (never touches stress)
    sel_variant = pooled_full["selected_variant_overall"]
    mv_row, bundle, spec, cal_info = train_and_save_final_model_a(
        engine,
        snapshot_id=snap_id,
        samples=samples,
        selected_variant=sel_variant,
        pilot_metrics_summary=pooled_full,
        models_dir=models_dir,
        seed=seed,
        activate=activate,
    )

    # 4. Stress Split (N4 recent packages) false-positive evaluation
    stress_res = evaluate_stress_n4(bundle, spec, samples)

    # 5. Ablations on pooled core using selected architecture
    ablation_specs: list[tuple[str, str, dict[str, Any]]] = [
        ("full_selected", f"Full {sel_variant}", {"variants": (sel_variant,)}),
        (
            "no_ngrams",
            "Remove char n-grams / SVD (hand features only)",
            {"variants": (sel_variant,), "use_ngrams": False},
        ),
        (
            "ngrams_only",
            "Remove all hand features (char n-grams only)",
            {"variants": (sel_variant,), "use_hand_features": False},
        ),
        (
            "no_length",
            "Remove name length feature",
            {"variants": (sel_variant,), "drop_features": ["length"]},
        ),
        (
            "no_punctuation_struct",
            "Remove structural/punctuation counts (tokens, hyphens, underscores, scope, entropy)",
            {
                "variants": (sel_variant,),
                "drop_features": [
                    "token_count",
                    "hyphen_count",
                    "underscore_count",
                    "hyphen_underscore_count",
                    "scope_present",
                    "entropy",
                ],
            },
        ),
        (
            "no_digit_vowel",
            "Remove digit count and vowel ratio",
            {"variants": (sel_variant,), "drop_features": ["digit_count", "vowel_ratio"]},
        ),
        (
            "no_nearest_n2",
            "Remove train-only nearest-N2 edit distance",
            {"variants": (sel_variant,), "drop_features": ["nearest_n2_edit_dist"]},
        ),
        (
            "no_token_stats",
            "Remove train-only token frequency stats",
            {
                "variants": (sel_variant,),
                "drop_features": [
                    "token_freq_mean",
                    "token_freq_min",
                    "token_freq_max",
                    "unseen_token_fraction",
                ],
            },
        ),
    ]

    ablation_results: dict[str, Any] = {}
    base_metrics = None
    for ab_key, ab_desc, kwargs in ablation_specs:
        if sel_variant == "A0" and ab_key == "no_ngrams":
            # Identical to full A0
            ab_res = ablation_results["full_selected"]
            ablation_results[ab_key] = {**ab_res, "description": ab_desc}
            continue
        cv_res = evaluate_pilot_cv(
            samples, ecosystems=("pypi", "npm"), seed=seed, n_bootstrap=1000, **kwargs
        )
        m = cv_res["oof_metrics"][sel_variant]
        ci = cv_res["oof_ci_95"][sel_variant]
        if base_metrics is None:
            base_metrics = m
        ablation_results[ab_key] = {
            "description": ab_desc,
            "metrics": m,
            "ci_95": ci,
            "delta_pr_auc": float(m["pr_auc"] - base_metrics["pr_auc"]),
            "delta_roc_auc": float(m["roc_auc"] - base_metrics["roc_auc"]),
            "delta_brier": float(m["brier"] - base_metrics["brier"]),
        }

    # 6. Error analysis & top-weighted n-grams
    error_analysis = _top_errors(pooled_full["oof_predictions"], top_k=15)
    top_ngrams = extract_top_weighted_ngrams(samples, ecosystems=("pypi", "npm"), seed=seed)

    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "pilot": bool(snap_cfg.get("pilot", False)),
        "eval_protocol": snap_cfg.get("eval_protocol", "5-fold_StratifiedGroupKFold"),
        "snapshot": {"id": snap_id, "name": snap_name},
        "seed": seed,
        "hand_features": list(HAND_FEATURE_NAMES),
        "positive_probe_sources": pos_sources_by_eco,
        "saved_model_version": {
            "id": mv_row.id,
            "version": mv_row.version,
            "variant": mv_row.variant,
            "artifact_dir": mv_row.artifact_dir,
            "artifact_sha256": mv_row.artifact_sha256,
            "feature_spec_sha256": mv_row.feature_spec_sha256,
            "calibration": cal_info,
        },
        "pooled": pooled_full,
        "pypi": pypi_full,
        "npm": npm_full,
        "source_matched_pooled": sm_pooled,
        "source_matched_pypi": sm_pypi,
        "source_matched_npm": sm_npm,
        "stress_n4": stress_res,
        "ablations": ablation_results,
        "error_analysis": error_analysis,
        "top_ngrams": top_ngrams,
    }

    r2_path = output_dir / "r2_experiment_full.json"
    r2_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    print("\n=== PILOT DATASET — R2 Summary ===")
    print(f"Selected pooled variant: {sel_variant} (saved model_versions.id={mv_row.id})")
    for scope in ("pooled", "pypi", "npm", "source_matched_pooled"):
        m = payload[scope]["oof_metrics"]["selected"]
        ci = payload[scope]["oof_ci_95"]["selected"]["pr_auc"]
        print(
            f"[{scope}] n={m['n']} pos={m['n_pos']} | "
            f"PR-AUC={m['pr_auc']:.3f} [{ci['ci_low']:.3f}, {ci['ci_high']:.3f}] | "
            f"ROC-AUC={m['roc_auc']:.3f} | Brier={m['brier']:.4f}"
        )
    print(f"Saved: {r2_path}")
    return payload


if __name__ == "__main__":
    run_r2()
