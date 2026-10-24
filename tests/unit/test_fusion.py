"""Tests for risk fusion and explanation formatting (TRD §9, APP_FLOW F5, AC-07.1–07.3)."""
from pathlib import Path

import pytest

from falcon.domain.errors import InternalError
from falcon.domain.types import (
    Ecosystem,
    EvidenceItem,
    ModelOutput,
    Resolution,
    Tier,
)
from falcon.fusion import (
    FusionConfig,
    WatchInfo,
    fuse,
    load_active_fusion_config,
)
from falcon.storage.db import get_engine, run_migrations


@pytest.fixture
def default_config() -> FusionConfig:
    return FusionConfig(
        id=1,
        version=1,
        a_review=0.5,
        a_high=0.8,
        b_review=0.95,
        b_high=0.99,
        max_missing_fraction=0.5,
        origin="default",
    )


class TestFusionDecisionTable:
    """Tests all 11 worked cases T1–T11 from APP_FLOW F5 (AC-07.1, AC-07.2)."""

    def test_t1_unavailable_yields_review_insufficient_evidence(
        self, default_config: FusionConfig
    ) -> None:
        """T1: unavailable -> REVIEW / INSUFFICIENT_EVIDENCE, score null (TRD §9 row 1)."""
        verdict = fuse(
            resolution=Resolution.UNAVAILABLE,
            a=None,
            b=None,
            cfg=default_config,
            name="pkg",
            ecosystem=Ecosystem.PYPI,
            registry_evidence=[
                EvidenceItem(code="REGISTRY_UNAVAILABLE", message="Timeout", value="Timeout")
            ],
        )
        assert verdict.tier == Tier.REVIEW
        assert verdict.category == "INSUFFICIENT_EVIDENCE"
        assert verdict.score is None
        assert verdict.resolution == Resolution.UNAVAILABLE
        assert verdict.model_version_id is None
        assert "registry unreachable" in verdict.explanation
        assert verdict.evidence[0].code == "REGISTRY_UNAVAILABLE"

    def test_t2_resolves_excessive_missing_fraction_preempts_anomaly_score(
        self, default_config: FusionConfig
    ) -> None:
        """T2: resolves, B=0.995, missing_fraction=0.6 (>0.5) -> REVIEW / INSUFFICIENT_EVIDENCE."""
        b_out = ModelOutput(
            model="B",
            score=0.995,
            evidence=[EvidenceItem(code="B_SCORE", message="0.995", value=0.995)],
            missing_fraction=0.6,
            model_version_id=4,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.RESOLVES,
            a=None,
            b=b_out,
            cfg=default_config,
            name="sparse-pkg",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.REVIEW
        assert verdict.category == "INSUFFICIENT_EVIDENCE"
        assert verdict.score == 0.995
        assert "too much metadata missing" in verdict.explanation

    def test_t3_not_found_high_score(self, default_config: FusionConfig) -> None:
        """T3: not_found, A=0.80 (boundary >= a_high) -> HIGH / LIKELY_HALLUCINATED."""
        a_out = ModelOutput(
            model="A",
            score=0.80,
            evidence=[EvidenceItem(code="A_SCORE", message="0.80", value=0.80)],
            missing_fraction=0.0,
            model_version_id=3,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.NOT_FOUND,
            a=a_out,
            b=None,
            cfg=default_config,
            name="fake-utils",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.HIGH
        assert verdict.category == "LIKELY_HALLUCINATED"
        assert verdict.score == 0.80
        assert "strongly resembles package names" in verdict.explanation

    def test_t4_not_found_review_upper(self, default_config: FusionConfig) -> None:
        """T4: not_found, A=0.79 -> REVIEW / POSSIBLY_HALLUCINATED."""
        a_out = ModelOutput(
            model="A",
            score=0.79,
            evidence=[EvidenceItem(code="A_SCORE", message="0.79", value=0.79)],
            missing_fraction=0.0,
            model_version_id=3,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.NOT_FOUND,
            a=a_out,
            b=None,
            cfg=default_config,
            name="fake-utils",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.REVIEW
        assert verdict.category == "POSSIBLY_HALLUCINATED"
        assert verdict.score == 0.79
        assert "partly resembles hallucinated names" in verdict.explanation

    def test_t5_not_found_review_lower(self, default_config: FusionConfig) -> None:
        """T5: not_found, A=0.50 (boundary >= a_review) -> REVIEW / POSSIBLY_HALLUCINATED."""
        a_out = ModelOutput(
            model="A",
            score=0.50,
            evidence=[EvidenceItem(code="A_SCORE", message="0.50", value=0.50)],
            missing_fraction=0.0,
            model_version_id=3,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.NOT_FOUND,
            a=a_out,
            b=None,
            cfg=default_config,
            name="fake-utils",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.REVIEW
        assert verdict.category == "POSSIBLY_HALLUCINATED"
        assert verdict.score == 0.50

    def test_t6_not_found_low_score(self, default_config: FusionConfig) -> None:
        """T6: not_found, A=0.49 (< a_review) -> LOW / NOT_FOUND_LOW_SIGNAL."""
        a_out = ModelOutput(
            model="A",
            score=0.49,
            evidence=[EvidenceItem(code="A_SCORE", message="0.49", value=0.49)],
            missing_fraction=0.0,
            model_version_id=3,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.NOT_FOUND,
            a=a_out,
            b=None,
            cfg=default_config,
            name="typo-pkg",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.LOW
        assert verdict.category == "NOT_FOUND_LOW_SIGNAL"
        assert verdict.score == 0.49
        assert "shows little resemblance" in verdict.explanation

    def test_t7_resolves_high_anomaly(self, default_config: FusionConfig) -> None:
        """T7: resolves, B=0.99 (boundary >= b_high), missing=0.1 ->
        HIGH / ANOMALOUS_RESOLVING_PACKAGE.
        """
        b_out = ModelOutput(
            model="B",
            score=0.99,
            evidence=[
                EvidenceItem(code="B_SCORE", message="0.99", value=0.99),
                EvidenceItem(
                    code="B_FEAT_YOUNG_PACKAGE", message="Young package (3 days old)", value=0.95
                ),
            ],
            missing_fraction=0.1,
            model_version_id=4,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.RESOLVES,
            a=None,
            b=b_out,
            cfg=default_config,
            name="new-anomalous-pkg",
            ecosystem=Ecosystem.NPM,
        )
        assert verdict.tier == Tier.HIGH
        assert verdict.category == "ANOMALOUS_RESOLVING_PACKAGE"
        assert verdict.score == 0.99
        assert "highly atypical" in verdict.explanation

    def test_t8_resolves_suspicious(self, default_config: FusionConfig) -> None:
        """T8: resolves, B=0.95 (boundary >= b_review), missing=0.1 ->
        REVIEW / SUSPICIOUS_RESOLVING_PACKAGE.
        """
        b_out = ModelOutput(
            model="B",
            score=0.95,
            evidence=[
                EvidenceItem(code="B_SCORE", message="0.95", value=0.95),
                EvidenceItem(code="B_FEAT_LOW_ADOPTION", message="Low downloads", value=0.91),
            ],
            missing_fraction=0.1,
            model_version_id=4,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.RESOLVES,
            a=None,
            b=b_out,
            cfg=default_config,
            name="suspicious-pkg",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.REVIEW
        assert verdict.category == "SUSPICIOUS_RESOLVING_PACKAGE"
        assert verdict.score == 0.95
        assert "somewhat atypical" in verdict.explanation

    def test_t9_resolves_low_anomaly(self, default_config: FusionConfig) -> None:
        """T9: resolves, B=0.94 (< b_review), missing=0.1 -> LOW / NO_ANOMALY_SIGNALS."""
        b_out = ModelOutput(
            model="B",
            score=0.94,
            evidence=[
                EvidenceItem(code="B_SCORE", message="0.94", value=0.94),
                EvidenceItem(code="B_NO_DISTINGUISHING_SIGNALS", message="No signals"),
            ],
            missing_fraction=0.1,
            model_version_id=4,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.RESOLVES,
            a=None,
            b=b_out,
            cfg=default_config,
            name="requests",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.LOW
        assert verdict.category == "NO_ANOMALY_SIGNALS"
        assert verdict.score == 0.94
        assert "no distinguishing anomaly signals" in verdict.explanation

    def test_t10_watchlist_present_does_not_change_tier(
        self, default_config: FusionConfig
    ) -> None:
        """T10: not_found, A=0.30, watch present -> LOW + WATCHLISTED_NAME,
        tier unchanged (FF-06).
        """
        a_out = ModelOutput(
            model="A",
            score=0.30,
            evidence=[EvidenceItem(code="A_SCORE", message="0.30", value=0.30)],
            missing_fraction=0.0,
            model_version_id=3,
            features={},
        )
        watch = WatchInfo(id=42, status="watching", run_count=3, source_llm_count=2)
        verdict = fuse(
            resolution=Resolution.NOT_FOUND,
            a=a_out,
            b=None,
            cfg=default_config,
            watch=watch,
            name="watched-pkg",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.LOW
        assert verdict.category == "NOT_FOUND_LOW_SIGNAL"
        assert verdict.watchlisted is True
        codes = [e.code for e in verdict.evidence]
        assert "WATCHLISTED_NAME" in codes
        assert "WATCHLIST_NAME_REGISTERED" not in codes

    def test_t11_exact_max_missing_fraction_boundary(
        self, default_config: FusionConfig
    ) -> None:
        """T11: resolves, B=0.40, missing=0.5 -> LOW (> 0.5 is false at exactly 0.5)."""
        b_out = ModelOutput(
            model="B",
            score=0.40,
            evidence=[EvidenceItem(code="B_SCORE", message="0.40", value=0.40)],
            missing_fraction=0.5,
            model_version_id=4,
            features={},
        )
        verdict = fuse(
            resolution=Resolution.RESOLVES,
            a=None,
            b=b_out,
            cfg=default_config,
            name="boundary-pkg",
            ecosystem=Ecosystem.PYPI,
        )
        assert verdict.tier == Tier.LOW
        assert verdict.category == "NO_ANOMALY_SIGNALS"


class TestEvidenceAssemblyOrder:
    def test_evidence_ordering(self, default_config: FusionConfig) -> None:
        """BACKEND_SCHEMA §6.2 order: registry -> normalized -> model -> watchlist."""
        a_out = ModelOutput(
            model="A",
            score=0.85,
            evidence=[
                EvidenceItem(code="A_SCORE", message="0.85", value=0.85),
                EvidenceItem(code="A_FEAT_TOKEN_FREQ_MEAN", message="Tokens generic", value=0.97),
            ],
            missing_fraction=0.0,
            model_version_id=3,
            features={},
        )
        reg_ev = [EvidenceItem(code="REGISTRY_NOT_FOUND", message="Not found on PyPI")]
        norm_ev = EvidenceItem(code="NORMALIZED_CHANGED", message="Normalized")
        watch = WatchInfo(
            id=1,
            status="registered",
            run_count=2,
            source_llm_count=2,
            registered_at="2026-10-24T00:00:00Z",
        )

        verdict = fuse(
            resolution=Resolution.NOT_FOUND,
            a=a_out,
            b=None,
            cfg=default_config,
            watch=watch,
            name="norm-pkg",
            ecosystem=Ecosystem.PYPI,
            registry_evidence=reg_ev,
            normalized_changed_evidence=norm_ev,
        )

        codes = [e.code for e in verdict.evidence]
        expected_order = [
            "REGISTRY_NOT_FOUND",
            "NORMALIZED_CHANGED",
            "A_SCORE",
            "A_FEAT_TOKEN_FREQ_MEAN",
            "WATCHLISTED_NAME",
            "WATCHLIST_NAME_REGISTERED",
        ]
        assert codes == expected_order


class TestFusionConfigLoader:
    def test_load_active_fusion_config(self, tmp_path: Path) -> None:
        """P3-T2: load_active_fusion_config loads seeded v1 from DB."""
        db_file = tmp_path / "fusion.db"
        engine = get_engine(db_file)
        run_migrations(engine)

        cfg = load_active_fusion_config(engine)
        assert cfg.version == 1
        assert cfg.is_active == 1
        assert cfg.a_review == 0.5
        assert cfg.a_high == 0.8
        assert cfg.b_review == 0.95
        assert cfg.b_high == 0.99
        assert cfg.max_missing_fraction == 0.5

    def test_load_active_fusion_config_missing_raises(self, tmp_path: Path) -> None:
        """P3-T2: Raises InternalError when no active fusion config exists."""
        db_file = tmp_path / "fusion_empty.db"
        engine = get_engine(db_file)
        run_migrations(engine)
        with engine.connect() as conn:
            conn.connection.cursor().execute("UPDATE fusion_configs SET is_active = 0")
            conn.connection.commit()

        with pytest.raises(InternalError, match="No active fusion configuration found"):
            load_active_fusion_config(engine)
