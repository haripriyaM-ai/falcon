"""Name-only feature extraction for Model A (TRD §7.2, §7.4, BACKEND_SCHEMA §6.2, R2).

All statistics (N2 popular reference list, token vocabulary log-frequencies, and
real-name means/stds for z-score explanations) are fitted on the TRAIN split
only to prevent data leakage. Zero registry metadata is used.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Sequence

import numpy as np
from rapidfuzz.distance import Levenshtein
from rapidfuzz.process import cdist

from falcon.data.splits import SampleDraft

_TOKEN_SPLIT_RE = re.compile(r"[-_./]+")
_VOWELS = frozenset("aeiou")

B1_FEATURE_NAMES: tuple[str, ...] = (
    "length",
    "digit_count",
    "hyphen_underscore_count",
    "vowel_ratio",
    "nearest_n2_edit_dist",
)

HAND_FEATURE_NAMES: tuple[str, ...] = (
    "length",
    "token_count",
    "hyphen_count",
    "underscore_count",
    "hyphen_underscore_count",
    "digit_count",
    "scope_present",
    "entropy",
    "vowel_ratio",
    "nearest_n2_edit_dist",
    "token_freq_mean",
    "token_freq_min",
    "token_freq_max",
    "unseen_token_fraction",
)

# Mapping from feature key to BACKEND_SCHEMA §6.2 evidence code (TRD §7.4)
FEATURE_TO_EVIDENCE_CODE: dict[str, tuple[str, str]] = {
    "length": ("A_FEAT_LENGTH", "Package name length compared with real packages"),
    "token_count": ("A_FEAT_TOKEN_COUNT", "Token count compared with real packages"),
    "hyphen_count": ("A_FEAT_HYPHEN_COUNT", "Hyphen count compared with real packages"),
    "underscore_count": ("A_FEAT_UNDERSCORE_COUNT", "Underscore count compared with real packages"),
    "digit_count": ("A_FEAT_DIGIT_COUNT", "Digit count compared with real packages"),
    "scope_present": ("A_FEAT_SCOPE_PRESENT", "npm scope presence compared with real packages"),
    "entropy": ("A_FEAT_ENTROPY", "Character entropy compared with real packages"),
    "vowel_ratio": ("A_FEAT_VOWEL_RATIO", "Vowel ratio compared with real packages"),
    "token_freq_mean": (
        "A_FEAT_TOKEN_FREQ_MEAN",
        "Mean token frequency compared with real packages",
    ),
    "token_freq_min": (
        "A_FEAT_TOKEN_FREQ_MIN",
        "Minimum token frequency compared with real packages",
    ),
    "token_freq_max": (
        "A_FEAT_TOKEN_FREQ_MAX",
        "Maximum token frequency compared with real packages",
    ),
    "unseen_token_fraction": (
        "A_FEAT_UNSEEN_TOKEN_FRACTION",
        "Fraction of tokens absent from training real-package vocabulary",
    ),
}


def tokenize_package_name(normalized_name: str, ecosystem: str) -> list[str]:
    """Split a normalized package identifier into non-empty lexical tokens."""
    clean = normalized_name.strip().lower()
    if ecosystem == "npm" and clean.startswith("@"):
        clean = clean[1:]
    parts = [p for p in _TOKEN_SPLIT_RE.split(clean) if p]
    return parts if parts else ([clean] if clean else [])


def _shannon_entropy(text: str) -> float:
    if not text:
        return 0.0
    counts = Counter(text)
    total = float(len(text))
    ent = 0.0
    for c in counts.values():
        p = c / total
        ent -= p * math.log2(p)
    return ent


@dataclass(frozen=True)
class FeatureSpecA:
    """Train-only fitted statistics for deterministic name-only Model A features."""

    ecosystems: list[str]
    n2_popular_by_ecosystem: dict[str, list[str]]
    token_log_df: dict[str, dict[str, float]]
    unseen_floor_log_df: dict[str, float]
    real_means: dict[str, float]
    real_stds: dict[str, float]
    hand_feature_names: list[str]
    b1_feature_names: list[str]
    include_ecosystem_flag: bool = True

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, indent=2)

    @classmethod
    def from_json(cls, payload: str) -> FeatureSpecA:
        data = json.loads(payload)
        return cls(
            ecosystems=list(data["ecosystems"]),
            n2_popular_by_ecosystem={
                str(k): list(v) for k, v in data["n2_popular_by_ecosystem"].items()
            },
            token_log_df={
                str(eco): {str(tok): float(val) for tok, val in tbl.items()}
                for eco, tbl in data["token_log_df"].items()
            },
            unseen_floor_log_df={
                str(k): float(v) for k, v in data["unseen_floor_log_df"].items()
            },
            real_means={str(k): float(v) for k, v in data["real_means"].items()},
            real_stds={str(k): float(v) for k, v in data["real_stds"].items()},
            hand_feature_names=list(data["hand_feature_names"]),
            b1_feature_names=list(data["b1_feature_names"]),
            include_ecosystem_flag=bool(data.get("include_ecosystem_flag", True)),
        )


def _compute_nearest_n2_distances(
    names: Sequence[str],
    ref_names: Sequence[str],
) -> np.ndarray:
    """Compute normalized Levenshtein distance to nearest N2 popular name, excluding self."""
    n = len(names)
    if n == 0:
        return np.zeros(0, dtype=np.float64)
    if not ref_names:
        return np.ones(n, dtype=np.float64)

    refs = list(ref_names)
    mat = cdist(list(names), refs, scorer=Levenshtein.normalized_distance, dtype=np.float32)
    ref_index = {r: idx for idx, r in enumerate(refs)}
    out = np.ones(n, dtype=np.float64)
    for i, name in enumerate(names):
        row = mat[i]
        self_idx = ref_index.get(name)
        if self_idx is not None:
            if len(refs) == 1:
                out[i] = 1.0
                continue
            row = row.copy()
            row[self_idx] = 2.0
        out[i] = float(np.min(row))
    return out


def _extract_single_base(
    normalized_name: str,
    ecosystem: str,
    spec: FeatureSpecA,
    nearest_n2: float,
) -> dict[str, float]:
    n_len = float(len(normalized_name))
    tokens = tokenize_package_name(normalized_name, ecosystem)
    hyphens = float(normalized_name.count("-"))
    underscores = float(normalized_name.count("_"))
    digits = float(sum(1 for ch in normalized_name if ch.isdigit()))
    vowels = float(sum(1 for ch in normalized_name.lower() if ch in _VOWELS))
    scope = (
        1.0
        if ecosystem == "npm" and normalized_name.startswith("@") and "/" in normalized_name
        else 0.0
    )

    vocab = spec.token_log_df.get(ecosystem, {})
    floor_val = spec.unseen_floor_log_df.get(ecosystem, -5.0)
    if tokens:
        freqs = [vocab.get(tok, floor_val) for tok in tokens]
        unseen = sum(1 for tok in tokens if tok not in vocab) / float(len(tokens))
        tf_mean = float(sum(freqs) / len(freqs))
        tf_min = float(min(freqs))
        tf_max = float(max(freqs))
    else:
        unseen = 1.0
        tf_mean = floor_val
        tf_min = floor_val
        tf_max = floor_val

    feats: dict[str, float] = {
        "length": n_len,
        "token_count": float(len(tokens)),
        "hyphen_count": hyphens,
        "underscore_count": underscores,
        "hyphen_underscore_count": hyphens + underscores,
        "digit_count": digits,
        "scope_present": scope,
        "entropy": _shannon_entropy(normalized_name),
        "vowel_ratio": vowels / max(1.0, n_len),
        "nearest_n2_edit_dist": float(nearest_n2),
        "token_freq_mean": tf_mean,
        "token_freq_min": tf_min,
        "token_freq_max": tf_max,
        "unseen_token_fraction": float(unseen),
    }
    if spec.include_ecosystem_flag:
        feats["is_npm"] = 1.0 if ecosystem == "npm" else 0.0
    return feats


def extract_name_features(
    normalized_name: str,
    ecosystem: str,
    spec: FeatureSpecA,
) -> dict[str, float]:
    """Extract deterministic name-only features for a single package identifier."""
    refs = spec.n2_popular_by_ecosystem.get(ecosystem, [])
    dists = _compute_nearest_n2_distances([normalized_name], refs)
    return _extract_single_base(normalized_name, ecosystem, spec, float(dists[0]))


def extract_feature_matrix(
    names: Sequence[str],
    ecosystems: Sequence[str],
    spec: FeatureSpecA,
    feature_names: Sequence[str] | None = None,
) -> np.ndarray:
    """Batch-extract ordered dense feature matrix aligned to ``feature_names``."""
    cols = list(feature_names) if feature_names is not None else list(spec.hand_feature_names)
    n = len(names)
    if n == 0:
        return np.zeros((0, len(cols)), dtype=np.float64)

    # Batch nearest-N2 distance computation per ecosystem
    dists = np.ones(n, dtype=np.float64)
    idx_by_eco: dict[str, list[int]] = {}
    for i, eco in enumerate(ecosystems):
        idx_by_eco.setdefault(eco, []).append(i)
    for eco, idxs in idx_by_eco.items():
        eco_names = [names[i] for i in idxs]
        refs = spec.n2_popular_by_ecosystem.get(eco, [])
        eco_dists = _compute_nearest_n2_distances(eco_names, refs)
        for pos, row_idx in enumerate(idxs):
            dists[row_idx] = eco_dists[pos]

    mat = np.zeros((n, len(cols)), dtype=np.float64)
    for i in range(n):
        fdict = _extract_single_base(names[i], ecosystems[i], spec, float(dists[i]))
        for j, col in enumerate(cols):
            mat[i, j] = fdict[col]
    return mat


def fit_feature_spec_a(
    train_samples: Sequence[SampleDraft],
    *,
    ecosystems: Sequence[str] | None = None,
    include_ecosystem_flag: bool = True,
    compute_real_z_stats: bool = True,
) -> FeatureSpecA:
    """Fit FeatureSpecA exclusively on TRAIN split samples (zero val/test/stress leakage)."""
    eco_list = sorted(
        list(ecosystems) if ecosystems is not None else {s.ecosystem for s in train_samples}
    )

    # 1. N2 popular reference list strictly from TRAIN split
    n2_popular: dict[str, list[str]] = {eco: [] for eco in eco_list}
    for s in train_samples:
        if s.ecosystem in n2_popular and s.source_kind == "n2_popular" and s.label == 0:
            n2_popular[s.ecosystem].append(s.normalized_name)
    for eco in n2_popular:
        n2_popular[eco] = sorted(set(n2_popular[eco]))

    # 2. Token log document frequency strictly from TRAIN real names (label == 0)
    token_log_df: dict[str, dict[str, float]] = {}
    unseen_floor: dict[str, float] = {}
    real_names_by_eco: dict[str, list[str]] = {eco: [] for eco in eco_list}
    for s in train_samples:
        if s.ecosystem in real_names_by_eco and s.label == 0:
            real_names_by_eco[s.ecosystem].append(s.normalized_name)

    for eco in eco_list:
        real_names = real_names_by_eco[eco]
        n_docs = len(real_names)
        df_counts: Counter[str] = Counter()
        for nm in real_names:
            for tok in set(tokenize_package_name(nm, eco)):
                df_counts[tok] += 1
        denom = float(n_docs + 1)
        token_log_df[eco] = {
            tok: math.log((cnt + 1.0) / denom) for tok, cnt in sorted(df_counts.items())
        }
        unseen_floor[eco] = math.log(1.0 / max(1.0, denom))

    hand_cols = list(HAND_FEATURE_NAMES)
    if include_ecosystem_flag and "is_npm" not in hand_cols:
        hand_cols.append("is_npm")

    spec_initial = FeatureSpecA(
        ecosystems=eco_list,
        n2_popular_by_ecosystem=n2_popular,
        token_log_df=token_log_df,
        unseen_floor_log_df=unseen_floor,
        real_means={},
        real_stds={},
        hand_feature_names=hand_cols,
        b1_feature_names=list(B1_FEATURE_NAMES),
        include_ecosystem_flag=include_ecosystem_flag,
    )

    # 3. Compute real-name mean & std from TRAIN label==0 for A_FEAT_* z-scores
    real_samples = (
        [s for s in train_samples if s.label == 0 and s.ecosystem in eco_list]
        if compute_real_z_stats
        else []
    )
    if real_samples:
        mat = extract_feature_matrix(
            [s.normalized_name for s in real_samples],
            [s.ecosystem for s in real_samples],
            spec_initial,
            hand_cols,
        )
        means = {col: float(np.mean(mat[:, j])) for j, col in enumerate(hand_cols)}
        stds = {col: float(np.std(mat[:, j])) for j, col in enumerate(hand_cols)}
    else:
        means = {col: 0.0 for col in hand_cols}
        stds = {col: 1.0 for col in hand_cols}

    return FeatureSpecA(
        ecosystems=eco_list,
        n2_popular_by_ecosystem=n2_popular,
        token_log_df=token_log_df,
        unseen_floor_log_df=unseen_floor,
        real_means=means,
        real_stds=stds,
        hand_feature_names=hand_cols,
        b1_feature_names=list(B1_FEATURE_NAMES),
        include_ecosystem_flag=include_ecosystem_flag,
    )


def compute_top_zscore_features(
    feats: dict[str, float],
    spec: FeatureSpecA,
    top_k: int = 3,
) -> list[tuple[str, float, str, str]]:
    """Return top-k features by |z-score| vs train real-name distribution (TRD §7.4)."""
    scored: list[tuple[float, str, float, str, str]] = []
    for fname, (code, desc) in FEATURE_TO_EVIDENCE_CODE.items():
        if fname not in feats:
            continue
        mean = spec.real_means.get(fname, 0.0)
        std = spec.real_stds.get(fname, 1.0)
        z = (feats[fname] - mean) / std if std > 1e-9 else 0.0
        direction = "above" if z >= 0 else "below"
        msg = f"{desc} ({direction} real-name mean, z={z:+.2f})."
        scored.append((abs(z), fname, float(z), code, msg))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [(item[3], item[2], item[1], item[4]) for item in scored[:top_k]]

