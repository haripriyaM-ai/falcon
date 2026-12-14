"""Dataset builder and atomic snapshot writer (TRD §12.2, BACKEND_SCHEMA §2, P6-T3/T5)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import Engine

from falcon.config import FalconConfig, load_config
from falcon.data.external_import import get_external_staging_dir
from falcon.data.sources import (
    SourceCandidate,
    SourceFetchResult,
    SourceHttpClient,
    fetch_b_reference_candidates,
    fetch_n1_llm_resolving,
    fetch_n2_popular_npm,
    fetch_n2_popular_pypi,
    fetch_n3_random_npm,
    fetch_n3_random_pypi,
    fetch_n4_recent_npm,
    fetch_n4_recent_pypi,
    fetch_probe_positives,
    load_staged_external_sources,
)
from falcon.data.splits import (
    SampleDraft,
    SplitLeakageError,
    assign_b_ref_splits,
    assign_role_a_splits,
    check_db_split_leakage,
)
from falcon.domain.types import Ecosystem, Resolution
from falcon.registry.base import RegistryAdapter
from falcon.registry.cache import CachedRegistryAdapter
from falcon.registry.http import RegistryHttpClient
from falcon.registry.npm import NpmRegistryAdapter
from falcon.registry.pypi import PyPIRegistryAdapter
from falcon.storage.models import DatasetSnapshotRow
from falcon.storage.repositories import LLMSourcesRepository

logger = logging.getLogger(__name__)


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class DoubleCheckReport:
    """Audit record of A31 freeze-time live re-verification for positive candidates."""

    performed_at: str
    checked_count: int
    kept_not_found: list[SourceCandidate]
    dropped_registered: list[dict[str, str]]
    dropped_unavailable: list[dict[str, str]]


@dataclass(frozen=True)
class DatasetBuildSummary:
    """Summary returned after building and atomically persisting a dataset snapshot."""

    snapshot: DatasetSnapshotRow
    pilot: bool
    min_stratum_size: int
    smallest_stratum_size: int
    stratum_counts: dict[str, int]
    dropped_by_a31_count: int
    dropped_unavailable_count: int
    source_availability: dict[str, dict[str, Any]]
    config: dict[str, Any]


def canonical_csv_and_sha256(samples: Sequence[SampleDraft]) -> tuple[str, str]:
    """Serialize snapshot samples to canonical CSV and return (csv_text, sha256).

    Columns: ``role,ecosystem,normalized_name,label,source_kind,source_llm,split``.
    Rows sorted by ``(role, ecosystem, normalized_name)``, UTF-8, LF line endings, no BOM.
    """
    ordered = sorted(samples, key=lambda s: (s.role, s.ecosystem, s.normalized_name))
    buf = io.StringIO(newline="")
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        ["role", "ecosystem", "normalized_name", "label", "source_kind", "source_llm", "split"]
    )
    for s in ordered:
        writer.writerow(
            [
                s.role,
                s.ecosystem,
                s.normalized_name,
                str(s.label),
                s.source_kind,
                s.source_llm_name,
                s.split,
            ]
        )
    csv_text = buf.getvalue()
    digest = hashlib.sha256(csv_text.encode("utf-8")).hexdigest()
    return csv_text, digest


def verify_positives_a31(
    candidates: Sequence[SourceCandidate],
    *,
    registry_adapters: dict[Ecosystem, RegistryAdapter],
) -> DoubleCheckReport:
    """Re-verify positive candidates against live registries with bypass_cache=True (A31)."""
    performed_at = _now_utc()
    kept: list[SourceCandidate] = []
    dropped_registered: list[dict[str, str]] = []
    dropped_unavailable: list[dict[str, str]] = []

    for cand in candidates:
        adapter = registry_adapters.get(cand.ecosystem)
        if adapter is None:
            dropped_unavailable.append(
                {
                    "ecosystem": cand.ecosystem.value,
                    "normalized_name": cand.normalized_name,
                    "source_kind": cand.source_kind,
                    "reason": "missing_adapter",
                }
            )
            continue

        result = adapter.lookup(cand.normalized_name, bypass_cache=True)
        if result.resolution == Resolution.NOT_FOUND:
            kept.append(cand)
        elif result.resolution == Resolution.RESOLVES:
            dropped_registered.append(
                {
                    "ecosystem": cand.ecosystem.value,
                    "normalized_name": cand.normalized_name,
                    "source_kind": cand.source_kind,
                }
            )
        else:
            dropped_unavailable.append(
                {
                    "ecosystem": cand.ecosystem.value,
                    "normalized_name": cand.normalized_name,
                    "source_kind": cand.source_kind,
                    "reason": result.error or "unavailable",
                }
            )

    return DoubleCheckReport(
        performed_at=performed_at,
        checked_count=len(candidates),
        kept_not_found=kept,
        dropped_registered=dropped_registered,
        dropped_unavailable=dropped_unavailable,
    )


def load_included_sources_from_config(config_path: Path | str | None) -> list[str] | None:
    """Load optional ``included_sources`` list from research/config.json."""
    if config_path is None:
        return None
    p = Path(config_path)
    if not p.is_file():
        return None
    data = json.loads(p.read_text(encoding="utf-8"))
    raw = data.get("included_sources")
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    return None


def _build_default_adapters(
    engine: Engine, cfg: FalconConfig
) -> dict[Ecosystem, RegistryAdapter]:
    reg_http = RegistryHttpClient(
        timeout_s=cfg.registry.timeout_s,
        retries=cfg.registry.retries,
        rate_per_s=cfg.registry.rate_per_s,
    )
    return {
        Ecosystem.PYPI: CachedRegistryAdapter(
            PyPIRegistryAdapter(http_client=reg_http),
            engine,
            ttl_resolves_h=cfg.cache.ttl_resolves_h,
            ttl_not_found_h=cfg.cache.ttl_not_found_h,
        ),
        Ecosystem.NPM: CachedRegistryAdapter(
            NpmRegistryAdapter(http_client=reg_http),
            engine,
            ttl_resolves_h=cfg.cache.ttl_resolves_h,
            ttl_not_found_h=cfg.cache.ttl_not_found_h,
        ),
    }


def _dedupe_role_a_candidates(
    positives: Sequence[SourceCandidate],
    negatives_ordered: Sequence[SourceCandidate],
) -> list[SourceCandidate]:
    """Deduplicate Role A candidates by (ecosystem, normalized_name) keeping priority order."""
    by_key: dict[tuple[str, str], SourceCandidate] = {}

    # Priority among positives: probe before external_*
    pos_priority = {"probe": 0, "external_spracklen": 1, "external_depscope": 2}
    for c in sorted(positives, key=lambda x: pos_priority.get(x.source_kind, 9)):
        key = (c.ecosystem.value, c.normalized_name)
        if key not in by_key:
            by_key[key] = c

    # Priority among negatives: N1 (with source_llm_id) > N2 > N3 > N4
    neg_priority = {
        "n1_llm_resolving": 0,
        "n2_popular": 1,
        "n3_random": 2,
        "n4_recent": 3,
    }
    for c in sorted(negatives_ordered, key=lambda x: neg_priority.get(x.source_kind, 9)):
        key = (c.ecosystem.value, c.normalized_name)
        if key not in by_key:
            by_key[key] = c

    return list(by_key.values())


def build_dataset(
    engine: Engine,
    *,
    name: str | None = None,
    seed: int = 42,
    min_stratum_size: int | None = None,
    include_b_ref: bool = False,
    n2_limit: int | None = None,
    n3_limit: int | None = None,
    n4_limit: int | None = None,
    included_sources: Sequence[str] | None = None,
    sources_config_path: Path | str | None = Path("research/config.json"),
    config: FalconConfig | None = None,
    source_http_client: SourceHttpClient | None = None,
    registry_adapters: dict[Ecosystem, RegistryAdapter] | None = None,
    db_path: Path | None = None,
    notes: str | None = None,
) -> DatasetBuildSummary:
    """Build and atomically persist an immutable Falcon dataset snapshot (P6-T3, P6-T4, P6-T5)."""
    cfg = config or load_config()
    eff_min_stratum = (
        min_stratum_size if min_stratum_size is not None else cfg.data.min_stratum_size
    )
    eff_n2 = n2_limit if n2_limit is not None else cfg.data.n2_limit
    eff_n3 = n3_limit if n3_limit is not None else cfg.data.n3_limit
    eff_n4 = n4_limit if n4_limit is not None else cfg.data.n4_limit
    eff_included = (
        list(included_sources)
        if included_sources is not None
        else load_included_sources_from_config(sources_config_path)
    )

    llm_rows = LLMSourcesRepository(engine).list_all()
    llm_names_by_id = {r.id: r.name for r in llm_rows}

    http_client = source_http_client or SourceHttpClient(timeout_s=20.0)
    adapters = registry_adapters or _build_default_adapters(engine, cfg)

    source_availability: dict[str, dict[str, Any]] = {}

    # 1. Positives: DB probes + locally staged external_* lists
    probe_pos_res = fetch_probe_positives(engine, included_sources=eff_included)
    source_availability["probe"] = probe_pos_res.to_config_record()

    resolved_db_path = db_path
    if resolved_db_path is None and engine.url.database and engine.url.database != ":memory:":
        resolved_db_path = Path(engine.url.database)
    staging_dir = get_external_staging_dir(resolved_db_path or Path(cfg.db_path))
    staged_ext_results = load_staged_external_sources(staging_dir)
    raw_positives: list[SourceCandidate] = list(probe_pos_res.candidates)
    for ext_res in staged_ext_results:
        source_availability[ext_res.source_kind] = ext_res.to_config_record()
        raw_positives.extend(ext_res.candidates)

    # Deduplicate raw positives before live A31 check (prefer probe over external)
    dedup_pos_map: dict[tuple[str, str], SourceCandidate] = {}
    for c in raw_positives:
        k = (c.ecosystem.value, c.normalized_name)
        if k not in dedup_pos_map:
            dedup_pos_map[k] = c

    # 2. A31 double-check with bypass_cache=True
    double_check = verify_positives_a31(
        list(dedup_pos_map.values()),
        registry_adapters=adapters,
    )

    # 3. Negatives: N1 (DB), N2 (popular), N3 (random), N4 (recent stress)
    n1_res = fetch_n1_llm_resolving(engine, included_sources=eff_included)
    source_availability["n1_llm_resolving"] = n1_res.to_config_record()

    public_fetches: list[tuple[str, SourceFetchResult]] = [
        (
            "n2_popular_pypi",
            fetch_n2_popular_pypi(
                url=cfg.sources.pypi_n2_popular_url,
                limit=eff_n2,
                http_client=http_client,
            ),
        ),
        (
            "n2_popular_npm",
            fetch_n2_popular_npm(
                search_url=cfg.sources.npm_n2_search_url,
                downloads_url=cfg.sources.npm_n2_downloads_url,
                limit=eff_n2,
                http_client=http_client,
            ),
        ),
        (
            "n3_random_pypi",
            fetch_n3_random_pypi(
                url=cfg.sources.pypi_n3_random_url,
                limit=eff_n3,
                seed=seed,
                http_client=http_client,
            ),
        ),
        (
            "n3_random_npm",
            fetch_n3_random_npm(
                all_docs_url=cfg.sources.npm_n3_all_docs_url,
                fallback_names_url=cfg.sources.npm_n3_fallback_url,
                limit=eff_n3,
                seed=seed,
                http_client=http_client,
            ),
        ),
        (
            "n4_recent_pypi",
            fetch_n4_recent_pypi(
                url=cfg.sources.pypi_n4_recent_url,
                limit=eff_n4,
                http_client=http_client,
            ),
        ),
        (
            "n4_recent_npm",
            fetch_n4_recent_npm(
                changes_url=cfg.sources.npm_n4_recent_url,
                limit=eff_n4,
                http_client=http_client,
            ),
        ),
    ]

    negatives_all: list[SourceCandidate] = list(n1_res.candidates)
    for key, res in public_fetches:
        source_availability[key] = res.to_config_record()
        if res.available:
            negatives_all.extend(res.candidates)

    role_a_candidates = _dedupe_role_a_candidates(double_check.kept_not_found, negatives_all)

    # 4. Split Role A (aborts with StratumTooSmallError if below eff_min_stratum)
    split_res = assign_role_a_splits(
        role_a_candidates,
        seed=seed,
        min_stratum_size=eff_min_stratum,
        ecosystems=("pypi", "npm"),
        llm_names_by_id=llm_names_by_id,
    )

    all_drafts: list[SampleDraft] = list(split_res.samples)

    # 5. Optional B_REF crawl (skipped when include_b_ref=False)
    b_ref_meta: dict[str, Any]
    if include_b_ref:
        b_cands: list[SourceCandidate] = []
        target = cfg.b_reference.train_per_ecosystem + cfg.b_reference.test_per_ecosystem
        for eco in (Ecosystem.PYPI, Ecosystem.NPM):
            b_res = fetch_b_reference_candidates(
                eco, target_count=target, seed=seed, http_client=http_client
            )
            source_availability[f"b_reference_{eco.value}"] = b_res.to_config_record()
            if b_res.available:
                b_cands.extend(b_res.candidates)
        b_drafts = assign_b_ref_splits(
            b_cands,
            seed=seed,
            train_per_ecosystem=cfg.b_reference.train_per_ecosystem,
            test_per_ecosystem=cfg.b_reference.test_per_ecosystem,
        )
        all_drafts.extend(b_drafts)
        b_ref_meta = {
            "included": True,
            "train_per_ecosystem": cfg.b_reference.train_per_ecosystem,
            "test_per_ecosystem": cfg.b_reference.test_per_ecosystem,
            "actual_rows": len(b_drafts),
        }
    else:
        b_ref_meta = {
            "included": False,
            "skipped": True,
            "train_per_ecosystem": cfg.b_reference.train_per_ecosystem,
            "test_per_ecosystem": cfg.b_reference.test_per_ecosystem,
            "actual_rows": 0,
        }

    # 6. Compute canonical CSV SHA-256 and build snapshot config_json
    _, sha256_hex = canonical_csv_and_sha256(all_drafts)
    created_at = _now_utc()
    ts_compact = created_at.replace(":", "").replace("-", "")
    snapshot_name = name or f"falcon-{ts_compact}-{sha256_hex[:8]}"

    present_sources = sorted({s.source_kind for s in all_drafts})
    config_payload: dict[str, Any] = {
        "split": {"train": 0.70, "val": 0.15, "test": 0.15, "stratify_by": ["label", "ecosystem"]},
        "min_stratum_size": eff_min_stratum,
        "smallest_stratum_size": split_res.smallest_stratum_size,
        "pilot": split_res.pilot,
        "eval_protocol": (
            "5-fold_StratifiedGroupKFold" if split_res.pilot else "single_70_15_15"
        ),
        "stratum_counts": split_res.stratum_counts,
        "include_b_ref": include_b_ref,
        "included_sources": eff_included,
        "double_check": {
            "performed_at": double_check.performed_at,
            "checked_count": double_check.checked_count,
            "dropped_registered": len(double_check.dropped_registered),
            "dropped_registered_items": double_check.dropped_registered,
            "dropped_unavailable": len(double_check.dropped_unavailable),
            "dropped_unavailable_items": double_check.dropped_unavailable,
        },
        "dropped_stress_collisions": split_res.dropped_stress_collisions,
        "b_reference": b_ref_meta,
        "limits": {"n2_limit": eff_n2, "n3_limit": eff_n3, "n4_limit": eff_n4},
        "sources": present_sources,
        "source_availability": source_availability,
        "source_urls_verified_on": created_at,
        "n1_all_sources": n1_res.metadata.get("all_source_llms_by_key", {}),
    }
    config_json_str = json.dumps(config_payload, sort_keys=True)

    # 7. Single-transaction atomic insert + SQL §9.3 leakage assertion
    row_count = len(all_drafts)
    with engine.connect() as conn:
        raw_conn = conn.connection
        cursor = raw_conn.cursor()
        try:
            cursor.execute("BEGIN")
            cursor.execute(
                """INSERT INTO dataset_snapshots
                   (name, created_at, row_count, sha256, split_seed, config_json, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (snapshot_name, created_at, row_count, sha256_hex, seed, config_json_str, notes),
            )
            snapshot_id = int(cursor.lastrowid)
            cursor.executemany(
                """INSERT INTO dataset_samples
                   (snapshot_id, role, ecosystem, normalized_name, group_key, label,
                    source_kind, source_llm_id, split, collected_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        snapshot_id,
                        d.role,
                        d.ecosystem,
                        d.normalized_name,
                        d.group_key,
                        d.label,
                        d.source_kind,
                        d.source_llm_id,
                        d.split,
                        d.collected_at,
                    )
                    for d in all_drafts
                ],
            )
            cursor.execute(
                """SELECT ecosystem, group_key, COUNT(DISTINCT split) AS n_splits
                   FROM dataset_samples
                   WHERE snapshot_id = ? AND role = 'A' AND split IN ('train','val','test')
                   GROUP BY ecosystem, group_key
                   HAVING COUNT(DISTINCT split) > 1""",
                (snapshot_id,),
            )
            leaks = cursor.fetchall()
            if leaks:
                raise SplitLeakageError(
                    f"BACKEND_SCHEMA §9.3 leakage check failed ({snapshot_id}): {leaks[:5]}"
                )
            raw_conn.commit()
        except Exception:
            raw_conn.rollback()
            raise

    # Double-verify post-commit with check_db_split_leakage
    if check_db_split_leakage(engine, snapshot_id) != 0:
        raise SplitLeakageError(f"Post-commit leakage check failed for snapshot {snapshot_id}")

    snapshot_row = DatasetSnapshotRow(
        id=snapshot_id,
        name=snapshot_name,
        created_at=created_at,
        row_count=row_count,
        sha256=sha256_hex,
        split_seed=seed,
        config_json=config_json_str,
        notes=notes,
    )
    return DatasetBuildSummary(
        snapshot=snapshot_row,
        pilot=split_res.pilot,
        min_stratum_size=eff_min_stratum,
        smallest_stratum_size=split_res.smallest_stratum_size,
        stratum_counts=split_res.stratum_counts,
        dropped_by_a31_count=len(double_check.dropped_registered),
        dropped_unavailable_count=len(double_check.dropped_unavailable),
        source_availability=source_availability,
        config=config_payload,
    )


def get_snapshot_stats(
    engine: Engine,
    *,
    snapshot_name: str | None = None,
    snapshot_id: int | None = None,
) -> dict[str, Any]:
    """Compute summary counts per label x ecosystem x split x source_kind and probe source."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        if snapshot_id is not None:
            cursor.execute(
                """SELECT id, name, created_at, row_count, sha256, split_seed, config_json, notes
                   FROM dataset_snapshots WHERE id = ?""",
                (snapshot_id,),
            )
        elif snapshot_name is not None:
            cursor.execute(
                """SELECT id, name, created_at, row_count, sha256, split_seed, config_json, notes
                   FROM dataset_snapshots WHERE name = ?""",
                (snapshot_name,),
            )
        else:
            cursor.execute(
                """SELECT id, name, created_at, row_count, sha256, split_seed, config_json, notes
                   FROM dataset_snapshots ORDER BY id DESC LIMIT 1"""
            )
        snap_tuple = cursor.fetchone()
        if not snap_tuple:
            raise ValueError("No dataset snapshot found in database.")
        snap = DatasetSnapshotRow(*snap_tuple)
        cfg = json.loads(snap.config_json)

        cursor.execute(
            """SELECT s.role, s.ecosystem, s.split, s.label, s.source_kind,
                      COALESCE(ls.name, '') AS source_llm, COUNT(*) AS cnt
               FROM dataset_samples s
               LEFT JOIN llm_sources ls ON ls.id = s.source_llm_id
               WHERE s.snapshot_id = ?
               GROUP BY s.role, s.ecosystem, s.split, s.label, s.source_kind, COALESCE(ls.name, '')
               ORDER BY s.role, s.ecosystem, s.split, s.label DESC, s.source_kind, source_llm""",
            (snap.id,),
        )
        breakdown_rows = [
            {
                "role": r[0],
                "ecosystem": r[1],
                "split": r[2],
                "label": int(r[3]),
                "source_kind": r[4],
                "source_llm": r[5],
                "count": int(r[6]),
            }
            for r in cursor.fetchall()
        ]

        cursor.execute(
            """SELECT ecosystem, split, label, source_kind, COUNT(*) AS cnt
               FROM dataset_samples
               WHERE snapshot_id = ? AND role = 'A'
               GROUP BY ecosystem, split, label, source_kind
               ORDER BY ecosystem, label DESC, split, source_kind""",
            (snap.id,),
        )
        role_a_table = [
            {
                "ecosystem": r[0],
                "split": r[1],
                "label": int(r[2]),
                "source_kind": r[3],
                "count": int(r[4]),
            }
            for r in cursor.fetchall()
        ]

        cursor.execute(
            """SELECT ecosystem, label, COUNT(*) AS cnt
               FROM dataset_samples
               WHERE snapshot_id = ? AND role = 'A' AND split <> 'stress'
               GROUP BY ecosystem, label""",
            (snap.id,),
        )
        strata_core = {f"{r[0]}:{int(r[1])}": int(r[2]) for r in cursor.fetchall()}

    double_check = cfg.get("double_check", {})
    return {
        "snapshot": {
            "id": snap.id,
            "name": snap.name,
            "created_at": snap.created_at,
            "row_count": snap.row_count,
            "sha256": snap.sha256,
            "split_seed": snap.split_seed,
        },
        "pilot": bool(cfg.get("pilot", False)),
        "min_stratum_size": cfg.get("min_stratum_size", 20),
        "smallest_stratum_size": cfg.get("smallest_stratum_size"),
        "eval_protocol": cfg.get("eval_protocol", "single_70_15_15"),
        "include_b_ref": bool(cfg.get("include_b_ref", False)),
        "included_sources": cfg.get("included_sources"),
        "dropped_by_a31_count": int(double_check.get("dropped_registered", 0)),
        "dropped_by_a31_unavailable_count": int(double_check.get("dropped_unavailable", 0)),
        "dropped_stress_collisions": int(cfg.get("dropped_stress_collisions", 0)),
        "source_availability": cfg.get("source_availability", {}),
        "strata_core": strata_core,
        "role_a_by_eco_split_label_source": role_a_table,
        "detailed_breakdown": breakdown_rows,
    }
