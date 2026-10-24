"""Risk fusion engine and explanation generator.

Implements TRD §9, APP_FLOW F5, APP_FLOW F6.1, and BACKEND_SCHEMA §6.2.
Pure function fuse() maps registry results and model outputs to tiered verdicts.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine

from falcon.domain.errors import InternalError
from falcon.domain.types import (
    Ecosystem,
    EvidenceItem,
    ModelOutput,
    Resolution,
    Tier,
    Verdict,
)


@dataclass(frozen=True)
class FusionConfig:
    """Threshold configuration for risk fusion (BACKEND_SCHEMA §2.5)."""

    id: int
    version: int
    a_review: float
    a_high: float
    b_review: float
    b_high: float
    max_missing_fraction: float
    origin: str = "default"
    derived_from_model_a_id: int | None = None
    derived_from_model_b_id: int | None = None
    notes: str | None = None
    is_active: int = 1
    created_at: str | None = None


@dataclass(frozen=True)
class WatchInfo:
    """Monitoring and watchlist context for an identifier (TRD §10, BACKEND_SCHEMA §5.3)."""

    id: int
    status: str
    run_count: int
    source_llm_count: int
    registered_at: str | None = None


def load_active_fusion_config(engine: Engine) -> FusionConfig:
    """Load the currently active FusionConfig from fusion_configs table (P3-T2)."""
    from falcon.storage.repositories import FusionConfigsRepository

    row = FusionConfigsRepository(engine).get_active()
    if row is None:
        raise InternalError("No active fusion configuration found")
    return FusionConfig(
        id=row.id,
        version=row.version,
        a_review=row.a_review,
        a_high=row.a_high,
        b_review=row.b_review,
        b_high=row.b_high,
        max_missing_fraction=row.max_missing_fraction,
        origin=row.origin,
        derived_from_model_a_id=row.derived_from_model_a_id,
        derived_from_model_b_id=row.derived_from_model_b_id,
        notes=row.notes,
        is_active=row.is_active,
        created_at=row.created_at,
    )


def _format_eco(ecosystem: Ecosystem | str) -> str:
    if isinstance(ecosystem, Ecosystem):
        return "PyPI" if ecosystem == Ecosystem.PYPI else "npm"
    val = str(ecosystem).lower()
    return "PyPI" if val == "pypi" else "npm"


def fuse(
    resolution: Resolution,
    a: ModelOutput | None,
    b: ModelOutput | None,
    cfg: FusionConfig,
    watch: WatchInfo | None = None,
    name: str = "",
    ecosystem: Ecosystem | str = Ecosystem.PYPI,
    registry_evidence: list[EvidenceItem] | None = None,
    normalized_changed_evidence: EvidenceItem | None = None,
) -> Verdict:
    """Fuse registry status and model outputs into a tiered Verdict (TRD §9, APP_FLOW F5).

    Evaluates TRD §9 decision table top to bottom (first match wins):
    1. unavailable -> REVIEW / INSUFFICIENT_EVIDENCE
    2. resolves + missing_fraction > max_missing -> REVIEW / INSUFFICIENT_EVIDENCE
    3. not_found + a.score >= a_high -> HIGH / LIKELY_HALLUCINATED
    4. not_found + a_review <= a.score < a_high -> REVIEW / POSSIBLY_HALLUCINATED
    5. not_found + a.score < a_review -> LOW / NOT_FOUND_LOW_SIGNAL
    6. resolves + b.score >= b_high -> HIGH / ANOMALOUS_RESOLVING_PACKAGE
    7. resolves + b_review <= b.score < b_high -> REVIEW / SUSPICIOUS_RESOLVING_PACKAGE
    8. resolves + b.score < b_review -> LOW / NO_ANOMALY_SIGNALS
    """
    eco_str = _format_eco(ecosystem)
    tier: Tier
    category: str
    score: float | None
    model_version_id: int | None
    explanation: str

    if resolution == Resolution.UNAVAILABLE:
        tier = Tier.REVIEW
        category = "INSUFFICIENT_EVIDENCE"
        score = None
        model_version_id = None
        explanation = (
            f"Falcon could not gather enough evidence for '{name}' (registry unreachable). "
            "This is not a finding of risk."
        )
    elif resolution == Resolution.RESOLVES:
        if b is None:
            raise ValueError("ModelOutput b is required when resolution is resolves")
        score = b.score
        model_version_id = b.model_version_id
        if b.missing_fraction > cfg.max_missing_fraction:
            tier = Tier.REVIEW
            category = "INSUFFICIENT_EVIDENCE"
            explanation = (
                f"Falcon could not gather enough evidence for '{name}' "
                f"(too much metadata missing (fraction {b.missing_fraction:.2f})). "
                "This is not a finding of risk."
            )
        elif b.score >= cfg.b_high:
            tier = Tier.HIGH
            category = "ANOMALOUS_RESOLVING_PACKAGE"
            feat_items = [e for e in b.evidence if e.code.startswith("B_FEAT_")]
            top_ev = "; ".join(e.message for e in feat_items[:2]) or "unspecified anomaly signals"
            explanation = (
                f"'{name}' exists on {eco_str} but is highly atypical compared with the "
                f"reference sample (percentile {score:.3f}): {top_ev}. "
                "Atypical does not mean malicious."
            )
        elif b.score >= cfg.b_review:
            tier = Tier.REVIEW
            category = "SUSPICIOUS_RESOLVING_PACKAGE"
            feat_items = [e for e in b.evidence if e.code.startswith("B_FEAT_")]
            top_ev = "; ".join(e.message for e in feat_items[:2]) or "unspecified anomaly signals"
            explanation = (
                f"'{name}' exists on {eco_str} and is somewhat atypical compared with the "
                f"reference sample (percentile {score:.3f}): {top_ev}."
            )
        else:
            tier = Tier.LOW
            category = "NO_ANOMALY_SIGNALS"
            explanation = (
                f"'{name}' exists on {eco_str} and shows no distinguishing anomaly signals "
                "relative to the reference sample. This is not a safety guarantee."
            )
    elif resolution == Resolution.NOT_FOUND:
        if a is None:
            raise ValueError("ModelOutput a is required when resolution is not_found")
        score = a.score
        model_version_id = a.model_version_id
        if a.score >= cfg.a_high:
            tier = Tier.HIGH
            category = "LIKELY_HALLUCINATED"
            explanation = (
                f"'{name}' does not exist on {eco_str} and strongly resembles package names "
                f"that LLMs have hallucinated (score {score:.2f}, dataset-calibrated). "
                "Verify the name in the library's official documentation before doing "
                "anything else."
            )
        elif a.score >= cfg.a_review:
            tier = Tier.REVIEW
            category = "POSSIBLY_HALLUCINATED"
            explanation = (
                f"'{name}' does not exist on {eco_str}. Its name partly resembles hallucinated "
                f"names (score {score:.2f}, dataset-calibrated)."
            )
        else:
            tier = Tier.LOW
            category = "NOT_FOUND_LOW_SIGNAL"
            explanation = (
                f"'{name}' does not exist on {eco_str}. Its name shows little resemblance to "
                f"hallucinated names (score {score:.2f}); it may be a typo."
            )
    else:
        raise ValueError(f"Unknown resolution: {resolution}")

    # Evidence ordering (BACKEND_SCHEMA §6.2):
    # registry items -> NORMALIZED_CHANGED -> model score & features -> watchlist items
    evidence: list[EvidenceItem] = []
    if registry_evidence:
        evidence.extend(registry_evidence)
    else:
        if resolution == Resolution.NOT_FOUND:
            evidence.append(
                EvidenceItem(
                    code="REGISTRY_NOT_FOUND",
                    message=f"No package named '{name}' on {eco_str}.",
                )
            )
        elif resolution == Resolution.RESOLVES:
            evidence.append(
                EvidenceItem(
                    code="REGISTRY_RESOLVES",
                    message=f"Package '{name}' found on {eco_str}.",
                )
            )
        elif resolution == Resolution.UNAVAILABLE:
            evidence.append(
                EvidenceItem(code="REGISTRY_UNAVAILABLE", message="Registry unreachable")
            )

    if normalized_changed_evidence is not None:
        evidence.append(normalized_changed_evidence)

    if resolution == Resolution.NOT_FOUND and a is not None:
        evidence.extend(a.evidence)
    elif resolution == Resolution.RESOLVES and b is not None:
        evidence.extend(b.evidence)

    watchlisted = False
    if watch is not None:
        watchlisted = True
        watch_val: dict[str, Any] = {
            "run_count": watch.run_count,
            "source_llm_count": watch.source_llm_count,
        }
        evidence.append(
            EvidenceItem(
                code="WATCHLISTED_NAME",
                message=(
                    f"Identifier seen in {watch.run_count} probe runs across "
                    f"{watch.source_llm_count} LLMs"
                ),
                value=watch_val,
            )
        )
        if watch.status == "registered":
            reg_val: dict[str, Any] = {"registered_at": watch.registered_at or ""}
            evidence.append(
                EvidenceItem(
                    code="WATCHLIST_NAME_REGISTERED",
                    message=(
                        f"Watched package was registered at {watch.registered_at or 'unknown'}"
                    ),
                    value=reg_val,
                )
            )

    return Verdict(
        tier=tier,
        category=category,
        score=score,
        evidence=evidence,
        explanation=explanation,
        resolution=resolution,
        model_version_id=model_version_id,
        fusion_config_id=cfg.id,
        watchlisted=watchlisted,
    )
