"""Dataset splitting and leakage checks for Falcon (TRD §12.2, BACKEND_SCHEMA §2.3, §9.3, P6-T4)."""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Sequence

from sqlalchemy import Engine

from falcon.data.sources import SourceCandidate


class StratumTooSmallError(ValueError):
    """Raised when any (label x ecosystem) stratum has fewer samples than min_stratum_size."""


class SplitLeakageError(RuntimeError):
    """Raised when group_key or stress-split leakage is detected."""


@dataclass(frozen=True)
class SampleDraft:
    """In-memory dataset sample row ready for canonical CSV hashing and atomic DB insert."""

    role: str
    ecosystem: str
    normalized_name: str
    group_key: str
    label: int
    source_kind: str
    source_llm_id: int | None
    source_llm_name: str
    split: str
    collected_at: str


@dataclass(frozen=True)
class RoleASplitResult:
    """Output of assigning grouped stratified splits to Role A candidates."""

    samples: list[SampleDraft]
    stratum_counts: dict[str, int]
    smallest_stratum_size: int
    pilot: bool
    dropped_stress_collisions: int


def compute_group_key(normalized_name: str) -> str:
    """Collapse separator characters '-', '_', '.' per BACKEND_SCHEMA §2.3 & A8."""
    return normalized_name.replace("-", "").replace("_", "").replace(".", "")


def assign_role_a_splits(
    candidates: Sequence[SourceCandidate],
    *,
    seed: int = 42,
    min_stratum_size: int = 20,
    ecosystems: Sequence[str] = ("pypi", "npm"),
    train_ratio: float = 0.70,
    val_ratio: float = 0.15,
    test_ratio: float = 0.15,
    llm_names_by_id: dict[int, str] | None = None,
) -> RoleASplitResult:
    """Assign grouped 70/15/15 splits stratified by (label, ecosystem) and stress split for N4.

    - N4 (``source_kind == 'n4_recent'``) rows receive ``split = 'stress'``.
    - No ``(ecosystem, group_key)`` spans multiple splits across ``train/val/test`` or leaks
      between ``stress`` and ``train/val/test``.
    - Raises ``StratumTooSmallError`` if any ``(label, ecosystem)`` stratum among non-stress
      samples is smaller than ``min_stratum_size`` (A45).
    """
    if min_stratum_size < 1:
        raise ValueError(f"min_stratum_size must be >= 1, got {min_stratum_size}")
    if abs((train_ratio + val_ratio + test_ratio) - 1.0) > 1e-6:
        raise ValueError("train_ratio + val_ratio + test_ratio must equal 1.0")

    names_map = llm_names_by_id or {}
    core_cands: list[SourceCandidate] = []
    stress_cands: list[SourceCandidate] = []
    for c in candidates:
        if c.role != "A":
            continue
        if c.source_kind == "n4_recent":
            stress_cands.append(c)
        else:
            core_cands.append(c)

    # Check (label x ecosystem) stratum counts BEFORE splitting (A45)
    stratum_counts: dict[str, int] = {}
    shortfalls: list[str] = []
    for eco in ecosystems:
        for lbl in (1, 0):
            cnt = sum(1 for c in core_cands if c.ecosystem.value == eco and c.label == lbl)
            stratum_counts[f"{eco}:{lbl}"] = cnt
            if cnt < min_stratum_size:
                shortfalls.append(
                    f"{eco} label={lbl}: have {cnt}, need {min_stratum_size} "
                    f"(shortfall {min_stratum_size - cnt})"
                )

    smallest = min(stratum_counts.values()) if stratum_counts else 0
    if shortfalls:
        raise StratumTooSmallError(
            "Dataset build aborted (Rule A45, min_stratum_size="
            f"{min_stratum_size}): " + "; ".join(shortfalls)
        )

    # Group non-stress candidates by (ecosystem, group_key)
    groups_by_key: dict[tuple[str, str], list[SourceCandidate]] = {}
    for c in core_cands:
        gk = compute_group_key(c.normalized_name)
        groups_by_key.setdefault((c.ecosystem.value, gk), []).append(c)

    # Partition groups into strata (ecosystem, group_label) sorted deterministically
    strata_groups: dict[tuple[str, int], list[tuple[str, list[SourceCandidate]]]] = {}
    for (eco_val, gk), grp in sorted(groups_by_key.items(), key=lambda kv: kv[0]):
        grp_label = max(item.label for item in grp)
        strata_groups.setdefault((eco_val, grp_label), []).append((gk, grp))

    rng = random.Random(seed)
    drafts: list[SampleDraft] = []
    core_group_keys: set[tuple[str, str]] = set(groups_by_key.keys())

    for (eco_val, _lbl), grp_items in sorted(strata_groups.items()):
        ordered = list(grp_items)
        rng.shuffle(ordered)
        n = len(ordered)
        if n >= 3:
            n_val = max(1, round(n * val_ratio))
            n_test = max(1, round(n * test_ratio))
            while n_val + n_test >= n:
                if n_test > 1:
                    n_test -= 1
                elif n_val > 1:
                    n_val -= 1
                else:
                    break
            n_train = n - n_val - n_test
        elif n == 2:
            n_train, n_val, n_test = 1, 0, 1
        else:
            n_train, n_val, n_test = 1, 0, 0

        for idx, (gk, grp) in enumerate(ordered):
            if idx < n_train:
                split_name = "train"
            elif idx < n_train + n_val:
                split_name = "val"
            else:
                split_name = "test"
            for c in sorted(grp, key=lambda x: x.normalized_name):
                llm_name = (
                    names_map.get(c.source_llm_id, "")
                    if c.source_llm_id is not None
                    else ""
                )
                drafts.append(
                    SampleDraft(
                        role="A",
                        ecosystem=eco_val,
                        normalized_name=c.normalized_name,
                        group_key=gk,
                        label=c.label,
                        source_kind=c.source_kind,
                        source_llm_id=c.source_llm_id,
                        source_llm_name=llm_name,
                        split=split_name,
                        collected_at=c.collected_at,
                    )
                )

    # Assign N4 candidates to 'stress', skipping any group_key already in train/val/test
    dropped_stress_collisions = 0
    seen_stress: set[tuple[str, str]] = set()
    for c in sorted(stress_cands, key=lambda x: (x.ecosystem.value, x.normalized_name)):
        eco_val = c.ecosystem.value
        gk = compute_group_key(c.normalized_name)
        if (eco_val, gk) in core_group_keys or (eco_val, c.normalized_name) in seen_stress:
            dropped_stress_collisions += 1
            continue
        seen_stress.add((eco_val, c.normalized_name))
        drafts.append(
            SampleDraft(
                role="A",
                ecosystem=eco_val,
                normalized_name=c.normalized_name,
                group_key=gk,
                label=0,
                source_kind="n4_recent",
                source_llm_id=None,
                source_llm_name="",
                split="stress",
                collected_at=c.collected_at,
            )
        )

    check_in_memory_leakage(drafts)
    pilot = smallest < 20
    return RoleASplitResult(
        samples=drafts,
        stratum_counts=stratum_counts,
        smallest_stratum_size=smallest,
        pilot=pilot,
        dropped_stress_collisions=dropped_stress_collisions,
    )


def assign_b_ref_splits(
    candidates: Sequence[SourceCandidate],
    *,
    seed: int = 42,
    train_per_ecosystem: int = 20000,
    test_per_ecosystem: int = 5000,
) -> list[SampleDraft]:
    """Assign grouped train/test splits for optional Role B_REF candidates (A35)."""
    by_eco: dict[str, list[SourceCandidate]] = {}
    for c in candidates:
        if c.role == "B_REF":
            by_eco.setdefault(c.ecosystem.value, []).append(c)

    rng = random.Random(seed)
    drafts: list[SampleDraft] = []
    total_target = max(1, train_per_ecosystem + test_per_ecosystem)
    train_frac = train_per_ecosystem / total_target

    for eco_val, eco_cands in sorted(by_eco.items()):
        groups: dict[str, list[SourceCandidate]] = {}
        for c in eco_cands:
            groups.setdefault(compute_group_key(c.normalized_name), []).append(c)
        ordered = sorted(groups.items(), key=lambda kv: kv[0])
        rng.shuffle(ordered)
        n_train = round(len(ordered) * train_frac) if len(ordered) > 1 else len(ordered)
        for idx, (gk, grp) in enumerate(ordered):
            split_name = "train" if idx < n_train else "test"
            for c in sorted(grp, key=lambda x: x.normalized_name):
                drafts.append(
                    SampleDraft(
                        role="B_REF",
                        ecosystem=eco_val,
                        normalized_name=c.normalized_name,
                        group_key=gk,
                        label=0,
                        source_kind="b_reference",
                        source_llm_id=None,
                        source_llm_name="",
                        split=split_name,
                        collected_at=c.collected_at,
                    )
                )
    return drafts


def check_in_memory_leakage(samples: Sequence[SampleDraft]) -> None:
    """Verify zero group_key overlap across train/val/test and stress isolation (AC-13.1)."""
    group_splits: dict[tuple[str, str], set[str]] = {}
    stress_keys: set[tuple[str, str]] = set()
    core_keys: set[tuple[str, str]] = set()

    for s in samples:
        if s.role != "A":
            continue
        key = (s.ecosystem, s.group_key)
        if s.split == "stress":
            if s.source_kind != "n4_recent":
                raise SplitLeakageError(
                    f"Non-N4 sample placed in stress split: {s.ecosystem}:{s.normalized_name}"
                )
            stress_keys.add(key)
        else:
            core_keys.add(key)
            group_splits.setdefault(key, set()).add(s.split)

    cross = [(k, sorted(sp)) for k, sp in group_splits.items() if len(sp) > 1]
    if cross:
        raise SplitLeakageError(f"group_key leakage across train/val/test splits: {cross[:5]}")

    stress_overlap = stress_keys & core_keys
    if stress_overlap:
        raise SplitLeakageError(
            f"stress group_key overlap with train/val/test: {sorted(stress_overlap)[:5]}"
        )


def check_db_split_leakage(engine: Engine, snapshot_id: int) -> int:
    """Run BACKEND_SCHEMA §9.3 leakage query + stress isolation check on persisted snapshot."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """SELECT ecosystem, group_key, COUNT(DISTINCT split) AS n_splits
               FROM dataset_samples
               WHERE snapshot_id = ? AND role = 'A' AND split IN ('train','val','test')
               GROUP BY ecosystem, group_key
               HAVING COUNT(DISTINCT split) > 1""",
            (snapshot_id,),
        )
        cross_rows = cursor.fetchall()

        cursor.execute(
            """SELECT a.ecosystem, a.group_key
               FROM dataset_samples a
               JOIN dataset_samples b
                 ON b.snapshot_id = a.snapshot_id
                AND b.role = 'A'
                AND b.ecosystem = a.ecosystem
                AND b.group_key = a.group_key
               WHERE a.snapshot_id = ? AND a.role = 'A'
                 AND a.split = 'stress' AND b.split IN ('train','val','test')""",
            (snapshot_id,),
        )
        stress_rows = cursor.fetchall()

    return len(cross_rows) + len(stress_rows)

