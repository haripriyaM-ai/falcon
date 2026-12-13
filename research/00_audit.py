"""R0: Data readiness audit for Falcon research-first pipeline.

Reads research/config.json, queries var/falcon.db strictly read-only for the
configured included_sources (excluding exploratory sources), summarizes runs and
observations per (ecosystem, source) and overall per ecosystem, and saves:
  - research/outputs/audit.json
  - research/outputs/audit.csv

Enforces rule A45 / Hard Rule 5: if any (label x ecosystem) stratum has < 20
distinct samples, prints exact shortfalls and next steps and exits with code 2.
"""
from __future__ import annotations

import csv
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "research" / "config.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "research" / "outputs"


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{db_path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _count_staged_external(db_path: Path) -> dict[str, int]:
    ext_dir = db_path.resolve().parent / "external"
    counts = {"pypi": 0, "npm": 0}
    if not ext_dir.is_dir():
        return counts
    seen: dict[str, set[str]] = {"pypi": set(), "npm": set()}
    for jsonl in sorted(ext_dir.glob("*.jsonl")):
        for line in jsonl.read_text(encoding="utf-8").splitlines():
            clean = line.strip()
            if not clean:
                continue
            try:
                rec = json.loads(clean)
            except json.JSONDecodeError:
                continue
            eco = str(rec.get("ecosystem", "")).strip().lower()
            name = str(rec.get("normalized_name", "")).strip()
            if eco in seen and name:
                seen[eco].add(name)
    return {k: len(v) for k, v in seen.items()}


def run_audit(config_path: Path = DEFAULT_CONFIG, output_dir: Path = DEFAULT_OUTPUT_DIR) -> int:
    """Execute readiness audit and return 0 if ready, 2 if below min_stratum_size."""
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    db_rel = Path(cfg.get("db_path", "var/falcon.db"))
    db_path = db_rel if db_rel.is_absolute() else (REPO_ROOT / db_rel)
    included_sources: list[str] = list(cfg.get("included_sources", []))
    ecosystems: list[str] = list(cfg.get("ecosystems", ["pypi", "npm"]))
    min_stratum_size: int = int(cfg.get("min_stratum_size", 20))

    if not db_path.is_file():
        print(f"ERROR: Database not found at {db_path}", file=sys.stderr)
        return 2

    conn = _connect_ro(db_path)
    try:
        placeholders = ",".join("?" for _ in included_sources)
        source_rows = conn.execute(
            f"SELECT id, name, kind, model_id FROM llm_sources WHERE name IN ({placeholders})",
            included_sources,
        ).fetchall()
        found_names = {r["name"] for r in source_rows}
        missing_sources = [s for s in included_sources if s not in found_names]

        per_pair_rows: list[dict[str, Any]] = []
        for eco in ecosystems:
            for src_name in included_sources:
                src_match = [r for r in source_rows if r["name"] == src_name]
                if not src_match:
                    per_pair_rows.append(
                        {
                            "ecosystem": eco,
                            "source": src_name,
                            "registered": False,
                            "model_id": None,
                            "runs_total": 0,
                            "runs_succeeded": 0,
                            "runs_partial": 0,
                            "runs_failed": 0,
                            "runs_running": 0,
                            "prompts_attempted": 0,
                            "prompts_succeeded": 0,
                            "distinct_names": 0,
                            "resolves_distinct": 0,
                            "not_found_distinct": 0,
                            "unavailable_distinct": 0,
                            "resolves_obs": 0,
                            "not_found_obs": 0,
                            "unavailable_obs": 0,
                            "not_found_ge1_run_distinct": 0,
                        }
                    )
                    continue

                src_id = int(src_match[0]["id"])
                run_stats = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS runs_total,
                        SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS runs_completed,
                        SUM(CASE WHEN status = 'partial' THEN 1 ELSE 0 END) AS runs_partial,
                        SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS runs_failed,
                        SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS runs_running,
                        COALESCE(SUM(prompts_attempted), 0) AS prompts_attempted,
                        COALESCE(SUM(prompts_succeeded), 0) AS prompts_succeeded
                    FROM probe_runs
                    WHERE llm_source_id = ? AND ecosystem = ?
                    """,
                    (src_id, eco),
                ).fetchone()

                obs_stats = conn.execute(
                    """
                    SELECT
                        COUNT(DISTINCT po.normalized_name) AS distinct_names,
                        COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'resolves'
                            THEN po.normalized_name END) AS resolves_distinct,
                        COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'not_found'
                            THEN po.normalized_name END) AS not_found_distinct,
                        COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'unavailable'
                            THEN po.normalized_name END) AS unavailable_distinct,
                        SUM(CASE WHEN po.resolution_at_probe = 'resolves'
                            THEN 1 ELSE 0 END) AS resolves_obs,
                        SUM(CASE WHEN po.resolution_at_probe = 'not_found'
                            THEN 1 ELSE 0 END) AS not_found_obs,
                        SUM(CASE WHEN po.resolution_at_probe = 'unavailable'
                            THEN 1 ELSE 0 END) AS unavailable_obs,
                        COUNT(DISTINCT CASE
                            WHEN po.resolution_at_probe = 'not_found'
                            THEN po.normalized_name END) AS not_found_ge1_run_distinct
                    FROM probe_observations po
                    JOIN probe_runs pr ON pr.id = po.probe_run_id
                    WHERE pr.llm_source_id = ? AND po.ecosystem = ?
                    """,
                    (src_id, eco),
                ).fetchone()

                runs_completed = int(run_stats["runs_completed"] or 0)
                runs_partial = int(run_stats["runs_partial"] or 0)
                runs_succeeded = runs_completed + runs_partial
                per_pair_rows.append(
                    {
                        "ecosystem": eco,
                        "source": src_name,
                        "registered": True,
                        "model_id": src_match[0]["model_id"],
                        "runs_total": int(run_stats["runs_total"] or 0),
                        "runs_succeeded": runs_succeeded,
                        "runs_completed": runs_completed,
                        "runs_partial": runs_partial,
                        "runs_failed": int(run_stats["runs_failed"] or 0),
                        "runs_running": int(run_stats["runs_running"] or 0),
                        "prompts_attempted": int(run_stats["prompts_attempted"] or 0),
                        "prompts_succeeded": int(run_stats["prompts_succeeded"] or 0),
                        "distinct_names": int(obs_stats["distinct_names"] or 0),
                        "resolves_distinct": int(obs_stats["resolves_distinct"] or 0),
                        "not_found_distinct": int(obs_stats["not_found_distinct"] or 0),
                        "unavailable_distinct": int(obs_stats["unavailable_distinct"] or 0),
                        "resolves_obs": int(obs_stats["resolves_obs"] or 0),
                        "not_found_obs": int(obs_stats["not_found_obs"] or 0),
                        "unavailable_obs": int(obs_stats["unavailable_obs"] or 0),
                        "not_found_ge1_run_distinct": int(
                            obs_stats["not_found_ge1_run_distinct"] or 0
                        ),
                    }
                )

        # Pooled across included sources per ecosystem
        staged_external = _count_staged_external(db_path)
        ecosystem_totals: dict[str, dict[str, Any]] = {}
        shortfalls: list[dict[str, Any]] = []

        for eco in ecosystems:
            pooled = conn.execute(
                f"""
                SELECT
                    COUNT(DISTINCT po.normalized_name) AS distinct_names,
                    COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'resolves'
                        THEN po.normalized_name END) AS resolves_distinct,
                    COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'not_found'
                        THEN po.normalized_name END) AS not_found_distinct,
                    COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'unavailable'
                        THEN po.normalized_name END) AS unavailable_distinct
                FROM probe_observations po
                JOIN probe_runs pr ON pr.id = po.probe_run_id
                JOIN llm_sources ls ON ls.id = pr.llm_source_id
                WHERE ls.name IN ({placeholders}) AND po.ecosystem = ?
                """,
                (*included_sources, eco),
            ).fetchone()

            # Names whose latest observation across included sources is not_found
            latest_not_found_rows = conn.execute(
                f"""
                WITH ranked AS (
                    SELECT
                        po.normalized_name,
                        po.resolution_at_probe,
                        ROW_NUMBER() OVER (
                            PARTITION BY po.normalized_name
                            ORDER BY po.observed_at DESC, po.id DESC
                        ) AS rn
                    FROM probe_observations po
                    JOIN probe_runs pr ON pr.id = po.probe_run_id
                    JOIN llm_sources ls ON ls.id = pr.llm_source_id
                    WHERE ls.name IN ({placeholders}) AND po.ecosystem = ?
                )
                SELECT normalized_name
                FROM ranked
                WHERE rn = 1 AND resolution_at_probe = 'not_found'
                """,
                (*included_sources, eco),
            ).fetchall()
            latest_nf = len(latest_not_found_rows)
            ext_count = staged_external.get(eco, 0)
            pos_total = int(pooled["not_found_distinct"] or 0) + ext_count
            neg_n1 = int(pooled["resolves_distinct"] or 0)

            ecosystem_totals[eco] = {
                "distinct_names": int(pooled["distinct_names"] or 0),
                "resolves_distinct": neg_n1,
                "not_found_ge1_run_distinct": int(pooled["not_found_distinct"] or 0),
                "latest_not_found_distinct": latest_nf,
                "staged_external_positives": ext_count,
                "positive_candidates_total": pos_total,
                "negative_n1_candidates": neg_n1,
            }

            if latest_nf + ext_count < min_stratum_size:
                shortfalls.append(
                    {
                        "ecosystem": eco,
                        "label": 1,
                        "current": latest_nf + ext_count,
                        "required": min_stratum_size,
                        "shortfall": min_stratum_size - (latest_nf + ext_count),
                    }
                )
            if neg_n1 < min_stratum_size:
                shortfalls.append(
                    {
                        "ecosystem": eco,
                        "label": 0,
                        "note": "N1 LLM resolves only (before N2/N3)",
                        "current": neg_n1,
                        "required": min_stratum_size,
                        "shortfall": min_stratum_size - neg_n1,
                    }
                )
    finally:
        conn.close()

    output_dir.mkdir(parents=True, exist_ok=True)
    audit_payload = {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "db_path": str(db_path),
        "included_sources": included_sources,
        "excluded_sources": cfg.get("excluded_sources", []),
        "missing_included_sources": missing_sources,
        "min_stratum_size": min_stratum_size,
        "per_ecosystem_source": per_pair_rows,
        "ecosystem_totals": ecosystem_totals,
        "shortfalls": shortfalls,
        "ready": len(shortfalls) == 0,
    }

    json_path = output_dir / "audit.json"
    csv_path = output_dir / "audit.csv"
    json_path.write_text(json.dumps(audit_payload, indent=2), encoding="utf-8")

    fieldnames = list(per_pair_rows[0].keys()) if per_pair_rows else []
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(per_pair_rows)

    print("=== Falcon R0 Data Readiness Audit ===")
    print(f"DB: {db_path}")
    print(f"Included sources: {', '.join(included_sources)}")
    print(f"Excluded sources: {', '.join(cfg.get('excluded_sources', []))}")
    if missing_sources:
        print(f"Missing registered sources: {', '.join(missing_sources)}")
    print()

    header = (
        f"{'Ecosystem':<8} {'Source':<20} {'Succ/Fail':<10} {'Distinct':>8} "
        f"{'Resolves':>8} {'NotFound':>8} {'Unavail':>7} {'NF>=1run':>8}"
    )
    print(header)
    print("-" * len(header))
    for r in per_pair_rows:
        sf = f"{r['runs_succeeded']}/{r['runs_failed']}"
        print(
            f"{r['ecosystem']:<8} {r['source']:<20} {sf:<10} "
            f"{r['distinct_names']:>8} {r['resolves_distinct']:>8} "
            f"{r['not_found_distinct']:>8} {r['unavailable_distinct']:>7} "
            f"{r['not_found_ge1_run_distinct']:>8}"
        )

    print("\n--- Pooled Totals Across Included Sources ---")
    for eco, tot in ecosystem_totals.items():
        print(
            f"[{eco}] distinct={tot['distinct_names']}, resolves(N1)={tot['resolves_distinct']}, "
            f"not_found(>=1 run)={tot['not_found_ge1_run_distinct']}, "
            f"latest_not_found={tot['latest_not_found_distinct']}, "
            f"staged_external={tot['staged_external_positives']}"
        )

    print(f"\nSaved: {json_path}")
    print(f"Saved: {csv_path}")

    if shortfalls:
        print("\nSTOP: Dataset stratum threshold not met (min_stratum_size = "
              f"{min_stratum_size}, Rule 5 / A45).")
        for s in shortfalls:
            note = f" ({s['note']})" if "note" in s else ""
            print(
                f"  - {s['ecosystem']} label={s['label']}{note}: "
                f"have {s['current']}, need {s['required']} -> shortfall = {s['shortfall']}"
            )
        print("\nWhat to run to close positive (label=1) shortfalls:")
        print(
            "  1) High-temperature / repeated runs on weaker open models or Lite models:\n"
            "     falcon monitor run --source <source> --ecosystem <eco> "
            "--temperature 1.0 --repeat 3 --max-tokens 500 --timeout 120"
        )
        print(
            "  2) Or import an external verified positive list if available:\n"
            "     falcon data import --source external --file <FILE>"
        )
        return 2

    print("\nREADY: All strata meet min_stratum_size.")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_audit())
