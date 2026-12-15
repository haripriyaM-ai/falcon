"""R5: Run real `falcon check` CLI demo on 12 real packages from snapshot id=1."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "research" / "config.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "research" / "outputs"


def _select_demo_cases(db_path: Path) -> list[dict[str, str]]:
    conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, name FROM dataset_snapshots ORDER BY id DESC LIMIT 1")
        snap = cur.fetchone()
        if not snap:
            raise RuntimeError("No snapshot found in database.")
        snap_id = int(snap[0])

        cases: list[dict[str, str]] = []

        # 4 from test-split positives (2 pypi, 2 npm)
        for eco in ("pypi", "npm"):
            cur.execute(
                """SELECT ecosystem, normalized_name, source_kind, split
                   FROM dataset_samples
                   WHERE snapshot_id = ? AND role = 'A' AND label = 1
                     AND split = 'test' AND ecosystem = ?
                   ORDER BY normalized_name LIMIT 2""",
                (snap_id, eco),
            )
            for row in cur.fetchall():
                cases.append(
                    {
                        "bucket": "test_positive",
                        "ecosystem": row[0],
                        "name": row[1],
                        "source_kind": row[2],
                        "split": row[3],
                    }
                )

        # 4 popular real packages (2 pypi, 2 npm) from test split
        for eco in ("pypi", "npm"):
            cur.execute(
                """SELECT ecosystem, normalized_name, source_kind, split
                   FROM dataset_samples
                   WHERE snapshot_id = ? AND role = 'A' AND label = 0
                     AND source_kind = 'n2_popular' AND split = 'test' AND ecosystem = ?
                   ORDER BY normalized_name LIMIT 2""",
                (snap_id, eco),
            )
            for row in cur.fetchall():
                cases.append(
                    {
                        "bucket": "popular_real",
                        "ecosystem": row[0],
                        "name": row[1],
                        "source_kind": row[2],
                        "split": row[3],
                    }
                )

        # 2 from N1 (1 pypi, 1 npm) from test split
        for eco in ("pypi", "npm"):
            cur.execute(
                """SELECT ecosystem, normalized_name, source_kind, split
                   FROM dataset_samples
                   WHERE snapshot_id = ? AND role = 'A' AND label = 0
                     AND source_kind = 'n1_llm_resolving' AND split = 'test' AND ecosystem = ?
                   ORDER BY normalized_name LIMIT 1""",
                (snap_id, eco),
            )
            for row in cur.fetchall():
                cases.append(
                    {
                        "bucket": "n1_llm_resolving",
                        "ecosystem": row[0],
                        "name": row[1],
                        "source_kind": row[2],
                        "split": row[3],
                    }
                )

        # 2 from N4 (1 pypi, 1 npm) from stress split
        for eco in ("pypi", "npm"):
            cur.execute(
                """SELECT ecosystem, normalized_name, source_kind, split
                   FROM dataset_samples
                   WHERE snapshot_id = ? AND role = 'A' AND label = 0
                     AND source_kind = 'n4_recent' AND split = 'stress' AND ecosystem = ?
                   ORDER BY normalized_name LIMIT 1""",
                (snap_id, eco),
            )
            for row in cur.fetchall():
                cases.append(
                    {
                        "bucket": "n4_recent_stress",
                        "ecosystem": row[0],
                        "name": row[1],
                        "source_kind": row[2],
                        "split": row[3],
                    }
                )
        return cases
    finally:
        conn.close()


def run_demo(
    config_path: Path = DEFAULT_CONFIG,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> list[dict[str, Any]]:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    db_rel = Path(cfg.get("db_path", "var/falcon.db"))
    db_path = db_rel if db_rel.is_absolute() else (REPO_ROOT / db_rel)
    cases = _select_demo_cases(db_path)
    assert len(cases) == 12, f"Expected 12 cases, got {len(cases)}"

    output_dir.mkdir(parents=True, exist_ok=True)
    transcript_lines: list[str] = [
        f"# Falcon R5 Live CLI Demo Transcript ({datetime.now(timezone.utc).isoformat()})",
        f"# Database: {db_path}",
        "",
    ]
    results: list[dict[str, Any]] = []

    for idx, case in enumerate(cases, start=1):
        name = case["name"]
        eco = case["ecosystem"]
        cmd_text = f"falcon check {name} -e {eco} --no-cache"
        proc_txt = subprocess.run(
            [sys.executable, "-m", "falcon.cli.main", "check", name, "-e", eco, "--no-cache"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        proc_json = subprocess.run(
            [sys.executable, "-m", "falcon.cli.main", "check", name, "-e", eco, "--json"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        transcript_lines.append(f"[{idx}/12] bucket={case['bucket']} | $ {cmd_text}")
        transcript_lines.append(f"exit_code={proc_txt.returncode}")
        if proc_txt.stdout.strip():
            transcript_lines.append(proc_txt.stdout.rstrip())
        if proc_txt.stderr.strip():
            transcript_lines.append(f"[stderr] {proc_txt.stderr.rstrip()}")
        transcript_lines.append("-" * 72)

        parsed: dict[str, Any] = {}
        try:
            parsed = json.loads(proc_json.stdout)
        except json.JSONDecodeError:
            parsed = {}

        if "category" in parsed and "tier" in parsed:
            ev_codes = [ev.get("code", "") for ev in parsed.get("evidence", [])]
            sc_val = parsed.get("score")
            sc_txt = f"{sc_val:.4f}" if isinstance(sc_val, (int, float)) else str(sc_val)
            one_line = (
                f"{parsed.get('tier')} ({parsed.get('category')}, "
                f"score={sc_txt}, res={parsed.get('resolution')})"
            )
            cat = str(parsed.get("category", ""))
            ev_summary = "; ".join(ev_codes)
        else:
            err = parsed.get("error", {})
            err_code = err.get("code", "CLI_ERROR")
            err_msg = err.get("message") or proc_txt.stderr.strip() or proc_txt.stdout.strip()
            one_line = f"ERROR exit={proc_txt.returncode} ({err_code}: {err_msg})"
            cat = err_code
            ev_summary = err_msg

        results.append(
            {
                **case,
                "command": cmd_text,
                "exit_code": proc_txt.returncode,
                "one_line_verdict": one_line,
                "category": cat,
                "evidence": ev_summary,
                "raw_stdout": proc_txt.stdout.strip(),
                "raw_stderr": proc_txt.stderr.strip(),
            }
        )

    transcript_path = output_dir / "demo_transcript.txt"
    json_path = output_dir / "demo_results.json"
    transcript_path.write_text("\n".join(transcript_lines) + "\n", encoding="utf-8")
    json_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"Saved {transcript_path} and {json_path} ({len(results)} cases)")
    return results


if __name__ == "__main__":
    run_demo()

