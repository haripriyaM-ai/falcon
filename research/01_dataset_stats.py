"""R1: Export snapshot statistics (JSON + CSV) and composition bar chart (300 dpi)."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from falcon.data.build import get_snapshot_stats
from falcon.storage.db import get_engine

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO_ROOT / "research" / "config.json"
DEFAULT_OUTPUT_DIR = REPO_ROOT / "research" / "outputs"


def export_dataset_stats(
    config_path: Path = DEFAULT_CONFIG,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> None:
    cfg = json.loads(config_path.read_text(encoding="utf-8"))
    db_rel = Path(cfg.get("db_path", "var/falcon.db"))
    db_path = db_rel if db_rel.is_absolute() else (REPO_ROOT / db_rel)
    engine = get_engine(db_path)

    stats = get_snapshot_stats(engine)
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / "dataset_stats.json"
    csv_path = output_dir / "dataset_stats.csv"
    fig_path = output_dir / "fig_dataset_composition.png"

    json_path.write_text(json.dumps(stats, indent=2), encoding="utf-8")

    rows = stats["detailed_breakdown"]
    fieldnames = ["role", "ecosystem", "split", "label", "source_kind", "source_llm", "count"]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    # Bar chart: composition by ecosystem x source_kind (with positive vs negative clearly marked)
    source_order = [
        ("probe", "Probe\nPositives (label=1)"),
        ("n1_llm_resolving", "N1: LLM\nResolving (label=0)"),
        ("n2_popular", "N2: Popular\nReal (label=0)"),
        ("n3_random", "N3: Random\nReal (label=0)"),
        ("n4_recent", "N4: Recent\nStress (label=0)"),
    ]
    counts_by_eco_src: dict[tuple[str, str], int] = {}
    for r in stats["role_a_by_eco_split_label_source"]:
        k = (r["ecosystem"], r["source_kind"])
        counts_by_eco_src[k] = counts_by_eco_src.get(k, 0) + int(r["count"])

    x = np.arange(len(source_order))
    width = 0.36
    fig, ax = plt.subplots(figsize=(9.5, 4.8), dpi=300)

    pypi_vals = [counts_by_eco_src.get(("pypi", src), 0) for src, _ in source_order]
    npm_vals = [counts_by_eco_src.get(("npm", src), 0) for src, _ in source_order]

    bars_py = ax.bar(x - width / 2, pypi_vals, width, label="PyPI", color="#2b6cb0")
    bars_npm = ax.bar(x + width / 2, npm_vals, width, label="npm", color="#dd6b20")

    for bars in (bars_py, bars_npm):
        for bar in bars:
            h = bar.get_height()
            ax.annotate(
                f"{int(h)}",
                xy=(bar.get_x() + bar.get_width() / 2, h),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=9,
            )

    pilot_tag = "PILOT DATASET — " if stats.get("pilot") else ""
    snap_name = stats["snapshot"]["name"]
    ax.set_ylabel("Unique Normalized Package Names")
    n_rows = stats["snapshot"]["row_count"]
    ax.set_title(
        f"{pilot_tag}Falcon Dataset Snapshot Composition ({snap_name}, n={n_rows})"
    )
    ax.set_xticks(x)
    ax.set_xticklabels([lbl for _, lbl in source_order], fontsize=9)
    ax.set_ylim(0, max(max(pypi_vals), max(npm_vals)) * 1.15)
    ax.grid(axis="y", linestyle="--", alpha=0.35)
    ax.legend()
    fig.tight_layout()
    fig.savefig(fig_path, dpi=300)
    plt.close(fig)

    print(f"Saved {json_path}")
    print(f"Saved {csv_path}")
    print(f"Saved {fig_path}")


if __name__ == "__main__":
    export_dataset_stats()
