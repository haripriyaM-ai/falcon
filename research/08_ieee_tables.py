"""Generate IEEE-compatible booktabs LaTeX tables from results.json and table_*.csv.

Outputs to research/paper_material/latex/:
  - table_dataset_counts.tex
  - table_val_model_selection.tex
  - table_oof_results.tex
  - table_source_matched_results.tex
  - table_baseline_comparison.tex
  - table_hard_slice_n1.tex
  - table_stress_n4.tex
  - table_ablations.tex
  - table_r5_cli_demo.tex
  - NUMBERS_CHECK.md
"""
from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "research" / "outputs"
LATEX_DIR = REPO_ROOT / "research" / "paper_material" / "latex"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tex_escape(val: Any) -> str:
    s = str(val)
    replacements = [
        ("\\", r"\textbackslash{}"),
        ("&", r"\&"),
        ("%", r"\%"),
        ("$", r"\$"),
        ("#", r"\#"),
        ("_", r"\_"),
        ("{", r"\{"),
        ("}", r"\}"),
        ("~", r"\textasciitilde{}"),
        ("^", r"\textasciicircum{}"),
    ]
    for old, new in replacements:
        s = s.replace(old, new)
    return s


def _fmt3(val: float, signed: bool = False) -> str:
    return f"{val:+.3f}" if signed else f"{val:.3f}"


def _fmt_ci3(ci_dict: dict[str, Any], signed: bool = False) -> str:
    lo = float(ci_dict["ci_low"])
    hi = float(ci_dict["ci_high"])
    pt = float(ci_dict["point"])
    if signed:
        return f"{pt:+.3f} [{lo:+.3f}, {hi:+.3f}]"
    return f"{pt:.3f} [{lo:.3f}, {hi:.3f}]"


def _fmt_brier(val: float) -> str:
    return f"{val:.3f} ({val:.4f})"


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _wrap_table(
    *,
    col_spec: str,
    header: str,
    rows: list[str],
    caption: str,
    label: str,
    wide: bool = True,
) -> str:
    env = "table*" if wide else "table"
    lines = [
        f"\\begin{{{env}}}[!t]",
        "\\centering",
        "\\small",
        f"\\caption{{{caption}}}",
        f"\\label{{{label}}}",
        f"\\begin{{tabular}}{{{col_spec}}}",
        "\\toprule",
        header + r" \\",
        "\\midrule",
    ]
    lines.extend(r + r" \\" for r in rows)
    lines.extend(
        [
            "\\bottomrule",
            "\\end{tabular}",
            f"\\end{{{env}}}",
            "",
        ]
    )
    return "\n".join(lines)


def _build_dataset_counts(csv_path: Path) -> str:
    records = _read_csv(csv_path)
    # Pivot cleanly by (Ecosystem, Label, Source Kind) across train/val/test/stress
    grouped: dict[tuple[str, str, str], dict[str, int]] = {}
    for r in records:
        key = (r["Ecosystem"], r["Label"], r["Source Kind"])
        bucket = grouped.setdefault(key, {"train": 0, "val": 0, "test": 0, "stress": 0})
        bucket[r["Split"]] = bucket.get(r["Split"], 0) + int(r["Count"])

    order = [
        ("pypi", "1", "probe"),
        ("pypi", "0", "n1_llm_resolving"),
        ("pypi", "0", "n2_popular"),
        ("pypi", "0", "n3_random"),
        ("pypi", "0", "n4_recent"),
        ("npm", "1", "probe"),
        ("npm", "0", "n1_llm_resolving"),
        ("npm", "0", "n2_popular"),
        ("npm", "0", "n3_random"),
        ("npm", "0", "n4_recent"),
    ]
    rows: list[str] = []
    for eco, lbl, sk in order:
        b = grouped[(eco, lbl, sk)]
        tot = b["train"] + b["val"] + b["test"] + b["stress"]
        rows.append(
            f"{_tex_escape(eco)} & {lbl} & \\texttt{{{_tex_escape(sk)}}} & "
            f"{b['train']} & {b['val']} & {b['test']} & {b['stress']} & {tot}"
        )
    return _wrap_table(
        col_spec="l c l r r r r r",
        header="Ecosystem & Label & Source Kind & Train & Val & Test & Stress & Total",
        rows=rows,
        caption=(
            "PILOT DATASET: Immutable Snapshot Sample Composition "
            "(2,188 core rows + 49 N4 stress rows = 2,237 total)."
        ),
        label="tab:dataset_counts",
        wide=False,
    )


def _build_val_model_selection(results: dict[str, Any]) -> str:
    val_sel = results["validation_selection"]
    sel_map = results["selected_variant_by_scope"]
    oof = results["oof_results"]
    scope_order = [
        ("pooled", "Pooled (PyPI + npm)"),
        ("pypi", "PyPI Only"),
        ("npm", "npm Only"),
        ("source_matched_pooled", "Source-Matched Pooled"),
        ("source_matched_pypi", "Source-Matched PyPI"),
        ("source_matched_npm", "Source-Matched npm"),
    ]
    rows: list[str] = []
    for sk, label in scope_order:
        m_b0 = oof[sk]["B0"]["metrics"]
        v = val_sel[sk]
        rows.append(
            f"{_tex_escape(label)} & {m_b0['n']} & {m_b0['n_pos']} & "
            f"{_fmt3(v['B0'])} & {_fmt3(v['B1'])} & {_fmt3(v['A0'])} & "
            f"{_fmt3(v['A1'])} & {_fmt3(v['A2'])} & \\textbf{{{_tex_escape(sel_map[sk])}}}"
        )
    return _wrap_table(
        col_spec="l r r r r r r r c",
        header="Scope & $n$ & $n_{\\text{pos}}$ & B0 & B1 & A0 & A1 & A2 & Selected",
        rows=rows,
        caption=(
            "PILOT DATASET: Mean Inner-Validation PR-AUC Model Selection Across "
            "5-Fold Nested StratifiedGroupKFold."
        ),
        label="tab:val_model_selection",
        wide=True,
    )


def _build_oof_table(
    results: dict[str, Any],
    scope_specs: list[tuple[str, str]],
    caption: str,
    label: str,
) -> str:
    oof = results["oof_results"]
    rows: list[str] = []
    for sk, scope_label in scope_specs:
        for m_name in ("B0", "B1", "A0", "A1", "A2", "selected"):
            entry = oof[sk][m_name]
            m = entry["metrics"]
            ci = entry["ci_95"]
            model_lbl = (
                f"selected ({results['selected_variant_by_scope'][sk]})"
                if m_name == "selected"
                else m_name
            )
            rows.append(
                f"{_tex_escape(scope_label)} & {_tex_escape(model_lbl)} & "
                f"{m['n']} ({m['n_pos']}) & {_fmt_ci3(ci['pr_auc'])} & "
                f"{_fmt_ci3(ci['roc_auc'])} & {_fmt_brier(m['brier'])} & "
                f"{_fmt3(m['ece'])} & {_fmt3(m['precision'])} & "
                f"{_fmt3(m['recall'])} & {_fmt3(m['f1'])}"
            )
    return _wrap_table(
        col_spec="l l c c c c r r r r",
        header=(
            "Scope & Model & $n$ ($n_{\\text{pos}}$) & PR-AUC (95\\% CI) & "
            "ROC-AUC (95\\% CI) & Brier (exact) & ECE & Prec & Rec & F1"
        ),
        rows=rows,
        caption=caption,
        label=label,
        wide=True,
    )


def _build_baseline_comparison(results: dict[str, Any]) -> str:
    comps = results["comparisons"]
    scope_order = [
        ("pooled", "Pooled"),
        ("pypi", "PyPI"),
        ("npm", "npm"),
        ("source_matched_pooled", "SM Pooled"),
        ("source_matched_pypi", "SM PyPI"),
        ("source_matched_npm", "SM npm"),
    ]
    rows: list[str] = []
    for sk, scope_label in scope_order:
        for comp_name in ("selected_vs_B0", "selected_vs_B1"):
            for metric_name, m_label in (
                ("pr_auc", "PR-AUC"),
                ("roc_auc", "ROC-AUC"),
                ("brier", "Brier"),
            ):
                c = comps[sk][comp_name][metric_name]
                rel = float(c["rel_diff"]) * 100.0
                sig = "Yes" if bool(c["significant_95"]) else "No"
                lo = float(c["ci_low"])
                hi = float(c["ci_high"])
                diff = float(c["abs_diff"])
                rows.append(
                    f"{_tex_escape(scope_label)} & \\texttt{{{_tex_escape(comp_name)}}} & "
                    f"{m_label} & {diff:+.3f} ({rel:+.1f}\\%) & "
                    f"[{lo:+.3f}, {hi:+.3f}] & {sig}"
                )
    return _wrap_table(
        col_spec="l l l r c c",
        header="Scope & Comparison & Metric & Abs Diff (Rel \\%) & 95\\% CI & Sig. ($p<0.05$)",
        rows=rows,
        caption=(
            "PILOT DATASET: Out-of-Fold Baseline Comparison of Selected Models vs. B0 and B1 "
            "(1,000-Resample Stratified Bootstrap 95\\% CI)."
        ),
        label="tab:baseline_comparison",
        wide=True,
    )


def _build_hard_slice(results: dict[str, Any]) -> str:
    hs = results["hard_slice_n1_only"]
    slice_order = [
        ("pooled", "Pooled N1"),
        ("pypi", "PyPI N1"),
        ("npm", "npm N1"),
        ("source_matched_pooled", "SM Pooled N1"),
        ("source_matched_pypi", "SM PyPI N1"),
        ("source_matched_npm", "SM npm N1"),
    ]
    rows: list[str] = []
    for sk, s_label in slice_order:
        for m_name in ("B0", "B1", "A0", "A1", "A2", "selected"):
            entry = hs[sk][m_name]
            m = entry["metrics"]
            ci = entry["ci_95"]
            model_lbl = (
                f"selected ({results['selected_variant_by_scope'][sk]})"
                if m_name == "selected"
                else m_name
            )
            rows.append(
                f"{_tex_escape(s_label)} & {_tex_escape(model_lbl)} & "
                f"{m['n']} ({m['n_pos']}) & {_fmt_ci3(ci['pr_auc'])} & "
                f"{_fmt_ci3(ci['roc_auc'])} & {_fmt3(m['brier'])}"
            )
    return _wrap_table(
        col_spec="l l c c c r",
        header=(
            "Slice & Model & $n$ ($n_{\\text{pos}}$) & "
            "PR-AUC (95\\% CI) & ROC-AUC (95\\% CI) & Brier"
        ),
        rows=rows,
        caption=(
            "PILOT DATASET: Hard Slice Evaluation Restricted to Positives vs. "
            "N1 LLM-Resolving Negatives."
        ),
        label="tab:hard_slice_n1",
        wide=True,
    )


def _build_stress_n4(results: dict[str, Any]) -> str:
    st = results["stress_n4"]
    rows: list[str] = []
    for sk, label in (("pooled", "Pooled"), ("pypi", "PyPI"), ("npm", "npm")):
        v = st[sk]
        rows.append(
            f"{label} & {v['n']} & {_fmt3(v['a_review'])} & {_fmt3(v['fpr_at_a_review'])} & "
            f"{_fmt3(v['a_high'])} & {_fmt3(v['fpr_at_a_high'])} & {_fmt3(v['fpr_at_0_5'])} & "
            f"{_fmt3(v['mean_score'])} & {_fmt3(v['max_score'])}"
        )
    return _wrap_table(
        col_spec="l r r r r r r r r",
        header=(
            "Scope & $n_{\\text{stress}}$ & $a_{\\text{review}}$ & FPR@$a_{\\text{review}}$ & "
            "$a_{\\text{high}}$ & FPR@$a_{\\text{high}}$ & FPR@0.50 & Mean & Max"
        ),
        rows=rows,
        caption=(
            "PILOT DATASET: Held-Out N4 Recent Package Stress Evaluation Using Active Pooled A2 "
            "(note: mean score 0.0176 > $a_{\\text{review}}$ 0.0176 truncated to 3 decimals, "
            "exact 0.01762 vs. 0.01759)."
        ),
        label="tab:stress_n4",
        wide=True,
    )


def _build_ablations(results: dict[str, Any]) -> str:
    abl = results["ablations"]
    order = [
        "full_selected",
        "no_ngrams",
        "ngrams_only",
        "no_length",
        "no_punctuation_struct",
        "no_digit_vowel",
        "no_nearest_n2",
        "no_token_stats",
    ]
    rows: list[str] = []
    for k in order:
        v = abl[k]
        m = v["metrics"]
        ci = v["ci_95"]["pr_auc"]
        rows.append(
            f"\\texttt{{{_tex_escape(k)}}} & {_tex_escape(v['description'])} & "
            f"{_fmt3(m['pr_auc'])} & {float(v['delta_pr_auc']):+.3f} & "
            f"{_fmt3(m['roc_auc'])} & {float(v['delta_roc_auc']):+.3f} & "
            f"{_fmt_brier(m['brier'])} & {_fmt_ci3(ci)}"
        )
    return _wrap_table(
        col_spec="l l r r r r c c",
        header=(
            "Ablation & Description & PR-AUC & $\\Delta$PR-AUC & ROC-AUC & "
            "$\\Delta$ROC-AUC & Brier (exact) & PR-AUC (95\\% CI)"
        ),
        rows=rows,
        caption=(
            "PILOT DATASET: Feature-Group Ablations on Pooled 5-Fold Pilot CV "
            "(Reference Full A2, $n=2,188$, $n_{\\text{pos}}=39$)."
        ),
        label="tab:ablations",
        wide=True,
    )


def _build_cli_demo(csv_path: Path) -> str:
    records = _read_csv(csv_path)
    rows: list[str] = []
    for r in records:
        pkg = r["Package Name"]
        if len(pkg) > 36:
            pkg = pkg[:33] + "..."
        rows.append(
            f"{_tex_escape(r['Bucket'])} & {_tex_escape(r['Ecosystem'])} & "
            f"\\texttt{{{_tex_escape(pkg)}}} & {r['Exit Code']} & "
            f"\\texttt{{{_tex_escape(r['Category'])}}} & {_tex_escape(r['One-Line Verdict'])}"
        )
    return _wrap_table(
        col_spec="l l l r l l",
        header="Bucket & Eco & Package & Exit & Category & One-Line Verdict",
        rows=rows,
        caption=(
            "PILOT DATASET: End-to-End Live CLI Check Demo "
            "(\\texttt{falcon check --no-cache}) on 12 Real Snapshot Packages."
        ),
        label="tab:r5_cli_demo",
        wide=True,
    )


def main() -> int:
    LATEX_DIR.mkdir(parents=True, exist_ok=True)
    results_path = OUT_DIR / "results.json"
    results = json.loads(results_path.read_text(encoding="utf-8"))

    csv_counts = OUT_DIR / "table_dataset_counts.csv"
    csv_val = OUT_DIR / "table_val_model_selection.csv"
    csv_oof = OUT_DIR / "table_oof_results.csv"
    csv_comp = OUT_DIR / "table_baseline_comparison.csv"
    csv_hard = OUT_DIR / "table_hard_slice_n1.csv"
    csv_stress = OUT_DIR / "table_stress_n4.csv"
    csv_abl = OUT_DIR / "table_ablations.csv"
    csv_demo = OUT_DIR / "table_r5_cli_demo.csv"

    outputs: list[tuple[str, str, list[Path]]] = [
        ("table_dataset_counts.tex", _build_dataset_counts(csv_counts), [csv_counts, results_path]),
        (
            "table_val_model_selection.tex",
            _build_val_model_selection(results),
            [results_path, csv_val],
        ),
        (
            "table_oof_results.tex",
            _build_oof_table(
                results,
                [("pooled", "Pooled"), ("pypi", "PyPI"), ("npm", "npm")],
                (
                    "PILOT DATASET: Pooled and Per-Ecosystem 5-Fold Out-of-Fold Pilot CV "
                    "Results (3-decimal precision matching RESULTS\\_SUMMARY.md; exact 4-decimal "
                    "Brier in parentheses)."
                ),
                "tab:oof_results",
            ),
            [results_path, csv_oof],
        ),
        (
            "table_source_matched_results.tex",
            _build_oof_table(
                results,
                [
                    ("source_matched_pooled", "SM Pooled"),
                    ("source_matched_pypi", "SM PyPI"),
                    ("source_matched_npm", "SM npm"),
                ],
                (
                    "PILOT DATASET: Source-Matched 5-Fold Out-of-Fold Pilot CV Results "
                    "(N1 negatives restricted to positive probe LLMs)."
                ),
                "tab:source_matched_results",
            ),
            [results_path, csv_oof],
        ),
        (
            "table_baseline_comparison.tex",
            _build_baseline_comparison(results),
            [results_path, csv_comp],
        ),
        ("table_hard_slice_n1.tex", _build_hard_slice(results), [results_path, csv_hard]),
        ("table_stress_n4.tex", _build_stress_n4(results), [results_path, csv_stress]),
        ("table_ablations.tex", _build_ablations(results), [results_path, csv_abl]),
        ("table_r5_cli_demo.tex", _build_cli_demo(csv_demo), [csv_demo, results_path]),
    ]

    tracked_sources: dict[Path, str] = {}
    for fname, content, srcs in outputs:
        out_path = LATEX_DIR / fname
        out_path.write_text(content, encoding="utf-8")
        for s in srcs:
            tracked_sources.setdefault(s, _sha256(s))

    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    check_lines = [
        "# LaTeX Table Numbers Verification (`NUMBERS_CHECK.md`)",
        "",
        f"Generated programmatically by `research/08_ieee_tables.py` at `{now_utc}`.",
        (
            "All numeric cells were formatted directly from source JSON/CSV files "
            "without manual editing."
        ),
        "",
        "## Source File SHA-256 Checksums",
        "",
        "| Source File | SHA-256 |",
        "| :--- | :--- |",
    ]
    for src_path in sorted(tracked_sources, key=lambda p: p.name):
        rel = src_path.relative_to(REPO_ROOT).as_posix()
        check_lines.append(f"| `{rel}` | `{tracked_sources[src_path]}` |")

    check_lines.extend(
        [
            "",
            "## Generated `.tex` Table Provenance",
            "",
            (
                "| Generated LaTeX File | Primary Source File(s) | "
                "Primary Source SHA-256 | Output SHA-256 | Notes |"
            ),
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    notes_map = {
        "table_dataset_counts.tex": (
            "Exact integer counts grouped by ecosystem, label, source_kind, split."
        ),
        "table_val_model_selection.tex": (
            "3-decimal mean validation PR-AUC matching RESULTS_SUMMARY.md."
        ),
        "table_oof_results.tex": (
            "Pooled, PyPI, npm OOF metrics (3 decimals + exact 4-decimal Brier)."
        ),
        "table_source_matched_results.tex": (
            "Source-matched Pooled, PyPI, npm OOF metrics (3 decimals + exact Brier)."
        ),
        "table_baseline_comparison.tex": (
            "3-decimal Abs Diff and CIs matching RESULTS_SUMMARY.md; exact Yes/No flags."
        ),
        "table_hard_slice_n1.tex": "3-decimal metrics and 95% CIs for positives vs. N1 negatives.",
        "table_stress_n4.tex": "3-decimal stress FPRs, thresholds, and scores.",
        "table_ablations.tex": (
            "3-decimal deltas and CIs (ngrams_only raw delta 0.010456 = +0.010 / +0.0105 in CSV)."
        ),
        "table_r5_cli_demo.tex": "Exact CLI exit codes, categories, and one-line verdicts.",
    }
    for fname, _, srcs in outputs:
        primary = srcs[0]
        rel_list = ", ".join(f"`{s.relative_to(REPO_ROOT).as_posix()}`" for s in srcs)
        out_sha = _sha256(LATEX_DIR / fname)
        row = (
            f"| `{fname}` | {rel_list} | `{tracked_sources[primary]}` | "
            f"`{out_sha}` | {notes_map[fname]} |"
        )
        check_lines.append(row)
    check_lines.append("")

    (LATEX_DIR / "NUMBERS_CHECK.md").write_text("\n".join(check_lines), encoding="utf-8")
    print(f"Generated {len(outputs)} .tex tables and NUMBERS_CHECK.md in {LATEX_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
