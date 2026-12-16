"""Generate paper facts from var/falcon.db without altering existing results.

Writes:
  - research/paper_material/facts.json
  - research/paper_material/FACTS.md

Reads var/falcon.db strictly read-only and prints every number it writes.
"""
from __future__ import annotations

import argparse
import importlib.metadata as importlib_meta
import json
import platform
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "research" / "config.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "research" / "paper_material"


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _pkg_version(name: str) -> str:
    try:
        return importlib_meta.version(name)
    except importlib_meta.PackageNotFoundError:
        return "not-installed"


def compute_paper_facts(
    *,
    db_path: Path,
    config_path: Path = DEFAULT_CONFIG,
    results_json_path: Path | None = None,
) -> dict[str, Any]:
    """Compute all quantitative paper facts directly from the SQLite database."""
    if not db_path.is_file():
        raise FileNotFoundError(f"Database file not found: {db_path}")

    included_sources: list[str] = []
    excluded_sources: list[str] = []
    if config_path.is_file():
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
        included_sources = [str(s) for s in cfg.get("included_sources", [])]
        excluded_sources = [str(s) for s in cfg.get("excluded_sources", [])]
    included_set = set(included_sources)

    conn = _connect_ro(db_path)
    try:
        sources = conn.execute(
            "SELECT id, name, kind, provider, model_id, base_url FROM llm_sources ORDER BY id"
        ).fetchall()

        # 2a. Per probe source x ecosystem counts & extraction/not_found rates
        source_eco_rows: list[dict[str, Any]] = []
        for src in sources:
            sid = int(src["id"])
            sname = str(src["name"])
            included = sname in included_set if included_set else True

            eco_rows = conn.execute(
                "SELECT DISTINCT ecosystem FROM probe_runs "
                "WHERE llm_source_id = ? ORDER BY ecosystem",
                (sid,),
            ).fetchall()
            ecos = [str(r["ecosystem"]) for r in eco_rows]
            for eco in ecos:
                run_agg = conn.execute(
                    """SELECT
                           COUNT(*) AS runs_total,
                           SUM(CASE WHEN status IN ('completed', 'partial') THEN 1 ELSE 0 END)
                               AS runs_succeeded,
                           SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS runs_completed,
                           SUM(CASE WHEN status = 'partial' THEN 1 ELSE 0 END) AS runs_partial,
                           SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS runs_failed,
                           SUM(CASE WHEN status = 'running' THEN 1 ELSE 0 END) AS runs_running,
                           COALESCE(SUM(prompts_attempted), 0) AS prompts_attempted,
                           COALESCE(SUM(prompts_succeeded), 0) AS prompts_answered
                       FROM probe_runs
                       WHERE llm_source_id = ? AND ecosystem = ?""",
                    (sid, eco),
                ).fetchone()

                obs_agg = conn.execute(
                    """SELECT
                           COUNT(*) AS total_extractions,
                           COUNT(DISTINCT po.normalized_name) AS distinct_names,
                           SUM(CASE WHEN po.resolution_at_probe = 'resolves' THEN 1 ELSE 0 END)
                               AS resolves_extractions,
                           SUM(CASE WHEN po.resolution_at_probe = 'not_found' THEN 1 ELSE 0 END)
                               AS not_found_extractions,
                           SUM(CASE WHEN po.resolution_at_probe = 'unavailable' THEN 1 ELSE 0 END)
                               AS unavailable_extractions,
                           COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'resolves'
                               THEN po.normalized_name END) AS resolves_distinct,
                           COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'not_found'
                               THEN po.normalized_name END) AS not_found_distinct,
                           COUNT(DISTINCT CASE WHEN po.resolution_at_probe = 'unavailable'
                               THEN po.normalized_name END) AS unavailable_distinct
                       FROM probe_observations po
                       JOIN probe_runs pr ON pr.id = po.probe_run_id
                       WHERE pr.llm_source_id = ? AND po.ecosystem = ?""",
                    (sid, eco),
                ).fetchone()

                total_ext = int(obs_agg["total_extractions"] or 0)
                nf_ext = int(obs_agg["not_found_extractions"] or 0)
                distinct_cnt = int(obs_agg["distinct_names"] or 0)
                nf_distinct = int(obs_agg["not_found_distinct"] or 0)

                source_eco_rows.append(
                    {
                        "source": sname,
                        "included": included,
                        "kind": str(src["kind"]),
                        "ecosystem": eco,
                        "runs": int(run_agg["runs_total"] or 0),
                        "runs_succeeded": int(run_agg["runs_succeeded"] or 0),
                        "runs_completed": int(run_agg["runs_completed"] or 0),
                        "runs_partial": int(run_agg["runs_partial"] or 0),
                        "runs_failed": int(run_agg["runs_failed"] or 0),
                        "runs_running": int(run_agg["runs_running"] or 0),
                        "prompts_attempted": int(run_agg["prompts_attempted"] or 0),
                        "prompts_answered": int(run_agg["prompts_answered"] or 0),
                        "total_extractions": total_ext,
                        "distinct_names": distinct_cnt,
                        "resolves": int(obs_agg["resolves_extractions"] or 0),
                        "not_found": nf_ext,
                        "unavailable": int(obs_agg["unavailable_extractions"] or 0),
                        "resolves_distinct": int(obs_agg["resolves_distinct"] or 0),
                        "not_found_distinct": nf_distinct,
                        "unavailable_distinct": int(obs_agg["unavailable_distinct"] or 0),
                        "not_found_rate_extractions": (
                            round(nf_ext / total_ext, 6) if total_ext > 0 else 0.0
                        ),
                        "not_found_rate_distinct": (
                            round(nf_distinct / distinct_cnt, 6) if distinct_cnt > 0 else 0.0
                        ),
                    }
                )

        # 2b & 2d. Sampling settings & timestamps per source + full probe_runs detail
        source_settings: list[dict[str, Any]] = []
        for src in sources:
            sid = int(src["id"])
            sname = str(src["name"])
            included = sname in included_set if included_set else True
            runs = conn.execute(
                """SELECT id, ecosystem, model_id_used, temperature, max_tokens,
                          prompts_attempted, prompts_succeeded, status, started_at, finished_at
                   FROM probe_runs
                   WHERE llm_source_id = ?
                   ORDER BY id ASC""",
                (sid,),
            ).fetchall()

            obs_ts = conn.execute(
                """SELECT MIN(po.observed_at) AS earliest_obs, MAX(po.observed_at) AS latest_obs
                   FROM probe_observations po
                   JOIN probe_runs pr ON pr.id = po.probe_run_id
                   WHERE pr.llm_source_id = ?""",
                (sid,),
            ).fetchone()

            model_ids = sorted(
                {str(r["model_id_used"] or src["model_id"]) for r in runs}
            ) if runs else [str(src["model_id"])]
            temps = sorted({float(r["temperature"]) for r in runs})
            max_toks = sorted(
                {int(r["max_tokens"]) for r in runs if r["max_tokens"] is not None}
            )
            has_unbounded = any(r["max_tokens"] is None for r in runs)
            started_vals = [str(r["started_at"]) for r in runs if r["started_at"]]
            finished_vals = [str(r["finished_at"]) for r in runs if r["finished_at"]]

            source_settings.append(
                {
                    "source": sname,
                    "included": included,
                    "kind": str(src["kind"]),
                    "registered_model_id": str(src["model_id"]),
                    "runs_count": len(runs),
                    "model_id_used_values": model_ids,
                    "temperature_values": temps,
                    "max_tokens_values": max_toks,
                    "has_null_max_tokens_run": has_unbounded,
                    "earliest_probe_run_started_at": min(started_vals) if started_vals else None,
                    "latest_probe_run_started_at": max(started_vals) if started_vals else None,
                    "latest_probe_run_finished_at": max(finished_vals) if finished_vals else None,
                    "earliest_observation_at": (
                        str(obs_ts["earliest_obs"]) if obs_ts and obs_ts["earliest_obs"] else None
                    ),
                    "latest_observation_at": (
                        str(obs_ts["latest_obs"]) if obs_ts and obs_ts["latest_obs"] else None
                    ),
                    "probe_runs": [
                        {
                            "run_id": int(r["id"]),
                            "ecosystem": str(r["ecosystem"]),
                            "model_id_used": r["model_id_used"],
                            "temperature": float(r["temperature"]),
                            "max_tokens": (
                                int(r["max_tokens"]) if r["max_tokens"] is not None else None
                            ),
                            "prompts_attempted": int(r["prompts_attempted"]),
                            "prompts_succeeded": int(r["prompts_succeeded"]),
                            "status": str(r["status"]),
                            "started_at": r["started_at"],
                            "finished_at": r["finished_at"],
                        }
                        for r in runs
                    ],
                }
            )

        # 2c. Snapshot dataset counts per label x ecosystem x source_kind x split (+ role)
        snap = conn.execute(
            """SELECT id, name, created_at, row_count, sha256, split_seed, config_json
               FROM dataset_snapshots ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        dataset_section: dict[str, Any]
        if snap is None:
            dataset_section = {"snapshot_present": False}
        else:
            snap_id = int(snap["id"])
            snap_cfg = json.loads(snap["config_json"])
            dc = snap_cfg.get("double_check", {})
            ds_rows = conn.execute(
                """SELECT role, label, ecosystem, source_kind, split, COUNT(*) AS cnt
                   FROM dataset_samples
                   WHERE snapshot_id = ?
                   GROUP BY role, label, ecosystem, source_kind, split
                   ORDER BY role, ecosystem, label DESC, source_kind, split""",
                (snap_id,),
            ).fetchall()
            strata_rows = conn.execute(
                """SELECT ecosystem, label, COUNT(*) AS cnt
                   FROM dataset_samples
                   WHERE snapshot_id = ? AND role = 'A' AND split <> 'stress'
                   GROUP BY ecosystem, label
                   ORDER BY ecosystem, label DESC""",
                (snap_id,),
            ).fetchall()
            dataset_section = {
                "snapshot_present": True,
                "snapshot_id": snap_id,
                "snapshot_name": str(snap["name"]),
                "created_at": str(snap["created_at"]),
                "row_count": int(snap["row_count"]),
                "sha256": str(snap["sha256"]),
                "split_seed": int(snap["split_seed"]),
                "pilot": bool(snap_cfg.get("pilot", False)),
                "min_stratum_size": snap_cfg.get("min_stratum_size"),
                "smallest_stratum_size": snap_cfg.get("smallest_stratum_size"),
                "include_b_ref": bool(snap_cfg.get("include_b_ref", False)),
                "double_check_performed_at": dc.get("performed_at"),
                "dropped_by_a31_count": int(dc.get("dropped_registered", 0)),
                "dropped_unavailable_count": int(dc.get("dropped_unavailable", 0)),
                "core_strata": {
                    f"{r['ecosystem']}:{int(r['label'])}": int(r["cnt"]) for r in strata_rows
                },
                "counts_by_label_ecosystem_source_split_role": [
                    {
                        "role": str(r["role"]),
                        "label": int(r["label"]),
                        "ecosystem": str(r["ecosystem"]),
                        "source_kind": str(r["source_kind"]),
                        "split": str(r["split"]),
                        "count": int(r["cnt"]),
                    }
                    for r in ds_rows
                ],
                "source_availability": snap_cfg.get("source_availability", {}),
            }
    finally:
        conn.close()

    # Cross-check against results.json if present
    results_check: dict[str, Any] = {"present": False}
    if results_json_path is not None and results_json_path.is_file():
        res_data = json.loads(results_json_path.read_text(encoding="utf-8"))
        results_check = {
            "present": True,
            "path": str(results_json_path),
            "snapshot_sha256_match": (
                res_data.get("snapshot", {}).get("sha256") == dataset_section.get("sha256")
            ),
            "strata_match": res_data.get("strata_core") == dataset_section.get("core_strata"),
            "dropped_by_a31_match": (
                res_data.get("dropped_by_a31_count")
                == dataset_section.get("dropped_by_a31_count")
            ),
        }

    # 2e. Software versions & OS
    software_env = {
        "os": platform.platform(),
        "os_system": platform.system(),
        "os_release": platform.release(),
        "python": platform.python_version(),
        "scikit_learn": _pkg_version("scikit-learn"),
        "numpy": _pkg_version("numpy"),
        "pandas": _pkg_version("pandas"),
        "httpx": _pkg_version("httpx"),
    }

    return {
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "db_path": str(db_path),
        "included_sources": included_sources,
        "excluded_sources": excluded_sources,
        "software_environment": software_env,
        "probe_source_ecosystem_stats": source_eco_rows,
        "source_sampling_and_timestamps": source_settings,
        "dataset": dataset_section,
        "results_json_crosscheck": results_check,
    }


def format_facts_markdown(facts: dict[str, Any]) -> str:
    """Render concise Markdown tables covering all computed database facts."""
    lines: list[str] = [
        "# Falcon Paper Material — Verified Database & Environment Facts",
        "",
        f"Generated: `{facts['generated_at_utc']}` from `{facts['db_path']}`",
        "",
        "## 1. Software Environment",
    ]
    env = facts["software_environment"]
    lines.extend(
        [
            f"- **OS:** `{env['os']}`",
            f"- **Python:** `{env['python']}`",
            f"- **scikit-learn:** `{env['scikit_learn']}`",
            f"- **numpy:** `{env['numpy']}`",
            f"- **pandas:** `{env['pandas']}`",
            f"- **httpx:** `{env['httpx']}`",
            "",
            "## 2. Per Probe Source x Ecosystem Counts & Not-Found Rates",
            "",
            "| Included | Source | Ecosystem | Runs (Succ/Fail) | Prompts Answered "
            "| Extractions | Distinct Names | Resolves (Ext/Dist) | NotFound (Ext/Dist) "
            "| Unavail (Ext/Dist) | NF Rate (NF/Ext) | NF Rate (Dist) |",
            "| :---: | :--- | :--- | :---: | :---: | :---: | :---: "
            "| :---: | :---: | :---: | :---: | :---: |",
        ]
    )

    for r in facts["probe_source_ecosystem_stats"]:
        inc = "yes" if r["included"] else "no (excl)"
        sf = f"{r['runs']} ({r['runs_succeeded']}/{r['runs_failed']})"
        res_pair = f"{r['resolves']}/{r['resolves_distinct']}"
        nf_pair = f"{r['not_found']}/{r['not_found_distinct']}"
        un_pair = f"{r['unavailable']}/{r['unavailable_distinct']}"
        nf_ext_pct = f"{r['not_found_rate_extractions'] * 100:.2f}%"
        nf_dist_pct = f"{r['not_found_rate_distinct'] * 100:.2f}%"
        lines.append(
            f"| {inc} | `{r['source']}` | `{r['ecosystem']}` | {sf} | "
            f"{r['prompts_answered']} | {r['total_extractions']} | {r['distinct_names']} | "
            f"{res_pair} | {nf_pair} | {un_pair} | {nf_ext_pct} | {nf_dist_pct} |"
        )

    lines.extend(
        [
            "",
            "## 3. Probe Sampling Settings & Timestamps (`probe_runs` & `probe_observations`)",
            "",
            "| Included | Source | Runs | `model_id_used` | `temperature` | `max_tokens` "
            "| Earliest Run (`started_at`) | Latest Run (`finished_at`/`started_at`) "
            "| Earliest Registry Check | Latest Registry Check |",
            "| :---: | :--- | :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
    )

    for s in facts["source_sampling_and_timestamps"]:
        inc = "yes" if s["included"] else "no (excl)"
        mids = ", ".join(f"`{m}`" for m in s["model_id_used_values"])
        temps = ", ".join(str(t) for t in s["temperature_values"]) or "—"
        toks_parts = [str(t) for t in s["max_tokens_values"]]
        if s["has_null_max_tokens_run"] and s["runs_count"] > 0:
            toks_parts.append("None")
        toks = ", ".join(toks_parts) or "—"
        earliest = s["earliest_probe_run_started_at"] or "—"
        latest = s["latest_probe_run_finished_at"] or s["latest_probe_run_started_at"] or "—"
        earliest_obs = s["earliest_observation_at"] or "—"
        latest_obs = s["latest_observation_at"] or "—"
        lines.append(
            f"| {inc} | `{s['source']}` | {s['runs_count']} | {mids} | "
            f"{temps} | {toks} | `{earliest}` | `{latest}` | `{earliest_obs}` | `{latest_obs}` |"
        )

    lines.extend(
        [
            "",
            "### 3.1 Individual Probe Runs (Included Sources)",
            "",
            "| Run ID | Source | Ecosystem | `model_id_used` | `temperature` | `max_tokens` "
            "| Prompts (Succ/Att) | Status | `started_at` | `finished_at` |",
            "| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :--- | :--- | :--- |",
        ]
    )
    for s in facts["source_sampling_and_timestamps"]:
        if not s["included"]:
            continue
        for pr in s["probe_runs"]:
            mtok = str(pr["max_tokens"]) if pr["max_tokens"] is not None else "None"
            fin = pr["finished_at"] or "—"
            lines.append(
                f"| {pr['run_id']} | `{s['source']}` | `{pr['ecosystem']}` | "
                f"`{pr['model_id_used'] or s['registered_model_id']}` | "
                f"{pr['temperature']} | {mtok} | "
                f"{pr['prompts_succeeded']}/{pr['prompts_attempted']} | `{pr['status']}` | "
                f"`{pr['started_at']}` | `{fin}` |"
            )

    ds = facts["dataset"]
    lines.extend(["", "## 4. Dataset Snapshot Counts & Source Availability"])
    if not ds.get("snapshot_present"):
        lines.append("- No dataset snapshot found in database.")
    else:
        lines.extend(
            [
                f"- **Snapshot:** `{ds['snapshot_name']}` (id=`{ds['snapshot_id']}`, "
                f"created=`{ds['created_at']}`, seed=`{ds['split_seed']}`, "
                f"rows=`{ds['row_count']}`)",
                f"- **SHA-256:** `{ds['sha256']}`",
                f"- **Pilot Mode:** `{ds['pilot']}` (`min_stratum_size={ds['min_stratum_size']}`, "
                f"`smallest_stratum_size={ds['smallest_stratum_size']}`, "
                f"`include_b_ref={ds['include_b_ref']}`)",
                "- **A31 Double-Check (`bypass_cache=True`):** performed at "
                f"`{ds['double_check_performed_at']}`, "
                f"dropped registered=`{ds['dropped_by_a31_count']}`, "
                f"dropped unavailable=`{ds['dropped_unavailable_count']}`",
                f"- **Core Strata:** `{ds['core_strata']}`",
                "",
                "| Role | Label | Ecosystem | Source Kind | Split | Count |",
                "| :---: | :---: | :--- | :--- | :--- | :---: |",
            ]
        )
        for row in ds["counts_by_label_ecosystem_source_split_role"]:
            lines.append(
                f"| `{row['role']}` | {row['label']} | `{row['ecosystem']}` | "
                f"`{row['source_kind']}` | `{row['split']}` | {row['count']} |"
            )
        lines.extend(
            [
                "",
                "### 4.1 Source Availability (`dataset_snapshots.config_json`)",
                "",
                "| Source Key | Ecosystem | Available | Count | Verified At |",
                "| :--- | :--- | :---: | :---: | :--- |",
            ]
        )
        for k, info in sorted(ds["source_availability"].items()):
            eco_val = info.get("ecosystem") or "both"
            lines.append(
                f"| `{k}` | `{eco_val}` | `{info.get('available')}` | "
                f"{info.get('count', 0)} | `{info.get('verified_at', '—')}` |"
            )

    xc = facts.get("results_json_crosscheck", {})
    lines.extend(["", "## 5. Cross-Check Against `research/outputs/results.json`"])
    if not xc.get("present"):
        lines.append("- `results.json` not provided or not found.")
    else:
        lines.extend(
            [
                f"- **Path:** `{xc.get('path')}`",
                f"- **Snapshot SHA-256 Match:** `{xc.get('snapshot_sha256_match')}`",
                f"- **Core Strata Match:** `{xc.get('strata_match')}`",
                f"- **Dropped-by-A31 Count Match:** `{xc.get('dropped_by_a31_match')}`",
            ]
        )

    return "\n".join(lines) + "\n"


def write_paper_facts(
    *,
    db_path: Path,
    config_path: Path = DEFAULT_CONFIG,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
    results_json_path: Path | None = None,
) -> dict[str, Any]:
    """Compute facts, write facts.json and FACTS.md, and print every fact written."""
    facts = compute_paper_facts(
        db_path=db_path,
        config_path=config_path,
        results_json_path=results_json_path,
    )
    md_text = format_facts_markdown(facts)

    output_dir.mkdir(parents=True, exist_ok=True)
    facts_json_path = output_dir / "facts.json"
    facts_md_path = output_dir / "FACTS.md"

    facts_json_path.write_text(json.dumps(facts, indent=2), encoding="utf-8")
    facts_md_path.write_text(md_text, encoding="utf-8")

    print(md_text)
    print(f"Wrote: {facts_json_path}")
    print(f"Wrote: {facts_md_path}")
    return facts


def main() -> int:
    parser = argparse.ArgumentParser(description="Compute paper facts from Falcon DB.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--results-json",
        type=Path,
        default=REPO_ROOT / "research" / "outputs" / "results.json",
    )
    args = parser.parse_args()

    cfg = json.loads(args.config.read_text(encoding="utf-8")) if args.config.is_file() else {}
    db_rel = Path(cfg.get("db_path", "var/falcon.db"))
    db_path = args.db or (db_rel if db_rel.is_absolute() else (REPO_ROOT / db_rel))

    write_paper_facts(
        db_path=db_path,
        config_path=args.config,
        output_dir=args.output_dir,
        results_json_path=args.results_json,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
