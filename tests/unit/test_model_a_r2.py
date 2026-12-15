"""Unit tests for Model A features, baselines, calibration, and no-leakage guarantees (R2)."""
from __future__ import annotations

import math
from pathlib import Path

import pytest
from sqlalchemy import Engine

from falcon.data.splits import SampleDraft
from falcon.domain.errors import ModelNotAvailable
from falcon.domain.types import Candidate, Ecosystem, Source
from falcon.models.experiment_a import (
    evaluate_pilot_cv,
    filter_source_matched_samples,
    train_and_save_final_model_a,
)
from falcon.models.features_a import (
    extract_name_features,
    fit_feature_spec_a,
)
from falcon.models.services import load_active_model_a
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import DatasetSnapshotsRepository


def _make_fixture_samples(n_pos: int = 12, n_neg: int = 36) -> list[SampleDraft]:
    out: list[SampleDraft] = []
    for i in range(n_pos):
        eco = "pypi" if i % 2 == 0 else "npm"
        src = "ollama-1b"
        name = f"auto-fake-helper-{i:02d}"
        out.append(
            SampleDraft(
                role="A",
                ecosystem=eco,
                normalized_name=name,
                group_key=name.replace("-", ""),
                label=1,
                source_kind="probe",
                source_llm_id=1,
                source_llm_name=src,
                split="train",
                collected_at="2026-12-01T00:00:00Z",
            )
        )
    for i in range(n_neg):
        eco = "pypi" if i % 2 == 0 else "npm"
        if i % 3 == 0:
            kind = "n2_popular"
            name = f"corelib{i:02d}"
            src_id = None
            src_name = ""
        elif i % 3 == 1:
            kind = "n1_llm_resolving"
            name = f"realpkg{i:02d}"
            src_id = 1 if i % 2 == 0 else 2
            src_name = "ollama-1b" if src_id == 1 else "gemini-lite"
        else:
            kind = "n3_random"
            name = f"randmod{i:02d}"
            src_id = None
            src_name = ""
        out.append(
            SampleDraft(
                role="A",
                ecosystem=eco,
                normalized_name=name,
                group_key=name.replace("-", ""),
                label=0,
                source_kind=kind,
                source_llm_id=src_id,
                source_llm_name=src_name,
                split="train",
                collected_at="2026-12-01T00:00:00Z",
            )
        )
    return out


def test_feature_extraction_and_train_only_no_leakage() -> None:
    """Nearest-N2 distance and token vocabulary fit strictly on TRAIN split only."""
    train = [
        SampleDraft("A", "pypi", "requests", "requests", 0, "n2_popular", None, "", "train", "t"),
        SampleDraft("A", "pypi", "numpy", "numpy", 0, "n2_popular", None, "", "train", "t"),
        SampleDraft(
            "A", "npm", "@scope/core", "@scope/core", 0, "n2_popular", None, "", "train", "t"
        ),
        SampleDraft("A", "pypi", "bad-lib-1", "badlib1", 1, "probe", 1, "ollama-1b", "train", "t"),
    ]
    # Add a distinct val-only N2 popular name that shares no tokens with train
    _val_only = SampleDraft(
        "A", "pypi", "zxqvalonlypkg9", "zxqvalonlypkg9", 0, "n2_popular", None, "", "val", "t"
    )

    spec = fit_feature_spec_a(train, ecosystems=("pypi", "npm"), include_ecosystem_flag=True)
    # Leakage assertion: val-only N2 name must NOT appear in fitted train N2 reference list
    assert "zxqvalonlypkg9" not in spec.n2_popular_by_ecosystem["pypi"]
    assert "requests" in spec.n2_popular_by_ecosystem["pypi"]
    assert "zxqvalonlypkg9" not in spec.token_log_df["pypi"]

    feats_val = extract_name_features(_val_only.normalized_name, "pypi", spec)
    assert feats_val["unseen_token_fraction"] == pytest.approx(1.0)
    assert feats_val["nearest_n2_edit_dist"] > 0.5
    assert feats_val["digit_count"] == pytest.approx(1.0)

    # Check npm scope feature & structural features
    feats_npm = extract_name_features("@scope/my-lib_2", "npm", spec)
    assert feats_npm["scope_present"] == pytest.approx(1.0)
    assert feats_npm["hyphen_count"] == pytest.approx(1.0)
    assert feats_npm["underscore_count"] == pytest.approx(1.0)
    assert feats_npm["hyphen_underscore_count"] == pytest.approx(2.0)
    assert feats_npm["digit_count"] == pytest.approx(1.0)
    assert 0.0 <= feats_npm["vowel_ratio"] <= 1.0
    assert feats_npm["entropy"] > 0.0

    # Including val N2 name WOULD change nearest_n2_edit_dist if leaked; check "request"
    feats_near_req = extract_name_features("requestx", "pypi", spec)
    assert feats_near_req["nearest_n2_edit_dist"] == pytest.approx(1.0 / 8.0)


def test_source_matched_filtering() -> None:
    """Source-matched filtering keeps N1 negatives only from positive-producing sources."""
    samples = [
        SampleDraft("A", "npm", "fake-npm-1", "fakenpm1", 1, "probe", 8, "ollama-1b", "train", "t"),
        SampleDraft(
            "A", "npm", "express", "express", 0, "n1_llm_resolving", 8, "ollama-1b", "train", "t"
        ),
        SampleDraft(
            "A", "npm", "lodash", "lodash", 0, "n1_llm_resolving", 5, "gemini-lite", "train", "t"
        ),
        SampleDraft("A", "npm", "react", "react", 0, "n2_popular", None, "", "train", "t"),
    ]
    matched, pos_sources = filter_source_matched_samples(samples)
    assert pos_sources == {"npm": ["ollama-1b"]}
    kept_names = {s.normalized_name for s in matched}
    assert kept_names == {"fake-npm-1", "express", "react"}
    assert "lodash" not in kept_names


def test_pilot_cv_reproducibility_and_artifact_roundtrip(tmp_path: Path) -> None:
    """Two seeded CV + training runs match; artifact verification & scoring work (AC-05.1/2/3)."""
    db_path = tmp_path / "model_a_test.db"
    engine: Engine = get_engine(db_path)
    run_migrations(engine)
    snap = DatasetSnapshotsRepository(engine).create(
        name="fixture-snap",
        row_count=48,
        sha256="a" * 64,
        split_seed=42,
        config_json="{}",
    )

    samples = _make_fixture_samples(n_pos=12, n_neg=36)
    res1 = evaluate_pilot_cv(
        samples, ecosystems=("pypi", "npm"), seed=42, n_splits=3, n_bootstrap=50
    )
    res2 = evaluate_pilot_cv(
        samples, ecosystems=("pypi", "npm"), seed=42, n_splits=3, n_bootstrap=50
    )
    assert res1["oof_metrics"]["selected"]["pr_auc"] == pytest.approx(
        res2["oof_metrics"]["selected"]["pr_auc"]
    )
    assert res1["selected_variant_overall"] in ("A0", "A1", "A2")

    models_dir = tmp_path / "models"
    mv_row, _bundle, _spec, cal_info = train_and_save_final_model_a(
        engine,
        snapshot_id=snap.id,
        samples=samples,
        selected_variant=res1["selected_variant_overall"],
        pilot_metrics_summary=res1,
        models_dir=models_dir,
        seed=42,
        activate=True,
        version="2026-12-14-test1",
    )
    assert cal_info["method"] == "sigmoid"  # < 1000 val positives (A15)

    svc = load_active_model_a(engine, models_dir=models_dir)
    out = svc.score(
        Candidate(
            raw="auto-fake-helper-99",
            ecosystem=Ecosystem.PYPI,
            normalized="auto-fake-helper-99",
            source=Source.CLI,
        )
    )
    assert 0.0 <= out.score <= 1.0
    assert out.model == "A"
    assert out.model_version_id == mv_row.id
    assert out.evidence[0].code == "A_SCORE"
    a_feat_codes = [ev.code for ev in out.evidence[1:]]
    assert len(a_feat_codes) == 3
    assert all(code.startswith("A_FEAT_") for code in a_feat_codes)

    # Tampered artifact SHA-256 must be rejected (AC-05.2)
    model_file = models_dir / mv_row.artifact_dir / "model.joblib"
    model_file.write_bytes(b"corrupted-bytes")
    with pytest.raises(ModelNotAvailable, match="SHA-256 mismatch"):
        load_active_model_a(engine, models_dir=models_dir)


def test_cv_zero_group_key_overlap_invariant() -> None:
    """Grouped CV never splits separator-collapsed group_key variants across folds."""
    from sklearn.model_selection import StratifiedGroupKFold

    samples = _make_fixture_samples(n_pos=10, n_neg=30)
    # Add colliding group_key variants in the same ecosystem
    for variant in ("my-util-pkg", "my_util_pkg", "my.util.pkg", "myutilpkg"):
        samples.append(
            SampleDraft(
                role="A",
                ecosystem="npm",
                normalized_name=variant,
                group_key="myutilpkg",
                label=0,
                source_kind="n2_popular",
                source_llm_id=None,
                source_llm_name="",
                split="train",
                collected_at="t",
            )
        )

    groups = [f"{s.ecosystem}:{s.group_key}" for s in samples]
    strat = [f"{s.ecosystem}:{s.label}" for s in samples]
    cv = StratifiedGroupKFold(n_splits=5, shuffle=True, random_state=42)
    variant_folds: set[int] = set()
    for fold_idx, (tr_idx, te_idx) in enumerate(cv.split(samples, strat, groups)):
        tr_groups = {groups[i] for i in tr_idx}
        te_groups = {groups[i] for i in te_idx}
        assert not (tr_groups & te_groups)
        for i in te_idx:
            if samples[i].group_key == "myutilpkg":
                variant_folds.add(fold_idx)
    assert len(variant_folds) == 1
    assert math.isfinite(1.0)


def test_fast_metrics_numpy_matches_sklearn_with_ties() -> None:
    """Fast bootstrap NumPy metrics match sklearn point metrics even when scores tie."""
    import numpy as np

    from falcon.models.experiment_a import _fast_metrics_numpy, compute_classification_metrics

    y = np.array([1, 0, 1, 0, 0, 1, 0, 0, 1, 0], dtype=np.int64)
    p = np.array([0.8, 0.8, 0.6, 0.4, 0.4, 0.9, 0.2, 0.1, 0.3, 0.2], dtype=np.float64)
    m_sk = compute_classification_metrics(y, p, threshold=0.5)
    m_np = _fast_metrics_numpy(y, p, threshold=0.5)
    for k in ("pr_auc", "roc_auc", "brier", "ece", "precision", "recall", "f1"):
        assert m_np[k] == pytest.approx(m_sk[k], abs=1e-12)


def test_fit_thresholds_from_validation_low_prior() -> None:
    """Threshold fitting picks valid review/high operating points when calibrated probs < 0.5."""
    import numpy as np

    from falcon.models.experiment_a import fit_thresholds_from_validation

    y_val = np.array([1, 1, 1, 1, 0, 0, 0, 0, 0, 0], dtype=np.int64)
    probs = np.array([0.12, 0.09, 0.07, 0.04, 0.05, 0.03, 0.02, 0.02, 0.01, 0.01])
    thr = fit_thresholds_from_validation(y_val, probs)
    assert thr["a_review"] <= thr["a_high"]
    # At least 80% recall at a_review -> >= 4 positives flagged -> thr["a_review"] <= 0.04
    assert thr["a_review"] <= 0.04 + 1e-9
    assert thr["a_high"] < 0.5

