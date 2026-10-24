"""Verdict rendering and formatting per APP_FLOW F6.2."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from typing import Any

from falcon.domain.types import Candidate, Tier, Verdict


def should_use_color() -> bool:
    """Return True if output is a TTY and NO_COLOR environment variable is not set."""
    return sys.stdout.isatty() and "NO_COLOR" not in os.environ


def get_tier_marker(tier: Tier, color: bool = True) -> str:
    """Get the tier marker with optional ANSI color codes (APP_FLOW F6.2)."""
    if not color:
        if tier == Tier.HIGH:
            return "✖ HIGH"
        elif tier == Tier.REVIEW:
            return "▲ REVIEW"
        else:
            return "✔ LOW"

    if tier == Tier.HIGH:
        return "\033[91m✖ HIGH\033[0m"
    elif tier == Tier.REVIEW:
        return "\033[93m▲ REVIEW\033[0m"
    else:
        return "\033[92m✔ LOW\033[0m"


def format_verdict_text(
    verdict: Verdict,
    candidate: Candidate,
    verbose: bool = False,
    color: bool | None = None,
) -> str:
    """Render human-readable text for a candidate check per APP_FLOW F6.2.

    Rules:
    - Marker: ✖ HIGH / ▲ REVIEW / ✔ LOW
    - Explanation and up to 5 evidence messages
    - Verbose (-v) shows model version id and resolution details
    """
    use_color = should_use_color() if color is None else color
    marker = get_tier_marker(verdict.tier, color=use_color)
    eco = candidate.ecosystem
    eco_str = eco.value if hasattr(eco, "value") else str(eco)

    lines: list[str] = [
        f"{marker} {candidate.raw} ({eco_str})",
        f"  Explanation: {verdict.explanation}",
    ]

    # Show up to 5 evidence messages
    if verdict.evidence:
        lines.append("  Evidence:")
        for item in verdict.evidence[:5]:
            lines.append(f"    - {item.message}")

    if verbose:
        lines.append("  Details:")
        lines.append(f"    - Resolution: {verdict.resolution.value}")
        if verdict.score is not None:
            lines.append(f"    - Score: {verdict.score:.3f}")
        if verdict.model_version_id is not None:
            lines.append(f"    - Model version ID: {verdict.model_version_id}")
        lines.append(f"    - Fusion config ID: {verdict.fusion_config_id}")
        lines.append(f"    - Watchlisted: {verdict.watchlisted}")
        lines.append(f"    - Persisted: {verdict.persisted}")

    return "\n".join(lines)


def format_verdict_json(
    verdict: Verdict,
    candidate: Candidate,
    latency_ms: int | None = None,
    from_cache: bool | None = None,
) -> str:
    """Render machine-readable JSON for a verdict per TRD §5.1 / APP_FLOW F6.2."""
    eco = candidate.ecosystem
    eco_str = eco.value if hasattr(eco, "value") else str(eco)
    data: dict[str, Any] = {
        "identifier": candidate.raw,
        "normalized": verdict.evidence[0].message if False else candidate.normalized,
        "ecosystem": eco_str,
        "resolution": verdict.resolution.value,
        "tier": verdict.tier.value,
        "category": verdict.category,
        "score": verdict.score,
        "model_version_id": verdict.model_version_id,
        "fusion_config_id": verdict.fusion_config_id,
        "evidence": [asdict(e) for e in verdict.evidence],
        "explanation": verdict.explanation,
        "watchlisted": verdict.watchlisted,
        "persisted": verdict.persisted,
    }
    if latency_ms is not None:
        data["latency_ms"] = latency_ms
    if from_cache is not None:
        data["from_cache"] = from_cache
    return json.dumps(data, indent=2)
