"""Generate IEEE-ready grayscale-friendly figures (3.5 in & 7.16 in, 600 dpi PNG + PDF),
Falcon pipeline architecture (SVG + PDF + PNG), CAPTIONS.md, and visual contact sheet.

Reads strictly from existing committed outputs without modifying or fabricating data:
  - research/outputs/results.json
  - research/outputs/r2_experiment_full.json
  - research/outputs/dataset_stats.json
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.image as mpimg
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Patch
from sklearn.metrics import precision_recall_curve, roc_curve

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = REPO_ROOT / "research" / "outputs"
IEEE_DIR = OUT_DIR / "ieee"

COL1_W = 3.50
COL2_W = 7.16
DPI = 600
PILOT_LEGEND = "Pilot dataset, n_pos = 39"

MODEL_STYLES: dict[str, dict[str, Any]] = {
    "B0": {"color": "#737373", "ls": ":", "lw": 1.15},
    "B1": {"color": "#525252", "ls": "--", "lw": 1.25},
    "A0": {"color": "#2b6cb0", "ls": "-.", "lw": 1.25},
    "A1": {"color": "#6b46c1", "ls": (0, (3, 1, 1, 1)), "lw": 1.25},
    "A2": {"color": "#b83280", "ls": (0, (5, 1.5)), "lw": 1.35},
    "selected": {"color": "#000000", "ls": "-", "lw": 1.85},
}


def _configure_rc(is_1col: bool) -> None:
    base = 7.0 if is_1col else 8.0
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": base,
            "axes.labelsize": base,
            "xtick.labelsize": 7.0 if is_1col else 7.5,
            "ytick.labelsize": 7.0 if is_1col else 7.5,
            "legend.fontsize": 7.0,
            "legend.title_fontsize": 7.0,
            "axes.linewidth": 0.7,
            "grid.linewidth": 0.45,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
            "svg.fonttype": "none",
        }
    )


def _save_pair(fig: Figure, stem: str, width_in: float) -> Path:
    IEEE_DIR.mkdir(parents=True, exist_ok=True)
    png_path = IEEE_DIR / f"{stem}.png"
    pdf_path = IEEE_DIR / f"{stem}.pdf"
    fig.set_figwidth(width_in)
    fig.savefig(png_path, dpi=DPI, bbox_inches="tight", pad_inches=0.04)
    fig.savefig(pdf_path, bbox_inches="tight", pad_inches=0.04)
    plt.close(fig)
    return png_path


def _render_dataset_composition(ds_stats: dict[str, Any]) -> Path:
    source_order = [
        ("probe", "Probe\n(label=1)"),
        ("n1_llm_resolving", "N1: LLM\nResolving"),
        ("n2_popular", "N2:\nPopular"),
        ("n3_random", "N3:\nRandom"),
        ("n4_recent", "N4:\nRecent"),
    ]
    counts: dict[tuple[str, str], int] = {}
    for row in ds_stats["role_a_by_eco_split_label_source"]:
        k = (str(row["ecosystem"]), str(row["source_kind"]))
        counts[k] = counts.get(k, 0) + int(row["count"])

    pypi_vals = [counts.get(("pypi", s), 0) for s, _ in source_order]
    npm_vals = [counts.get(("npm", s), 0) for s, _ in source_order]
    x = np.arange(len(source_order))
    width = 0.36

    ret_2col: Path | None = None
    for tag, w_in, h_in, is_1col in (
        ("1col", COL1_W, 2.55, True),
        ("2col", COL2_W, 2.85, False),
    ):
        _configure_rc(is_1col)
        fig, ax = plt.subplots(figsize=(w_in, h_in), dpi=DPI)
        bars_py = ax.bar(
            x - width / 2,
            pypi_vals,
            width,
            label="PyPI (packages)",
            color="#4a5568",
            edgecolor="black",
            linewidth=0.6,
            hatch="///",
        )
        bars_npm = ax.bar(
            x + width / 2,
            npm_vals,
            width,
            label="npm (packages)",
            color="#e2e8f0",
            edgecolor="black",
            linewidth=0.6,
            hatch="...",
        )
        for bars in (bars_py, bars_npm):
            for bar in bars:
                h = int(bar.get_height())
                ax.annotate(
                    f"{h}",
                    xy=(bar.get_x() + bar.get_width() / 2, h),
                    xytext=(0, 2),
                    textcoords="offset points",
                    ha="center",
                    va="bottom",
                    fontsize=7.0,
                )
        ax.set_xticks(x)
        ax.set_xticklabels([lbl for _, lbl in source_order], fontsize=7.0 if is_1col else 7.5)
        ax.set_xlabel("Sample Source Category (stratum)")
        ax.set_ylabel("Package Names (count)")
        ax.set_ylim(0, max(max(pypi_vals), max(npm_vals)) * 1.18)
        ax.grid(axis="y", linestyle="--", alpha=0.4)
        ax.legend(
            title=PILOT_LEGEND,
            loc="upper left",
            frameon=True,
            framealpha=0.95,
            fontsize=7.0,
            title_fontsize=7.0,
        )
        fig.tight_layout(pad=0.35)
        out = _save_pair(fig, f"fig_dataset_composition_{tag}", w_in)
        if tag == "2col":
            ret_2col = out
    assert ret_2col is not None
    return ret_2col


def _render_confusion_matrix(r2_data: dict[str, Any]) -> Path:
    specs = [
        ("pooled", "(a) Pooled (n=2,188)"),
        ("pypi", "(b) PyPI (n=1,116)"),
        ("npm", "(c) npm (n=1,072)"),
    ]
    ret_2col: Path | None = None
    for tag, w_in, nrows, ncols, h_in, is_1col in (
        ("1col", COL1_W, 3, 1, 5.45, True),
        ("2col", COL2_W, 1, 3, 2.55, False),
    ):
        _configure_rc(is_1col)
        fig, axes = plt.subplots(nrows, ncols, figsize=(w_in, h_in), dpi=DPI)
        ax_list = list(np.ravel(axes))
        for idx, (ax, (sk, panel_lbl)) in enumerate(zip(ax_list, specs)):
            m = r2_data[sk]["oof_metrics"]["selected"]
            cm = np.array([[m["tn"], m["fp"]], [m["fn"], m["tp"]]])
            ax.imshow(cm, cmap="Greys", vmin=0, vmax=float(cm.max()) * 1.1)
            ax.set_xticks([0, 1])
            ax.set_xticklabels(["Pred 0", "Pred 1"], fontsize=7.0)
            ax.set_yticks([0, 1])
            ax.set_yticklabels(["True 0", "True 1"], fontsize=7.0)
            ax.set_xlabel(f"{panel_lbl}, thr={m['threshold']:.4f}\nPredicted Class (label)")
            if is_1col or idx == 0:
                ax.set_ylabel("True Class (count)")
            for i in range(2):
                for j in range(2):
                    color = "white" if cm[i, j] > cm.max() * 0.55 else "black"
                    ax.text(
                        j,
                        i,
                        f"{cm[i, j]}\n(cnt)",
                        ha="center",
                        va="center",
                        color=color,
                        fontsize=7.5 if is_1col else 8.0,
                        fontweight="bold",
                    )
        legend_handles = [
            Patch(facecolor="#d9d9d9", edgecolor="black", label="Cell shade = packages (count)"),
            Line2D([], [], linestyle="none", label=PILOT_LEGEND),
        ]
        fig.legend(
            handles=legend_handles,
            loc="upper center",
            ncol=1 if is_1col else 2,
            frameon=True,
            fontsize=7.0,
            bbox_to_anchor=(0.5, 1.01),
        )
        fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.90 if not is_1col else 0.92), pad=0.45)
        if not is_1col:
            fig.subplots_adjust(wspace=0.35)
        out = _save_pair(fig, f"fig_confusion_matrix_{tag}", w_in)
        if tag == "2col":
            ret_2col = out
    assert ret_2col is not None
    return ret_2col


def _render_pr_curve(r2_data: dict[str, Any]) -> Path:
    specs = [("pooled", "(a) Pooled"), ("pypi", "(b) PyPI"), ("npm", "(c) npm")]
    models = ("B0", "B1", "A0", "A1", "A2", "selected")
    ret_2col: Path | None = None
    for tag, w_in, nrows, ncols, h_in, is_1col in (
        ("1col", COL1_W, 3, 1, 6.25, True),
        ("2col", COL2_W, 1, 3, 2.75, False),
    ):
        _configure_rc(is_1col)
        fig, axes = plt.subplots(
            nrows,
            ncols,
            figsize=(w_in, h_in),
            dpi=DPI,
            sharex=is_1col,
            sharey=not is_1col,
        )
        ax_list = list(np.ravel(axes))
        for idx, (ax, (sk, panel_lbl)) in enumerate(zip(ax_list, specs)):
            y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
            for m_name in models:
                p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
                prec_c, rec_c, _ = precision_recall_curve(y_t, p)
                ap = r2_data[sk]["oof_metrics"][m_name]["pr_auc"]
                st = MODEL_STYLES[m_name]
                ax.plot(
                    rec_c,
                    prec_c,
                    label=f"{m_name} ({ap:.3f})",
                    color=st["color"],
                    linestyle=st["ls"],
                    linewidth=st["lw"],
                )
            ax.set_xlim(0.0, 1.0)
            ax.set_ylim(0.0, 0.35)
            ax.grid(alpha=0.35)
            legend_title = PILOT_LEGEND if idx == 0 else f"n={len(y_t)}, n_pos={int(y_t.sum())}"
            ax.legend(
                title=legend_title,
                loc="upper right",
                fontsize=7.0,
                title_fontsize=7.0,
                ncol=1,
                framealpha=0.95,
                borderpad=0.3,
                labelspacing=0.22,
            )
            ax.set_xlabel(f"{panel_lbl} (n={len(y_t)}) — Recall (TP / P)")
            if is_1col or idx == 0:
                ax.set_ylabel("Precision (TP / (TP+FP))")
        fig.tight_layout(pad=0.45)
        out = _save_pair(fig, f"fig_pr_curve_{tag}", w_in)
        if tag == "2col":
            ret_2col = out
    assert ret_2col is not None
    return ret_2col


def _render_roc_curve(r2_data: dict[str, Any]) -> Path:
    specs = [("pooled", "(a) Pooled"), ("pypi", "(b) PyPI"), ("npm", "(c) npm")]
    models = ("B0", "B1", "A0", "A1", "A2", "selected")
    ret_2col: Path | None = None
    for tag, w_in, nrows, ncols, h_in, is_1col in (
        ("1col", COL1_W, 3, 1, 6.25, True),
        ("2col", COL2_W, 1, 3, 2.75, False),
    ):
        _configure_rc(is_1col)
        fig, axes = plt.subplots(
            nrows,
            ncols,
            figsize=(w_in, h_in),
            dpi=DPI,
            sharex=is_1col,
            sharey=not is_1col,
        )
        ax_list = list(np.ravel(axes))
        for idx, (ax, (sk, panel_lbl)) in enumerate(zip(ax_list, specs)):
            y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
            for m_name in models:
                p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
                fpr_c, tpr_c, _ = roc_curve(y_t, p)
                ra = r2_data[sk]["oof_metrics"][m_name]["roc_auc"]
                st = MODEL_STYLES[m_name]
                ax.plot(
                    fpr_c,
                    tpr_c,
                    label=f"{m_name} ({ra:.3f})",
                    color=st["color"],
                    linestyle=st["ls"],
                    linewidth=st["lw"],
                )
            ax.plot([0, 1], [0, 1], color="#a0a0a0", linestyle=":", linewidth=0.9)
            ax.set_xlim(0.0, 1.0)
            ax.set_ylim(0.0, 1.02)
            ax.grid(alpha=0.35)
            legend_title = PILOT_LEGEND if idx == 0 else f"n={len(y_t)}, n_pos={int(y_t.sum())}"
            ax.legend(
                title=legend_title,
                loc="lower right",
                fontsize=7.0,
                title_fontsize=7.0,
                framealpha=0.95,
                borderpad=0.3,
                labelspacing=0.22,
            )
            ax.set_xlabel(f"{panel_lbl} (n={len(y_t)}) — FPR (FP / N)")
            if is_1col or idx == 0:
                ax.set_ylabel("True Positive Rate (TP / P)")
        fig.tight_layout(pad=0.45)
        out = _save_pair(fig, f"fig_roc_curve_{tag}", w_in)
        if tag == "2col":
            ret_2col = out
    assert ret_2col is not None
    return ret_2col


def _render_calibration(r2_data: dict[str, Any]) -> Path:
    specs = [
        ("pooled", "selected", "(a) Pooled (A2)"),
        ("pypi", "A0", "(b) PyPI (A0)"),
        ("npm", "A2", "(c) npm (A2)"),
    ]
    ret_2col: Path | None = None
    for tag, w_in, nrows, ncols, h_in, is_1col in (
        ("1col", COL1_W, 3, 1, 5.85, True),
        ("2col", COL2_W, 1, 3, 2.55, False),
    ):
        _configure_rc(is_1col)
        fig, axes = plt.subplots(nrows, ncols, figsize=(w_in, h_in), dpi=DPI)
        ax_list = list(np.ravel(axes))
        for idx, (ax, (sk, m_name, panel_lbl)) in enumerate(zip(ax_list, specs)):
            y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
            p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
            qs = np.unique(np.quantile(p, np.linspace(0.0, 1.0, 6)))
            bin_confs: list[float] = []
            bin_accs: list[float] = []
            for i in range(len(qs) - 1):
                hi_cond = p <= qs[i + 1] if i == len(qs) - 2 else p < qs[i + 1]
                mask = (p >= qs[i]) & hi_cond
                if np.sum(mask) > 0:
                    bin_confs.append(float(np.mean(p[mask])))
                    bin_accs.append(float(np.mean(y_t[mask])))
            lim = max(0.05, float(max(bin_confs + bin_accs)) * 1.2) if bin_confs else 0.1
            ax.plot([0, lim], [0, lim], "k--", linewidth=1.0, alpha=0.5, label="Perfect (y = x)")
            ece_v = r2_data[sk]["oof_metrics"][m_name]["ece"]
            ax.plot(
                bin_confs,
                bin_accs,
                "o-",
                color="black",
                markerfacecolor="white",
                markeredgewidth=1.0,
                markersize=3.8,
                linewidth=1.4,
                label=f"{m_name} (ECE={ece_v:.4f})",
            )
            ax.set_xlim(0.0, lim)
            ax.set_ylim(0.0, lim)
            ax.grid(alpha=0.35)
            legend_title = PILOT_LEGEND if idx == 0 else f"n={len(y_t)}, n_pos={int(y_t.sum())}"
            ax.legend(
                title=legend_title,
                loc="lower right",
                fontsize=7.0,
                title_fontsize=7.0,
                framealpha=0.95,
                borderpad=0.3,
            )
            ax.set_xlabel(f"{panel_lbl}: Mean P(H|x) (prob.)")
            if is_1col or idx == 0:
                ax.set_ylabel("Empirical Positive Rate (ratio)")
        fig.tight_layout(pad=0.45)
        if not is_1col:
            fig.subplots_adjust(wspace=0.28)
        out = _save_pair(fig, f"fig_calibration_{tag}", w_in)
        if tag == "2col":
            ret_2col = out
    assert ret_2col is not None
    return ret_2col


def _render_score_distribution(r2_data: dict[str, Any]) -> Path:
    specs = [
        ("pooled", "selected", "(a) Pooled (A2)"),
        ("pypi", "A0", "(b) PyPI (A0)"),
        ("npm", "A2", "(c) npm (A2)"),
    ]
    ret_2col: Path | None = None
    for tag, w_in, nrows, ncols, h_in, is_1col in (
        ("1col", COL1_W, 3, 1, 5.85, True),
        ("2col", COL2_W, 1, 3, 2.55, False),
    ):
        _configure_rc(is_1col)
        fig, axes = plt.subplots(nrows, ncols, figsize=(w_in, h_in), dpi=DPI)
        ax_list = list(np.ravel(axes))
        for idx, (ax, (sk, m_name, panel_lbl)) in enumerate(zip(ax_list, specs)):
            y_t = np.array(r2_data[sk]["oof_predictions"]["y_true"])
            p = np.array(r2_data[sk]["oof_predictions"]["probs"][m_name])
            p_pos = p[y_t == 1]
            p_neg = p[y_t == 0]
            bins = np.linspace(max(0.0, float(p.min())), min(1.0, float(p.max()) + 1e-4), 25)
            n_vals_neg, _, _ = ax.hist(
                p_neg,
                bins=bins,
                density=True,
                alpha=0.55,
                color="#cbd5e0",
                edgecolor="#4a5568",
                hatch="///",
                linewidth=0.6,
                label=f"Valid (n={len(p_neg)})",
            )
            n_vals_pos, _, _ = ax.hist(
                p_pos,
                bins=bins,
                density=True,
                alpha=0.55,
                color="#2d3748",
                edgecolor="black",
                linewidth=1.1,
                label=f"Hallucinated (n={len(p_pos)})",
            )
            top_y = float(max(max(n_vals_neg), max(n_vals_pos))) * 1.25
            ax.set_ylim(0.0, top_y)
            ax.grid(alpha=0.3)
            legend_title = PILOT_LEGEND if idx == 0 else f"n={len(y_t)}, n_pos={int(y_t.sum())}"
            ax.legend(
                title=legend_title,
                loc="upper right",
                fontsize=7.0,
                title_fontsize=7.0,
                framealpha=0.95,
                borderpad=0.3,
            )
            ax.set_xlabel(f"{panel_lbl}: P(H|x) (prob.)")
            if is_1col or idx == 0:
                ax.set_ylabel("Density (1 / prob. unit)")
        fig.tight_layout(pad=0.45)
        if not is_1col:
            fig.subplots_adjust(wspace=0.28)
        out = _save_pair(fig, f"fig_score_distribution_{tag}", w_in)
        if tag == "2col":
            ret_2col = out
    assert ret_2col is not None
    return ret_2col


def _render_ablation(results: dict[str, Any]) -> Path:
    short_names = {
        "full_selected": "Full selected (A2)",
        "no_ngrams": "No n-grams (hand only)",
        "ngrams_only": "n-grams only (no hand)",
        "no_length": "No name length",
        "no_punctuation_struct": "No punct./structure",
        "no_digit_vowel": "No digits/vowels",
        "no_nearest_n2": "No nearest-N2 dist.",
        "no_token_stats": "No token-freq. stats",
    }
    abl_dict: dict[str, Any] = results["ablations"]
    labels = [short_names.get(k, k) for k in abl_dict]
    deltas = [float(v["delta_pr_auc"]) for v in abl_dict.values()]
    y_pos = np.arange(len(labels))

    ret_2col: Path | None = None
    for tag, w_in, h_in, is_1col in (
        ("1col", COL1_W, 2.80, True),
        ("2col", COL2_W, 2.90, False),
    ):
        _configure_rc(is_1col)
        fig, ax = plt.subplots(figsize=(w_in, h_in), dpi=DPI)
        colors = ["#4a5568" if d >= 0 else "#e2e8f0" for d in deltas]
        hatches = ["///" if d >= 0 else "xxx" for d in deltas]
        bars = ax.barh(y_pos, deltas, color=colors, edgecolor="black", linewidth=0.65)
        for bar, ht in zip(bars, hatches):
            bar.set_hatch(ht)
        ax.axvline(0.0, color="black", linewidth=0.9)
        ax.set_yticks(y_pos)
        ax.set_yticklabels(labels, fontsize=7.0 if is_1col else 7.5)
        ax.invert_yaxis()
        ax.set_xlabel("Δ OOF PR-AUC vs. Full A2 (PR-AUC units)")
        ax.set_ylabel("Feature Group Ablation")
        ax.grid(axis="x", alpha=0.35)
        ax.set_xlim(min(-0.0015, min(deltas) - 0.001), max(deltas) * 1.24)
        legend_handles = [
            Patch(facecolor="#4a5568", edgecolor="black", hatch="///", label="Δ PR-AUC ≥ 0"),
            Patch(facecolor="#e2e8f0", edgecolor="black", hatch="xxx", label="Δ PR-AUC < 0"),
        ]
        ax.legend(
            handles=legend_handles,
            title=PILOT_LEGEND,
            loc="lower right",
            fontsize=7.0,
            title_fontsize=7.0,
            framealpha=0.95,
        )
        fig.tight_layout(pad=0.35)
        out = _save_pair(fig, f"fig_ablation_{tag}", w_in)
        if tag == "2col":
            ret_2col = out
    assert ret_2col is not None
    return ret_2col


def _render_pipeline_architecture() -> Path:
    _configure_rc(is_1col=False)
    fig, ax = plt.subplots(figsize=(COL2_W, 3.25), dpi=DPI)
    ax.set_xlim(0.0, 106.0)
    ax.set_ylim(0.0, 46.0)
    ax.axis("off")

    def draw_box(
        x: float,
        y: float,
        w: float,
        h: float,
        text: str,
        *,
        facecolor: str = "#f7fafc",
        linestyle: str = "-",
        hatch: str = "",
        lw: float = 1.0,
        fontsize: float = 7.2,
        fontweight: str = "normal",
        text_bg: str | None = None,
    ) -> None:
        box = FancyBboxPatch(
            (x, y),
            w,
            h,
            boxstyle="round,pad=0.45,rounding_size=1.0",
            facecolor=facecolor,
            edgecolor="black",
            linestyle=linestyle,
            hatch=hatch,
            linewidth=lw,
        )
        ax.add_patch(box)
        txt_kwargs: dict[str, Any] = {}
        if text_bg is not None:
            txt_kwargs["bbox"] = {
                "boxstyle": "round,pad=0.25",
                "facecolor": text_bg,
                "edgecolor": "none",
                "alpha": 0.96,
            }
        ax.text(
            x + w / 2,
            y + h / 2,
            text,
            ha="center",
            va="center",
            fontsize=fontsize,
            fontweight=fontweight,
            **txt_kwargs,
        )

    def draw_arrow(
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        label: str = "",
        *,
        lx: float | None = None,
        ly: float | None = None,
        linestyle: str = "-",
    ) -> None:
        arr = FancyArrowPatch(
            (x1, y1),
            (x2, y2),
            arrowstyle="-|>",
            mutation_scale=9.5,
            linewidth=1.0,
            linestyle=linestyle,
            color="black",
        )
        ax.add_patch(arr)
        if label:
            tx = (x1 + x2) / 2 if lx is None else lx
            ty = (y1 + y2) / 2 if ly is None else ly
            ax.text(
                tx,
                ty,
                label,
                ha="center",
                va="center",
                fontsize=7.0,
                bbox={"boxstyle": "square,pad=0.14", "facecolor": "white", "edgecolor": "none"},
            )

    draw_box(
        1.0,
        19.5,
        15.5,
        9.5,
        "1. Interception\nCLI / API / Wrapper\n(raw identifier)",
        facecolor="#edf2f7",
        fontweight="bold",
    )
    draw_box(
        19.8,
        19.5,
        15.2,
        9.5,
        "2. Normalise &\nValidate\n(PEP 503 / npm)",
        facecolor="#edf2f7",
    )
    draw_box(
        38.3,
        19.5,
        17.2,
        9.5,
        "3. Registry Lookup\nCache -> PyPI / npm\n(+ watchlist)",
        facecolor="#e2e8f0",
        fontweight="bold",
    )

    draw_arrow(17.0, 24.25, 19.3, 24.25)
    draw_arrow(35.5, 24.25, 37.8, 24.25)

    draw_box(
        63.5,
        32.5,
        19.5,
        9.5,
        "4a. Model A (Active)\nName-only A2 + Platt\nP(H | x), n_pos = 39",
        facecolor="#cbd5e0",
        lw=1.2,
        fontweight="bold",
    )
    draw_box(
        63.5,
        19.5,
        19.5,
        9.5,
        "4b. Model B\n(implemented,\nnot evaluated)",
        facecolor="#f7fafc",
        linestyle="--",
        hatch="///",
        lw=1.0,
        text_bg="white",
    )
    draw_box(
        63.5,
        6.5,
        19.5,
        9.0,
        "4c. Registry Outage\n(skip Model A & B)",
        facecolor="#ffffff",
        linestyle=":",
        lw=0.9,
    )

    draw_arrow(56.0, 26.8, 63.0, 37.2, "not_found", lx=59.2, ly=34.5)
    draw_arrow(56.0, 24.25, 63.0, 24.25, "resolves", lx=59.5, ly=26.1, linestyle="--")
    draw_arrow(56.0, 21.5, 63.0, 11.0, "unavail.", lx=59.0, ly=13.8, linestyle=":")

    draw_box(
        87.0,
        17.5,
        17.5,
        15.0,
        "5. Risk Fusion &\nVerdict Engine\n(a_review, a_high)\n-> LOW / REVIEW /\nHIGH + Evidence",
        facecolor="#e2e8f0",
        lw=1.1,
        fontweight="bold",
    )

    draw_arrow(83.5, 37.2, 87.0, 29.0)
    draw_arrow(83.5, 24.25, 86.5, 25.0, linestyle="--")
    draw_arrow(83.5, 11.0, 87.0, 20.5, linestyle=":")

    legend_handles = [
        Patch(facecolor="#cbd5e0", edgecolor="black", label="Evaluated in pilot"),
        Patch(
            facecolor="#f7fafc",
            edgecolor="black",
            linestyle="--",
            hatch="///",
            label="Model B: implemented, not evaluated",
        ),
        Patch(facecolor="#ffffff", edgecolor="black", linestyle=":", label="Fallback path"),
    ]
    ax.legend(
        handles=legend_handles,
        loc="lower left",
        bbox_to_anchor=(0.01, 0.0),
        ncol=3,
        fontsize=7.0,
        frameon=True,
    )

    IEEE_DIR.mkdir(parents=True, exist_ok=True)
    svg_path = IEEE_DIR / "fig_pipeline_architecture.svg"
    pdf_path = IEEE_DIR / "fig_pipeline_architecture.pdf"
    png_path = IEEE_DIR / "fig_pipeline_architecture.png"
    fig.tight_layout(pad=0.25)
    fig.savefig(svg_path, bbox_inches="tight", pad_inches=0.04)
    fig.savefig(pdf_path, bbox_inches="tight", pad_inches=0.04)
    fig.savefig(png_path, dpi=DPI, bbox_inches="tight", pad_inches=0.04)
    plt.close(fig)
    return png_path


def _render_contact_sheet(image_paths: list[tuple[str, Path]]) -> Path:
    n_imgs = len(image_paths)
    ncols = 2
    nrows = (n_imgs + 1) // 2
    fig, axes = plt.subplots(nrows, ncols, figsize=(13.0, 3.8 * nrows), dpi=220)
    ax_list = list(np.ravel(axes))
    for ax, (label, p) in zip(ax_list, image_paths):
        img = mpimg.imread(str(p))
        ax.imshow(img)
        ax.set_title(label, fontsize=9, fontweight="bold", pad=4)
        ax.set_xticks([])
        ax.set_yticks([])
    for ax in ax_list[n_imgs:]:
        ax.axis("off")
    fig.tight_layout(pad=0.8)
    out = IEEE_DIR / "contact_sheet.png"
    fig.savefig(out, dpi=220, bbox_inches="tight", pad_inches=0.1)
    plt.close(fig)
    return out


def _write_captions(results: dict[str, Any]) -> Path:
    n_total = int(results["snapshot"]["row_count"])
    n_core = sum(int(v) for v in results["strata_core"].values())
    n_stress = n_total - n_core
    sc = results["strata_core"]

    oof = results["oof_results"]
    sel_p = oof["pooled"]["selected"]["metrics"]
    sel_py = oof["pypi"]["selected"]["metrics"]
    sel_np = oof["npm"]["selected"]["metrics"]
    b0_p = oof["pooled"]["B0"]["metrics"]
    a2_p = oof["pooled"]["A2"]["metrics"]

    abl = results["ablations"]
    ng_only_pr = abl["ngrams_only"]["metrics"]["pr_auc"]
    ng_only_d = abl["ngrams_only"]["delta_pr_auc"]
    mv = results["saved_model_version"]
    a_rev = mv["calibration"]["a_review"]

    lines = [
        "# IEEE Figure Captions (Factual Numbers from `results.json`)",
        "",
        (
            f"1. **Pipeline Architecture (`fig_pipeline_architecture`):** "
            f"End-to-end Falcon dependency verification workflow evaluated on "
            f"`n = {n_total}` snapshot packages (`n_pos = {sel_p['n_pos']}`), "
            f"routing `not_found` lookups to active Model A (`version = {mv['version']}`, "
            f"`a_review = {a_rev:.6f}`) while leaving Model B implemented but unevaluated."
        ),
        (
            f"2. **Dataset Composition (`fig_dataset_composition`):** "
            f"Package counts across sample categories in snapshot `{results['snapshot']['name']}` "
            f"(`n = {n_total}` unique normalized names: `{n_core}` core 5-fold CV rows with "
            f"PyPI `n_pos = {sc['pypi:1']}`, PyPI `n_neg = {sc['pypi:0']}`, "
            f"npm `n_pos = {sc['npm:1']}`, npm `n_neg = {sc['npm:0']}`, plus `{n_stress}` "
            f"held-out `N4` recent stress negatives)."
        ),
        (
            f"3. **Confusion Matrices (`fig_confusion_matrix`):** "
            f"Out-of-fold 5-fold pilot CV confusion matrices for validation-selected models "
            f"(`n = {sel_p['n']}` pooled with `n_pos = {sel_p['n_pos']}`, yielding "
            f"`TP = {sel_p['tp']}`, `FP = {sel_p['fp']}`, `TN = {sel_p['tn']}`, "
            f"`FN = {sel_p['fn']}` at threshold `{sel_p['threshold']:.4f}`; "
            f"PyPI `n = {sel_py['n']}`, `TP = {sel_py['tp']}`; "
            f"npm `n = {sel_np['n']}`, `TP = {sel_np['tp']}`)."
        ),
        (
            f"4. **Precision-Recall Curves (`fig_pr_curve`):** "
            f"Out-of-fold Precision-Recall curves across pooled (`n = {sel_p['n']}`, "
            f"`n_pos = {sel_p['n_pos']}`), PyPI (`n = {sel_py['n']}`, "
            f"`n_pos = {sel_py['n_pos']}`), "
            f"and npm (`n = {sel_np['n']}`, `n_pos = {sel_np['n_pos']}`), achieving PR-AUC "
            f"`{sel_p['pr_auc']:.3f}` pooled (vs. B0 `{b0_p['pr_auc']:.3f}`), "
            f"`{sel_py['pr_auc']:.3f}` on PyPI, and `{sel_np['pr_auc']:.3f}` on npm."
        ),
        (
            f"5. **ROC Curves (`fig_roc_curve`):** "
            f"Out-of-fold Receiver Operating Characteristic curves across pooled "
            f"(`n = {sel_p['n']}`, `n_pos = {sel_p['n_pos']}`), PyPI (`n = {sel_py['n']}`, "
            f"`n_pos = {sel_py['n_pos']}`), and npm (`n = {sel_np['n']}`, "
            f"`n_pos = {sel_np['n_pos']}`), yielding ROC-AUC `{sel_p['roc_auc']:.3f}` pooled, "
            f"`{sel_py['roc_auc']:.3f}` on PyPI, and `{sel_np['roc_auc']:.3f}` on npm."
        ),
        (
            f"6. **Calibration Reliability (`fig_calibration`):** "
            f"Quantile-binned calibration reliability curves for Platt-scaled (`sigmoid`) "
            f"out-of-fold predictions (`n = {sel_p['n']}`, `n_pos = {sel_p['n_pos']}`), "
            f"with Expected Calibration Error `ECE = {sel_p['ece']:.4f}` pooled "
            f"(`Brier = {sel_p['brier']:.4f}`), `{oof['pypi']['A0']['metrics']['ece']:.4f}` "
            f"on PyPI (`A0`), and `{oof['npm']['A2']['metrics']['ece']:.4f}` on npm (`A2`)."
        ),
        (
            f"7. **Score Distributions (`fig_score_distribution`):** "
            f"Calibrated out-of-fold `P(H | x)` density histograms for valid vs. hallucinated "
            f"packages across pooled (`n = {sel_p['n']}`, `n_pos = {sel_p['n_pos']}`, "
            f"`n_neg = {sel_p['n_neg']}`), PyPI (`A0`, `n_pos = {sel_py['n_pos']}`), "
            f"and npm (`A2`, `n_pos = {sel_np['n_pos']}`)."
        ),
        (
            f"8. **Feature Ablations (`fig_ablation`):** "
            f"Change in pooled 5-fold CV OOF PR-AUC (`n = {a2_p['n']}`, "
            f"`n_pos = {a2_p['n_pos']}`) relative to full `A2` (`PR-AUC = {a2_p['pr_auc']:.4f}`), "
            f"where removing all hand-crafted features (`ngrams_only`) yields the largest change "
            f"(`PR-AUC = {ng_only_pr:.4f}`, `Δ = +{ng_only_d:.4f}`)."
        ),
        "",
    ]
    cap_path = IEEE_DIR / "CAPTIONS.md"
    cap_path.write_text("\n".join(lines), encoding="utf-8")
    return cap_path


def main() -> int:
    results = json.loads((OUT_DIR / "results.json").read_text(encoding="utf-8"))
    r2_data = json.loads((OUT_DIR / "r2_experiment_full.json").read_text(encoding="utf-8"))
    ds_stats = json.loads((OUT_DIR / "dataset_stats.json").read_text(encoding="utf-8"))

    arch_png = _render_pipeline_architecture()
    comp_png = _render_dataset_composition(ds_stats)
    cm_png = _render_confusion_matrix(r2_data)
    pr_png = _render_pr_curve(r2_data)
    roc_png = _render_roc_curve(r2_data)
    cal_png = _render_calibration(r2_data)
    dist_png = _render_score_distribution(r2_data)
    abl_png = _render_ablation(results)

    contact = _render_contact_sheet(
        [
            ("fig_pipeline_architecture (7.16 in SVG/PDF)", arch_png),
            ("fig_dataset_composition_2col", comp_png),
            ("fig_confusion_matrix_2col", cm_png),
            ("fig_pr_curve_2col", pr_png),
            ("fig_roc_curve_2col", roc_png),
            ("fig_calibration_2col", cal_png),
            ("fig_score_distribution_2col", dist_png),
            ("fig_ablation_2col", abl_png),
        ]
    )
    cap_path = _write_captions(results)
    print(f"Generated IEEE figures in: {IEEE_DIR}")
    print(f"Contact sheet: {contact}")
    print(f"Captions: {cap_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
