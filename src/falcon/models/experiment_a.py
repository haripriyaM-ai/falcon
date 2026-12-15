"""Model A training, calibration, baseline comparison, and artifact persistence (R2, TRD §7)."""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import joblib
import numpy as np
from scipy import sparse
from sklearn.decomposition import TruncatedSVD
from sklearn.dummy import DummyClassifier
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.preprocessing import StandardScaler
from sqlalchemy import Engine

from falcon.data.splits import SampleDraft
from falcon.models.features_a import (
    B1_FEATURE_NAMES,
    FeatureSpecA,
    extract_feature_matrix,
    fit_feature_spec_a,
)
from falcon.storage.models import ModelVersionRow

VARIANT_ORDER: tuple[str, ...] = ("B0", "B1", "A0", "A1", "A2")
PROPOSED_VARIANTS: tuple[str, ...] = ("A0", "A1", "A2")


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _prob_to_logit(p: np.ndarray) -> np.ndarray:
    clipped = np.clip(p, 1e-6, 1.0 - 1e-6)
    return np.asarray(np.log(clipped / (1.0 - clipped)), dtype=np.float64)


@dataclass
class FittedVariantPipeline:
    """Trained uncalibrated variant pipeline ready to produce raw scores/probabilities."""

    variant: str
    feature_cols: list[str]
    scaler: StandardScaler | None = None
    vectorizer: TfidfVectorizer | None = None
    svd: TruncatedSVD | None = None
    estimator: Any = None
    use_ngrams: bool = False

    def predict_raw_score(
        self,
        names: Sequence[str],
        ecosystems: Sequence[str],
        spec: FeatureSpecA,
    ) -> np.ndarray:
        """Return continuous uncalibrated log-odds / margin score (or prior prob for B0)."""
        if self.variant == "B0":
            probs = self.estimator.predict_proba(np.zeros((len(names), 1)))[:, 1]
            return np.asarray(probs, dtype=np.float64)

        x_dense = (
            extract_feature_matrix(names, ecosystems, spec, self.feature_cols)
            if self.feature_cols
            else np.zeros((len(names), 0), dtype=np.float64)
        )
        if self.scaler is not None and self.feature_cols:
            x_dense = self.scaler.transform(x_dense)

        if self.variant in ("B1", "A0"):
            if hasattr(self.estimator, "decision_function"):
                return np.asarray(self.estimator.decision_function(x_dense), dtype=np.float64)
            probs = self.estimator.predict_proba(x_dense)[:, 1]
            return _prob_to_logit(probs)

        if self.variant == "A1":
            if self.vectorizer is not None and self.use_ngrams:
                x_ngram = self.vectorizer.transform(list(names))
                x_all = (
                    sparse.hstack([sparse.csr_matrix(x_dense), x_ngram])
                    if self.feature_cols
                    else x_ngram
                )
            else:
                x_all = sparse.csr_matrix(x_dense)
            return np.asarray(self.estimator.decision_function(x_all), dtype=np.float64)

        if self.variant == "A2":
            if self.vectorizer is not None and self.svd is not None and self.use_ngrams:
                x_ngram = self.vectorizer.transform(list(names))
                x_svd = self.svd.transform(x_ngram)
                x_all_dense = np.hstack([x_dense, x_svd]) if self.feature_cols else x_svd
            else:
                x_all_dense = x_dense
            probs = self.estimator.predict_proba(x_all_dense)[:, 1]
            return _prob_to_logit(probs)

        raise ValueError(f"Unknown variant: {self.variant}")


@dataclass
class ProbabilityCalibrator:
    """Sigmoid (Platt) or Isotonic probability calibrator (TRD §7.3, A15)."""

    method: str
    n_val_positives: int
    calibrator: Any = None
    constant_prob: float | None = None

    def predict_proba(self, raw_scores: np.ndarray) -> np.ndarray:
        if self.constant_prob is not None:
            return np.full(len(raw_scores), float(self.constant_prob), dtype=np.float64)
        if self.method == "prior_identity":
            return np.clip(np.asarray(raw_scores, dtype=np.float64), 0.0, 1.0)
        if self.method == "sigmoid":
            probs = self.calibrator.predict_proba(raw_scores.reshape(-1, 1))[:, 1]
            return np.asarray(probs, dtype=np.float64)
        if self.method == "isotonic":
            probs = self.calibrator.predict(raw_scores)
            return np.clip(np.asarray(probs, dtype=np.float64), 0.0, 1.0)
        raise ValueError(f"Unsupported calibration method: {self.method}")


@dataclass
class PackagedModelA:
    """Serialized Model A bundle saved to model.joblib."""

    variant: str
    pipeline: FittedVariantPipeline
    calibrator: ProbabilityCalibrator
    a_review: float
    a_high: float
    ecosystems: list[str]
    seed: int

    def predict_proba(
        self,
        names: Sequence[str],
        ecosystems: Sequence[str],
        spec: FeatureSpecA,
    ) -> np.ndarray:
        raw = self.pipeline.predict_raw_score(names, ecosystems, spec)
        return self.calibrator.predict_proba(raw)


def _fit_variant(
    variant: str,
    train_samples: Sequence[SampleDraft],
    spec: FeatureSpecA,
    *,
    seed: int = 42,
    drop_features: Sequence[str] | None = None,
    use_ngrams: bool = True,
    use_hand_features: bool = True,
) -> FittedVariantPipeline:
    names = [s.normalized_name for s in train_samples]
    ecosystems = [s.ecosystem for s in train_samples]
    y = np.asarray([s.label for s in train_samples], dtype=np.int64)

    if variant == "B0":
        est = DummyClassifier(strategy="prior")
        est.fit(np.zeros((len(y), 1)), y)
        return FittedVariantPipeline(variant="B0", feature_cols=[], estimator=est)

    drop_set = set(drop_features or ())
    if not use_hand_features:
        feature_cols: list[str] = []
    elif variant == "B1":
        feature_cols = [c for c in B1_FEATURE_NAMES if c in spec.hand_feature_names]
    else:
        feature_cols = [c for c in spec.hand_feature_names if c not in drop_set]

    scaler: StandardScaler | None = None
    if feature_cols:
        x_dense = extract_feature_matrix(names, ecosystems, spec, feature_cols)
        scaler = StandardScaler()
        x_dense = scaler.fit_transform(x_dense)
    else:
        x_dense = np.zeros((len(names), 0), dtype=np.float64)

    if variant in ("B1", "A0"):
        cw = None if variant == "B1" else "balanced"
        est = LogisticRegression(max_iter=1000, class_weight=cw, C=1.0, random_state=seed)
        est.fit(x_dense, y)
        return FittedVariantPipeline(
            variant=variant,
            feature_cols=feature_cols,
            scaler=scaler,
            estimator=est,
        )

    vec: TfidfVectorizer | None = None
    x_ngram = None
    if variant in ("A1", "A2") and use_ngrams:
        min_df = 2 if len(names) >= 100 else 1
        vec = TfidfVectorizer(
            analyzer="char_wb", ngram_range=(2, 5), min_df=min_df, sublinear_tf=True
        )
        try:
            x_ngram = vec.fit_transform(names)
            if x_ngram.shape[1] == 0:
                raise ValueError("empty vocab")
        except ValueError:
            vec = TfidfVectorizer(
                analyzer="char_wb", ngram_range=(2, 5), min_df=1, sublinear_tf=True
            )
            x_ngram = vec.fit_transform(names)

    if variant == "A1":
        if x_ngram is not None:
            x_all = (
                sparse.hstack([sparse.csr_matrix(x_dense), x_ngram])
                if feature_cols
                else x_ngram
            )
        else:
            x_all = sparse.csr_matrix(x_dense)
        est = LogisticRegression(
            max_iter=1000, class_weight="balanced", C=1.0, random_state=seed
        )
        est.fit(x_all, y)
        return FittedVariantPipeline(
            variant="A1",
            feature_cols=feature_cols,
            scaler=scaler,
            vectorizer=vec,
            estimator=est,
            use_ngrams=use_ngrams,
        )

    if variant == "A2":
        svd: TruncatedSVD | None = None
        if x_ngram is not None and x_ngram.shape[1] >= 2 and x_ngram.shape[0] >= 2:
            n_comp = min(32, x_ngram.shape[1] - 1, x_ngram.shape[0] - 1)
            if n_comp >= 1:
                svd = TruncatedSVD(n_components=n_comp, random_state=seed)
                x_svd = svd.fit_transform(x_ngram)
                x_all_dense = np.hstack([x_dense, x_svd]) if feature_cols else x_svd
            else:
                x_all_dense = x_dense
        else:
            x_all_dense = x_dense
        min_leaf = max(2, min(10, len(y) // 10))
        est = HistGradientBoostingClassifier(
            max_iter=100,
            max_depth=4,
            learning_rate=0.05,
            min_samples_leaf=min_leaf,
            class_weight="balanced",
            random_state=seed,
        )
        est.fit(x_all_dense, y)
        return FittedVariantPipeline(
            variant="A2",
            feature_cols=feature_cols,
            scaler=scaler,
            vectorizer=vec,
            svd=svd,
            estimator=est,
            use_ngrams=use_ngrams and svd is not None,
        )

    raise ValueError(f"Unsupported variant: {variant}")


def _fit_and_predict_fold_variants(
    variants: Sequence[str],
    train_samples: Sequence[SampleDraft],
    eval_samples: Sequence[SampleDraft],
    spec: FeatureSpecA,
    *,
    seed: int = 42,
    drop_features: Sequence[str] | None = None,
    use_ngrams: bool = True,
    use_hand_features: bool = True,
) -> dict[str, np.ndarray]:
    """Fit requested variants once on train_samples and predict eval_samples."""
    tr_names = [s.normalized_name for s in train_samples]
    tr_ecos = [s.ecosystem for s in train_samples]
    ev_names = [s.normalized_name for s in eval_samples]
    ev_ecos = [s.ecosystem for s in eval_samples]
    y_tr = np.asarray([s.label for s in train_samples], dtype=np.int64)

    drop_set = set(drop_features or ())
    need_hand = use_hand_features and any(v != "B0" for v in variants)
    col_to_idx = {c: i for i, c in enumerate(spec.hand_feature_names)}
    if need_hand:
        x_tr_full = extract_feature_matrix(tr_names, tr_ecos, spec, spec.hand_feature_names)
        x_ev_full = extract_feature_matrix(ev_names, ev_ecos, spec, spec.hand_feature_names)
    else:
        x_tr_full = np.zeros((len(tr_names), 0), dtype=np.float64)
        x_ev_full = np.zeros((len(ev_names), 0), dtype=np.float64)

    need_ngram = use_ngrams and any(v in ("A1", "A2") for v in variants)
    x_ng_tr = None
    x_ng_ev = None
    if need_ngram:
        min_df = 2 if len(tr_names) >= 100 else 1
        vec = TfidfVectorizer(
            analyzer="char_wb", ngram_range=(2, 5), min_df=min_df, sublinear_tf=True
        )
        try:
            x_ng_tr = vec.fit_transform(tr_names)
            if x_ng_tr.shape[1] == 0:
                raise ValueError("empty vocab")
        except ValueError:
            vec = TfidfVectorizer(
                analyzer="char_wb", ngram_range=(2, 5), min_df=1, sublinear_tf=True
            )
            x_ng_tr = vec.fit_transform(tr_names)
        x_ng_ev = vec.transform(ev_names)

    out: dict[str, np.ndarray] = {}
    for v in variants:
        if v == "B0":
            est_b0 = DummyClassifier(strategy="prior")
            est_b0.fit(np.zeros((len(y_tr), 1)), y_tr)
            out[v] = np.asarray(
                est_b0.predict_proba(np.zeros((len(ev_names), 1)))[:, 1], dtype=np.float64
            )
            continue

        if not use_hand_features:
            fcols: list[str] = []
        elif v == "B1":
            fcols = [c for c in B1_FEATURE_NAMES if c in col_to_idx]
        else:
            fcols = [c for c in spec.hand_feature_names if c not in drop_set]

        if fcols:
            idxs = [col_to_idx[c] for c in fcols]
            scaler = StandardScaler()
            x_tr_d = scaler.fit_transform(x_tr_full[:, idxs])
            x_ev_d = scaler.transform(x_ev_full[:, idxs])
        else:
            x_tr_d = np.zeros((len(tr_names), 0), dtype=np.float64)
            x_ev_d = np.zeros((len(ev_names), 0), dtype=np.float64)

        if v in ("B1", "A0"):
            cw = None if v == "B1" else "balanced"
            est_lr = LogisticRegression(
                max_iter=1000, class_weight=cw, C=1.0, random_state=seed
            )
            est_lr.fit(x_tr_d, y_tr)
            out[v] = np.asarray(est_lr.decision_function(x_ev_d), dtype=np.float64)
        elif v == "A1":
            if x_ng_tr is not None and x_ng_ev is not None:
                x_tr_all = (
                    sparse.hstack([sparse.csr_matrix(x_tr_d), x_ng_tr]) if fcols else x_ng_tr
                )
                x_ev_all = (
                    sparse.hstack([sparse.csr_matrix(x_ev_d), x_ng_ev]) if fcols else x_ng_ev
                )
            else:
                x_tr_all = sparse.csr_matrix(x_tr_d)
                x_ev_all = sparse.csr_matrix(x_ev_d)
            est_a1 = LogisticRegression(
                max_iter=1000, class_weight="balanced", C=1.0, random_state=seed
            )
            est_a1.fit(x_tr_all, y_tr)
            out[v] = np.asarray(est_a1.decision_function(x_ev_all), dtype=np.float64)
        elif v == "A2":
            if (
                x_ng_tr is not None
                and x_ng_ev is not None
                and x_ng_tr.shape[1] >= 2
                and x_ng_tr.shape[0] >= 2
            ):
                n_comp = min(32, x_ng_tr.shape[1] - 1, x_ng_tr.shape[0] - 1)
                if n_comp >= 1:
                    svd = TruncatedSVD(n_components=n_comp, random_state=seed)
                    x_tr_s = svd.fit_transform(x_ng_tr)
                    x_ev_s = svd.transform(x_ng_ev)
                    x_tr_h = np.hstack([x_tr_d, x_tr_s]) if fcols else x_tr_s
                    x_ev_h = np.hstack([x_ev_d, x_ev_s]) if fcols else x_ev_s
                else:
                    x_tr_h, x_ev_h = x_tr_d, x_ev_d
            else:
                x_tr_h, x_ev_h = x_tr_d, x_ev_d
            min_leaf = max(2, min(10, len(y_tr) // 10))
            est_a2 = HistGradientBoostingClassifier(
                max_iter=100,
                max_depth=4,
                learning_rate=0.05,
                min_samples_leaf=min_leaf,
                class_weight="balanced",
                random_state=seed,
            )
            est_a2.fit(x_tr_h, y_tr)
            probs = est_a2.predict_proba(x_ev_h)[:, 1]
            out[v] = _prob_to_logit(probs)
        else:
            raise ValueError(f"Unsupported variant: {v}")
    return out


def fit_calibrator(raw_val_scores: np.ndarray, y_val: np.ndarray) -> ProbabilityCalibrator:
    """Fit isotonic (if >= 1000 val positives) else Platt sigmoid calibrator (A15)."""
    n_pos = int(np.sum(y_val == 1))
    if len(np.unique(y_val)) < 2:
        return ProbabilityCalibrator(
            method="prior_identity",
            n_val_positives=n_pos,
            constant_prob=float(np.mean(y_val)) if len(y_val) > 0 else 0.5,
        )

    if n_pos >= 1000:
        iso = IsotonicRegression(out_of_bounds="clip")
        iso.fit(raw_val_scores, y_val)
        return ProbabilityCalibrator(method="isotonic", n_val_positives=n_pos, calibrator=iso)

    platt = LogisticRegression(max_iter=1000, C=1e6, random_state=42)
    platt.fit(raw_val_scores.reshape(-1, 1), y_val)
    return ProbabilityCalibrator(method="sigmoid", n_val_positives=n_pos, calibrator=platt)


def fit_thresholds_from_validation(
    y_val: np.ndarray,
    probs_val: np.ndarray,
    *,
    precision_target: float = 0.90,
    recall_target: float = 0.80,
) -> dict[str, Any]:
    """Fit a_review and a_high from validation predictions (TRD §9)."""
    if len(y_val) == 0 or int(np.sum(y_val == 1)) == 0:
        return {"a_review": 0.5, "a_high": 0.8, "high_fallback": True}

    uniq = sorted({float(p) for p in probs_val})
    n_pos = int(np.sum(y_val == 1))

    a_high: float | None = None
    best_f1 = -1.0
    best_f1_thr = 0.8
    for thr in uniq:
        preds = probs_val >= thr
        tp = int(np.sum(preds & (y_val == 1)))
        fp = int(np.sum(preds & (y_val == 0)))
        prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        rec = tp / n_pos if n_pos > 0 else 0.0
        f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0
        if f1 > best_f1:
            best_f1 = f1
            best_f1_thr = thr
        if a_high is None and (tp + fp) > 0 and prec >= precision_target:
            a_high = thr

    high_fallback = False
    if a_high is None:
        a_high = float(np.clip(best_f1_thr, 0.001, 0.99))
        high_fallback = True

    # Highest threshold <= a_high achieving recall >= recall_target (tightest recall threshold)
    a_review: float = uniq[0]
    for thr in sorted((t for t in uniq if t <= a_high), reverse=True):
        preds = probs_val >= thr
        tp = int(np.sum(preds & (y_val == 1)))
        rec = tp / n_pos if n_pos > 0 else 0.0
        if rec >= recall_target:
            a_review = thr
            break

    a_review = float(min(a_review, a_high))
    return {
        "a_review": round(float(a_review), 6),
        "a_high": round(float(a_high), 6),
        "high_fallback": high_fallback,
    }


def compute_ece(y_true: np.ndarray, y_prob: np.ndarray, n_bins: int = 10) -> float:
    """Compute Expected Calibration Error across equal-width bins in [0, 1]."""
    if len(y_true) == 0:
        return 0.0
    bins = np.linspace(0.0, 1.0, n_bins + 1)
    ece = 0.0
    n = float(len(y_true))
    for i in range(n_bins):
        lo, hi = bins[i], bins[i + 1]
        if i == n_bins - 1:
            mask = (y_prob >= lo) & (y_prob <= hi)
        else:
            mask = (y_prob >= lo) & (y_prob < hi)
        cnt = int(np.sum(mask))
        if cnt == 0:
            continue
        acc = float(np.mean(y_true[mask]))
        conf = float(np.mean(y_prob[mask]))
        ece += (cnt / n) * abs(acc - conf)
    return float(ece)


def compute_classification_metrics(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    *,
    threshold: float = 0.5,
) -> dict[str, Any]:
    """Compute PR-AUC, ROC-AUC, Brier, ECE, precision, recall, F1, confusion counts."""
    y_t = np.asarray(y_true, dtype=np.int64)
    y_p = np.clip(np.asarray(y_prob, dtype=np.float64), 0.0, 1.0)
    n = int(len(y_t))
    n_pos = int(np.sum(y_t == 1))
    n_neg = n - n_pos

    if n_pos > 0 and n_neg > 0:
        pr_auc = float(average_precision_score(y_t, y_p))
        roc_auc = float(roc_auc_score(y_t, y_p))
    else:
        pr_auc = float("nan")
        roc_auc = float("nan")

    brier = float(brier_score_loss(y_t, y_p)) if n > 0 else float("nan")
    ece = compute_ece(y_t, y_p)

    preds = (y_p >= threshold).astype(np.int64)
    tp = int(np.sum((preds == 1) & (y_t == 1)))
    fp = int(np.sum((preds == 1) & (y_t == 0)))
    tn = int(np.sum((preds == 0) & (y_t == 0)))
    fn = int(np.sum((preds == 0) & (y_t == 1)))

    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0

    return {
        "n": n,
        "n_pos": n_pos,
        "n_neg": n_neg,
        "threshold": float(threshold),
        "pr_auc": pr_auc,
        "roc_auc": roc_auc,
        "brier": brier,
        "ece": ece,
        "precision": float(prec),
        "recall": float(rec),
        "f1": float(f1),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
    }


def _fast_metrics_numpy(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    *,
    threshold: float = 0.5,
) -> dict[str, float]:
    """Exact tie-safe NumPy implementation of PR-AUC, ROC-AUC, Brier, ECE, and F1."""
    y_t = y_true
    y_p = np.clip(y_prob, 0.0, 1.0)
    n = y_t.size
    n_pos = int(np.sum(y_t == 1))
    n_neg = n - n_pos

    if n_pos > 0 and n_neg > 0:
        order = np.argsort(-y_p, kind="mergesort")
        y_s = y_t[order]
        p_s = y_p[order]
        diff_idx = np.where(np.diff(p_s))[0]
        distinct_idx = np.r_[diff_idx, n - 1]
        tps = np.cumsum(y_s)[distinct_idx]
        fps = (1 + distinct_idx) - tps

        recall_pr = np.r_[0.0, tps / float(n_pos)]
        prec_pr = np.where((tps + fps) > 0, tps / (tps + fps), 0.0)
        pr_auc = float(np.sum((recall_pr[1:] - recall_pr[:-1]) * prec_pr))

        tps_roc = np.r_[0.0, tps]
        fps_roc = np.r_[0.0, fps]
        tpr = tps_roc / float(n_pos)
        fpr = fps_roc / float(n_neg)
        roc_auc = float(np.trapezoid(tpr, fpr))
    else:
        pr_auc = float("nan")
        roc_auc = float("nan")

    brier = float(np.mean((y_p - y_t) ** 2)) if n > 0 else float("nan")
    ece = compute_ece(y_t, y_p)

    preds = y_p >= threshold
    pos_mask = y_t == 1
    tp = int(np.sum(preds & pos_mask))
    fp = int(np.sum(preds & (~pos_mask)))
    fn = n_pos - tp
    prec = tp / (tp + fp) if (tp + fp) > 0 else 0.0
    rec = tp / (tp + fn) if (tp + fn) > 0 else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0

    return {
        "pr_auc": pr_auc,
        "roc_auc": roc_auc,
        "brier": brier,
        "ece": ece,
        "precision": float(prec),
        "recall": float(rec),
        "f1": float(f1),
    }


def bootstrap_metrics_ci(
    y_true: np.ndarray,
    y_prob: np.ndarray,
    *,
    threshold: float = 0.5,
    n_resamples: int = 1000,
    seed: int = 42,
) -> dict[str, dict[str, float]]:
    """Stratified 95% bootstrap confidence intervals preserving class counts per draw."""
    y_t = np.asarray(y_true, dtype=np.int64)
    y_p = np.asarray(y_prob, dtype=np.float64)
    pos_idx = np.where(y_t == 1)[0]
    neg_idx = np.where(y_t == 0)[0]
    if len(pos_idx) == 0 or len(neg_idx) == 0:
        return {}

    rng = np.random.default_rng(seed)
    keys = ("pr_auc", "roc_auc", "brier", "ece", "precision", "recall", "f1")
    samples: dict[str, list[float]] = {k: [] for k in keys}

    for _ in range(n_resamples):
        b_pos = rng.choice(pos_idx, size=len(pos_idx), replace=True)
        b_neg = rng.choice(neg_idx, size=len(neg_idx), replace=True)
        idx = np.concatenate([b_pos, b_neg])
        m = _fast_metrics_numpy(y_t[idx], y_p[idx], threshold=threshold)
        for k in keys:
            val = float(m[k])
            if not math.isnan(val):
                samples[k].append(val)

    point = compute_classification_metrics(y_t, y_p, threshold=threshold)
    cis: dict[str, dict[str, float]] = {}
    for k in keys:
        arr = np.asarray(samples[k], dtype=np.float64)
        if len(arr) == 0:
            continue
        cis[k] = {
            "point": float(point[k]),
            "ci_low": float(np.percentile(arr, 2.5)),
            "ci_high": float(np.percentile(arr, 97.5)),
        }
    return cis


def bootstrap_paired_diff_ci(
    y_true: np.ndarray,
    prob_a: np.ndarray,
    prob_b: np.ndarray,
    *,
    thr_a: float = 0.5,
    thr_b: float = 0.5,
    n_resamples: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """Paired stratified bootstrap CIs for (metric(prob_a) - metric(prob_b))."""
    y_t = np.asarray(y_true, dtype=np.int64)
    pa = np.asarray(prob_a, dtype=np.float64)
    pb = np.asarray(prob_b, dtype=np.float64)
    pos_idx = np.where(y_t == 1)[0]
    neg_idx = np.where(y_t == 0)[0]
    if len(pos_idx) == 0 or len(neg_idx) == 0:
        return {}

    rng = np.random.default_rng(seed)
    keys = ("pr_auc", "roc_auc", "brier", "f1")
    diffs: dict[str, list[float]] = {k: [] for k in keys}

    ma_pt = compute_classification_metrics(y_t, pa, threshold=thr_a)
    mb_pt = compute_classification_metrics(y_t, pb, threshold=thr_b)

    for _ in range(n_resamples):
        b_pos = rng.choice(pos_idx, size=len(pos_idx), replace=True)
        b_neg = rng.choice(neg_idx, size=len(neg_idx), replace=True)
        idx = np.concatenate([b_pos, b_neg])
        ma = _fast_metrics_numpy(y_t[idx], pa[idx], threshold=thr_a)
        mb = _fast_metrics_numpy(y_t[idx], pb[idx], threshold=thr_b)
        for k in keys:
            da, db = float(ma[k]), float(mb[k])
            if not (math.isnan(da) or math.isnan(db)):
                diffs[k].append(da - db)

    out: dict[str, Any] = {}
    for k in keys:
        arr = np.asarray(diffs[k], dtype=np.float64)
        if len(arr) == 0:
            continue
        lo = float(np.percentile(arr, 2.5))
        hi = float(np.percentile(arr, 97.5))
        sig = bool(hi < 0.0 or lo > 0.0)
        rel = (
            float((ma_pt[k] - mb_pt[k]) / mb_pt[k])
            if abs(float(mb_pt[k])) > 1e-12
            else None
        )
        out[k] = {
            "abs_diff": float(ma_pt[k] - mb_pt[k]),
            "rel_diff": rel,
            "ci_low": lo,
            "ci_high": hi,
            "significant_95": sig,
        }
    return out


def _select_best_proposed(val_pr_auc_by_variant: dict[str, float]) -> str:
    """Select best among A0, A1, A2 by validation PR-AUC; ties favour simpler variant."""
    best_v = PROPOSED_VARIANTS[0]
    best_score = -1.0
    for v in PROPOSED_VARIANTS:
        sc = val_pr_auc_by_variant.get(v, -1.0)
        if math.isnan(sc):
            sc = -1.0
        if sc > best_score + 1e-12:
            best_score = sc
            best_v = v
    return best_v


def load_snapshot_samples(
    engine: Engine,
    *,
    snapshot_name: str | None = None,
) -> tuple[int, str, dict[str, Any], list[SampleDraft]]:
    """Load Role A samples and snapshot metadata from falcon.db."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        if snapshot_name is not None:
            cursor.execute(
                """SELECT id, name, config_json FROM dataset_snapshots WHERE name = ?""",
                (snapshot_name,),
            )
        else:
            cursor.execute(
                """SELECT id, name, config_json FROM dataset_snapshots
                   ORDER BY id DESC LIMIT 1"""
            )
        snap = cursor.fetchone()
        if not snap:
            raise ValueError("No dataset snapshot found in database.")
        snap_id, snap_name, cfg_raw = int(snap[0]), str(snap[1]), json.loads(snap[2])

        cursor.execute(
            """SELECT s.role, s.ecosystem, s.normalized_name, s.group_key, s.label,
                      s.source_kind, s.source_llm_id, COALESCE(ls.name, ''), s.split,
                      s.collected_at
               FROM dataset_samples s
               LEFT JOIN llm_sources ls ON ls.id = s.source_llm_id
               WHERE s.snapshot_id = ? AND s.role = 'A'
               ORDER BY s.id ASC""",
            (snap_id,),
        )
        drafts = [
            SampleDraft(
                role=r[0],
                ecosystem=r[1],
                normalized_name=r[2],
                group_key=r[3],
                label=int(r[4]),
                source_kind=r[5],
                source_llm_id=int(r[6]) if r[6] is not None else None,
                source_llm_name=str(r[7]),
                split=r[8],
                collected_at=str(r[9]),
            )
            for r in cursor.fetchall()
        ]
    return snap_id, snap_name, cfg_raw, drafts


def filter_source_matched_samples(
    samples: Sequence[SampleDraft],
    n1_all_sources: dict[str, list[str]] | None = None,
) -> tuple[list[SampleDraft], dict[str, list[str]]]:
    """Restrict N1 negatives per ecosystem to the same probe sources that produced positives."""
    pos_sources_by_eco: dict[str, set[str]] = {}
    for s in samples:
        if s.label == 1 and s.source_kind == "probe" and s.source_llm_name:
            pos_sources_by_eco.setdefault(s.ecosystem, set()).add(s.source_llm_name)

    all_src_map = n1_all_sources or {}
    filtered: list[SampleDraft] = []
    for s in samples:
        if s.source_kind != "n1_llm_resolving":
            filtered.append(s)
            continue
        allowed = pos_sources_by_eco.get(s.ecosystem, set())
        if not allowed:
            continue
        key = f"{s.ecosystem}:{s.normalized_name}"
        candidate_sources = set(all_src_map.get(key, []))
        if s.source_llm_name:
            candidate_sources.add(s.source_llm_name)
        if candidate_sources & allowed:
            filtered.append(s)

    return filtered, {k: sorted(v) for k, v in sorted(pos_sources_by_eco.items())}


def _inner_cv_oof_raw_and_cal(
    outer_train: Sequence[SampleDraft],
    variants: Sequence[str],
    *,
    ecosystems: Sequence[str],
    include_ecosystem_flag: bool,
    seed: int,
    drop_features: Sequence[str] | None = None,
    use_ngrams: bool = True,
    use_hand_features: bool = True,
) -> tuple[
    dict[str, float],
    dict[str, ProbabilityCalibrator],
    dict[str, dict[str, Any]],
    str,
]:
    """Run inner StratifiedGroupKFold on outer_train to select variant & fit calibrators."""
    y_tr = np.asarray([s.label for s in outer_train], dtype=np.int64)
    groups_tr = np.asarray([f"{s.ecosystem}:{s.group_key}" for s in outer_train])
    strat_tr = np.asarray(
        [
            f"{s.ecosystem}:{s.label}" if include_ecosystem_flag else str(s.label)
            for s in outer_train
        ]
    )

    n_pos = int(np.sum(y_tr == 1))
    n_inner = min(4, max(2, n_pos))
    inner_cv = StratifiedGroupKFold(n_splits=n_inner, shuffle=True, random_state=seed)

    oof_raw: dict[str, np.ndarray] = {
        v: np.zeros(len(outer_train), dtype=np.float64) for v in variants
    }

    for fold_i, (itr_idx, ival_idx) in enumerate(inner_cv.split(outer_train, strat_tr, groups_tr)):
        itr = [outer_train[i] for i in itr_idx]
        ival = [outer_train[i] for i in ival_idx]
        inner_spec = fit_feature_spec_a(
            itr,
            ecosystems=ecosystems,
            include_ecosystem_flag=include_ecosystem_flag,
            compute_real_z_stats=False,
        )
        fold_preds = _fit_and_predict_fold_variants(
            variants,
            itr,
            ival,
            inner_spec,
            seed=seed + fold_i,
            drop_features=drop_features,
            use_ngrams=use_ngrams,
            use_hand_features=use_hand_features,
        )
        for v in variants:
            oof_raw[v][ival_idx] = fold_preds[v]

    val_pr_aucs: dict[str, float] = {}
    calibrators: dict[str, ProbabilityCalibrator] = {}
    thresholds: dict[str, dict[str, Any]] = {}

    for v in variants:
        if v == "B0":
            probs = np.clip(oof_raw[v], 0.0, 1.0)
            calibrators[v] = ProbabilityCalibrator(
                method="prior_identity",
                n_val_positives=n_pos,
            )
            val_pr_aucs[v] = (
                float(average_precision_score(y_tr, probs))
                if len(np.unique(y_tr)) == 2
                else float("nan")
            )
            thresholds[v] = {"a_review": 0.5, "a_high": 0.8, "high_fallback": True}
        else:
            cal = fit_calibrator(oof_raw[v], y_tr)
            probs = cal.predict_proba(oof_raw[v])
            calibrators[v] = cal
            val_pr_aucs[v] = (
                float(average_precision_score(y_tr, probs))
                if len(np.unique(y_tr)) == 2
                else float("nan")
            )
            thresholds[v] = fit_thresholds_from_validation(y_tr, probs)

    best_v = _select_best_proposed({v: val_pr_aucs[v] for v in PROPOSED_VARIANTS if v in variants})
    return val_pr_aucs, calibrators, thresholds, best_v


def evaluate_pilot_cv(
    samples: Sequence[SampleDraft],
    *,
    ecosystems: Sequence[str],
    seed: int = 42,
    n_splits: int = 5,
    n_bootstrap: int = 1000,
    variants: Sequence[str] = VARIANT_ORDER,
    drop_features: Sequence[str] | None = None,
    use_ngrams: bool = True,
    use_hand_features: bool = True,
) -> dict[str, Any]:
    """Run seeded 5-fold nested StratifiedGroupKFold CV over core samples (pilot mode)."""
    core = [
        s for s in samples if s.role == "A" and s.split != "stress" and s.ecosystem in ecosystems
    ]
    include_eco = len(ecosystems) > 1
    y = np.asarray([s.label for s in core], dtype=np.int64)
    groups = np.asarray([f"{s.ecosystem}:{s.group_key}" for s in core])
    strat = np.asarray(
        [f"{s.ecosystem}:{s.label}" if include_eco else str(s.label) for s in core]
    )

    outer_cv = StratifiedGroupKFold(n_splits=n_splits, shuffle=True, random_state=seed)
    oof_probs: dict[str, np.ndarray] = {v: np.zeros(len(core), dtype=np.float64) for v in variants}
    oof_selected = np.zeros(len(core), dtype=np.float64)
    fold_records: list[dict[str, Any]] = []
    val_pr_folds: dict[str, list[float]] = {v: [] for v in variants}

    for fold_idx, (tr_idx, te_idx) in enumerate(outer_cv.split(core, strat, groups)):
        outer_train = [core[i] for i in tr_idx]
        outer_test = [core[i] for i in te_idx]

        # Inner CV on outer_train ONLY -> val PR-AUC, selection, calibrators, thresholds
        val_prs, cals, thrs, selected_v = _inner_cv_oof_raw_and_cal(
            outer_train,
            variants,
            ecosystems=ecosystems,
            include_ecosystem_flag=include_eco,
            seed=seed + 100 * (fold_idx + 1),
            drop_features=drop_features,
            use_ngrams=use_ngrams,
            use_hand_features=use_hand_features,
        )
        for v, score_val in val_prs.items():
            if not math.isnan(score_val):
                val_pr_folds[v].append(score_val)

        # Fit outer_train FeatureSpecA & models, evaluate ONCE on outer_test
        outer_spec = fit_feature_spec_a(
            outer_train,
            ecosystems=ecosystems,
            include_ecosystem_flag=include_eco,
            compute_real_z_stats=False,
        )
        outer_raw = _fit_and_predict_fold_variants(
            variants,
            outer_train,
            outer_test,
            outer_spec,
            seed=seed + fold_idx,
            drop_features=drop_features,
            use_ngrams=use_ngrams,
            use_hand_features=use_hand_features,
        )
        for v in variants:
            oof_probs[v][te_idx] = cals[v].predict_proba(outer_raw[v])

        oof_selected[te_idx] = oof_probs[selected_v][te_idx]
        fold_records.append(
            {
                "fold": fold_idx,
                "n_train": len(outer_train),
                "n_test": len(outer_test),
                "n_test_pos": int(sum(s.label == 1 for s in outer_test)),
                "selected_variant": selected_v,
                "inner_val_pr_auc": val_prs,
                "thresholds_selected": thrs[selected_v],
            }
        )

    # Mean inner-val thresholds per variant across folds for OOF threshold metrics
    mean_val_pr = {
        v: (float(np.mean(val_pr_folds[v])) if val_pr_folds[v] else float("nan"))
        for v in variants
    }
    overall_selected = _select_best_proposed(
        {v: mean_val_pr[v] for v in PROPOSED_VARIANTS if v in mean_val_pr}
    )

    mean_thrs: dict[str, dict[str, float]] = {}
    for v in variants:
        revs = [f["thresholds_selected"]["a_review"] for f in fold_records]
        highs = [f["thresholds_selected"]["a_high"] for f in fold_records]
        mean_thrs[v] = {
            "a_review": float(np.mean(revs)),
            "a_high": float(np.mean(highs)),
        }

    # Evaluate OOF metrics + 95% bootstrap CIs per variant and for nested "selected"
    metrics_by_model: dict[str, Any] = {}
    ci_by_model: dict[str, Any] = {}
    for v in (*variants, "selected"):
        probs = oof_selected if v == "selected" else oof_probs[v]
        thr = (
            mean_thrs[overall_selected]["a_review"]
            if v in ("selected", overall_selected)
            else 0.5
        )
        metrics_by_model[v] = compute_classification_metrics(y, probs, threshold=thr)
        metrics_by_model[v]["metrics_at_0_5"] = compute_classification_metrics(
            y, probs, threshold=0.5
        )
        ci_by_model[v] = bootstrap_metrics_ci(
            y, probs, threshold=thr, n_resamples=n_bootstrap, seed=seed
        )

    # Baseline comparisons (selected and best_proposed vs B0 and B1)
    comparisons: dict[str, Any] = {}
    for prop in dict.fromkeys(("selected", overall_selected)):
        if prop not in oof_probs and prop != "selected":
            continue
        p_prop = oof_selected if prop == "selected" else oof_probs[prop]
        thr_p = mean_thrs[overall_selected]["a_review"]
        for base in ("B0", "B1"):
            if base not in oof_probs:
                continue
            comparisons[f"{prop}_vs_{base}"] = bootstrap_paired_diff_ci(
                y,
                p_prop,
                oof_probs[base],
                thr_a=thr_p,
                thr_b=0.5,
                n_resamples=n_bootstrap,
                seed=seed,
            )

    # Hard slice: positives vs N1 negatives only
    n1_mask = np.asarray([s.label == 1 or s.source_kind == "n1_llm_resolving" for s in core])
    hard_slice: dict[str, Any] = {}
    if int(np.sum(n1_mask)) > 0 and len(np.unique(y[n1_mask])) == 2:
        y_n1 = y[n1_mask]
        for v in (*variants, "selected"):
            probs = (oof_selected if v == "selected" else oof_probs[v])[n1_mask]
            hard_slice[v] = {
                "metrics": compute_classification_metrics(y_n1, probs, threshold=0.5),
                "ci_95": bootstrap_metrics_ci(
                    y_n1, probs, threshold=0.5, n_resamples=n_bootstrap, seed=seed
                ),
            }

    return {
        "ecosystems": list(ecosystems),
        "n_samples": len(core),
        "n_pos": int(np.sum(y == 1)),
        "n_neg": int(np.sum(y == 0)),
        "inner_val_pr_auc_mean": mean_val_pr,
        "selected_variant_overall": overall_selected,
        "fold_records": fold_records,
        "oof_metrics": metrics_by_model,
        "oof_ci_95": ci_by_model,
        "comparisons": comparisons,
        "hard_slice_n1_only": hard_slice,
        "oof_predictions": {
            "names": [s.normalized_name for s in core],
            "ecosystems": [s.ecosystem for s in core],
            "source_kind": [s.source_kind for s in core],
            "source_llm": [s.source_llm_name for s in core],
            "y_true": y.tolist(),
            "probs": {
                **{v: oof_probs[v].tolist() for v in variants},
                "selected": oof_selected.tolist(),
            },
        },
    }


def evaluate_stress_n4(
    model: PackagedModelA,
    spec: FeatureSpecA,
    samples: Sequence[SampleDraft],
) -> dict[str, Any]:
    """Measure false-positive rates of final Model A on N4 recent legitimate packages."""
    stress = [s for s in samples if s.role == "A" and s.split == "stress"]
    out: dict[str, Any] = {}
    for scope_name, eco_filter in (("pooled", None), ("pypi", "pypi"), ("npm", "npm")):
        sub = [s for s in stress if eco_filter is None or s.ecosystem == eco_filter]
        if not sub:
            out[scope_name] = {"n": 0}
            continue
        names = [s.normalized_name for s in sub]
        ecos = [s.ecosystem for s in sub]
        probs = model.predict_proba(names, ecos, spec)
        out[scope_name] = {
            "n": len(sub),
            "fpr_at_a_review": float(np.mean(probs >= model.a_review)),
            "fpr_at_a_high": float(np.mean(probs >= model.a_high)),
            "fpr_at_0_5": float(np.mean(probs >= 0.5)),
            "n_review_or_above": int(np.sum(probs >= model.a_review)),
            "n_high": int(np.sum(probs >= model.a_high)),
            "mean_score": float(np.mean(probs)),
            "median_score": float(np.median(probs)),
            "max_score": float(np.max(probs)),
            "a_review": model.a_review,
            "a_high": model.a_high,
        }
    return out


def extract_top_weighted_ngrams(
    samples: Sequence[SampleDraft],
    *,
    ecosystems: Sequence[str] = ("pypi", "npm"),
    seed: int = 42,
    top_k: int = 15,
) -> dict[str, list[dict[str, Any]]]:
    """Fit A1 on core samples to inspect highest positive/negative char n-gram weights."""
    core = [
        s for s in samples if s.role == "A" and s.split != "stress" and s.ecosystem in ecosystems
    ]
    spec = fit_feature_spec_a(
        core, ecosystems=ecosystems, include_ecosystem_flag=len(ecosystems) > 1
    )
    pipe = _fit_variant("A1", core, spec, seed=seed)
    assert pipe.vectorizer is not None
    vocab_names = pipe.vectorizer.get_feature_names_out()
    coef = pipe.estimator.coef_[0]
    offset = len(pipe.feature_cols)
    ngram_coefs = coef[offset:]
    pairs = [(str(vocab_names[i]), float(ngram_coefs[i])) for i in range(len(vocab_names))]
    pairs_pos = sorted(pairs, key=lambda x: -x[1])[:top_k]
    pairs_neg = sorted(pairs, key=lambda x: x[1])[:top_k]
    return {
        "top_positive_hallucination_ngrams": [
            {"ngram": k, "weight": w} for k, w in pairs_pos
        ],
        "top_negative_real_ngrams": [
            {"ngram": k, "weight": w} for k, w in pairs_neg
        ],
    }


def train_and_save_final_model_a(
    engine: Engine,
    *,
    snapshot_id: int,
    samples: Sequence[SampleDraft],
    selected_variant: str,
    pilot_metrics_summary: dict[str, Any],
    models_dir: Path = Path("models"),
    seed: int = 42,
    activate: bool = True,
    version: str | None = None,
) -> tuple[ModelVersionRow, PackagedModelA, FeatureSpecA, dict[str, Any]]:
    """Train final Model A on core snapshot samples, write artifacts, and register in DB."""
    core = [s for s in samples if s.role == "A" and s.split != "stress"]
    ecosystems = sorted({s.ecosystem for s in core})
    include_eco = len(ecosystems) > 1

    # Fit calibrator and thresholds via inner CV on core (never touching stress)
    _, cals, thrs, _ = _inner_cv_oof_raw_and_cal(
        core,
        [selected_variant],
        ecosystems=ecosystems,
        include_ecosystem_flag=include_eco,
        seed=seed,
    )
    cal = cals[selected_variant]
    thr_info = thrs[selected_variant]

    full_spec = fit_feature_spec_a(core, ecosystems=ecosystems, include_ecosystem_flag=include_eco)
    full_pipe = _fit_variant(selected_variant, core, full_spec, seed=seed)
    bundle = PackagedModelA(
        variant=selected_variant,
        pipeline=full_pipe,
        calibrator=cal,
        a_review=float(thr_info["a_review"]),
        a_high=float(thr_info["a_high"]),
        ecosystems=ecosystems,
        seed=seed,
    )

    created_at = _now_utc()
    ver = version or f"{created_at[:10]}-{uuid.uuid4().hex[:6]}"
    art_rel = Path("a") / ver
    art_dir = models_dir / art_rel
    art_dir.mkdir(parents=True, exist_ok=True)

    model_path = art_dir / "model.joblib"
    spec_path = art_dir / "feature_spec.json"
    cal_path = art_dir / "calibration.json"
    metrics_path = art_dir / "metrics.json"

    joblib.dump(bundle, model_path)
    spec_path.write_text(full_spec.to_json(), encoding="utf-8")

    cal_payload = {
        "method": cal.method,
        "n_val_positives": cal.n_val_positives,
        "a_review": bundle.a_review,
        "a_high": bundle.a_high,
        "high_fallback": bool(thr_info.get("high_fallback", False)),
    }
    cal_path.write_text(json.dumps(cal_payload, sort_keys=True, indent=2), encoding="utf-8")

    pooled_oof = pilot_metrics_summary.get("oof_metrics", {}).get("selected", {})
    metrics_payload = {
        "seed": seed,
        "pilot": True,
        "eval_protocol": "5-fold_StratifiedGroupKFold",
        "selected_variant": selected_variant,
        "selection_metric": "val_pr_auc",
        "validation": {
            "pr_auc": pilot_metrics_summary.get("inner_val_pr_auc_mean", {}).get(selected_variant),
            "roc_auc": pooled_oof.get("roc_auc"),
            "brier": pooled_oof.get("brier"),
            "ece": pooled_oof.get("ece"),
        },
        "test": pooled_oof,
        "calibration": {
            "method": cal.method,
            "n_val_positives": cal.n_val_positives,
        },
        "training": {
            "n_core_total": len(core),
            "n_pos": int(sum(s.label == 1 for s in core)),
            "n_neg": int(sum(s.label == 0 for s in core)),
        },
    }
    metrics_json_str = json.dumps(metrics_payload, sort_keys=True, indent=2)
    metrics_path.write_text(metrics_json_str, encoding="utf-8")

    art_sha = _sha256_file(model_path)
    spec_sha = _sha256_file(spec_path)
    eco_json = json.dumps(ecosystems)
    activated_at = created_at if activate else None
    is_active_int = 1 if activate else 0

    with engine.connect() as conn:
        raw = conn.connection
        cur = raw.cursor()
        try:
            cur.execute("BEGIN")
            if activate:
                cur.execute("UPDATE model_versions SET is_active = 0 WHERE model_type = 'A'")
            cur.execute(
                """INSERT INTO model_versions
                   (model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                    artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                    is_active, created_at, activated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    "A",
                    ver,
                    selected_variant,
                    eco_json,
                    snapshot_id,
                    art_rel.as_posix(),
                    art_sha,
                    spec_sha,
                    seed,
                    metrics_json_str,
                    is_active_int,
                    created_at,
                    activated_at,
                ),
            )
            row_id = int(cur.lastrowid)
            raw.commit()
        except Exception:
            raw.rollback()
            raise

    mv_row = ModelVersionRow(
        id=row_id,
        model_type="A",
        version=ver,
        variant=selected_variant,
        ecosystems_json=eco_json,
        dataset_snapshot_id=snapshot_id,
        artifact_dir=art_rel.as_posix(),
        artifact_sha256=art_sha,
        feature_spec_sha256=spec_sha,
        seed=seed,
        metrics_json=metrics_json_str,
        is_active=is_active_int,
        created_at=created_at,
        activated_at=activated_at,
    )
    return mv_row, bundle, full_spec, cal_payload
