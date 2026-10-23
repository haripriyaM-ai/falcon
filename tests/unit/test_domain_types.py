"""Tests for domain types and errors per TRD §4."""
from datetime import datetime, timezone

import pytest

from falcon.domain.errors import (
    FalconError,
    InternalError,
    InvalidIdentifier,
    ModelNotAvailable,
    UnsupportedEcosystem,
)
from falcon.domain.types import (
    Candidate,
    Ecosystem,
    EvidenceItem,
    ModelOutput,
    PackageMetadata,
    RegistryResult,
    Resolution,
    Source,
    Tier,
    Verdict,
)


def test_enums() -> None:
    """Verifies enum string values match TRD §4 exactly."""
    assert Ecosystem.PYPI.value == "pypi"
    assert Ecosystem.NPM.value == "npm"

    assert Resolution.RESOLVES.value == "resolves"
    assert Resolution.NOT_FOUND.value == "not_found"
    assert Resolution.UNAVAILABLE.value == "unavailable"

    assert Tier.LOW.value == "LOW"
    assert Tier.REVIEW.value == "REVIEW"
    assert Tier.HIGH.value == "HIGH"

    assert Source.CLI.value == "cli"
    assert Source.API.value == "api"
    assert Source.IDE.value == "ide"
    assert Source.MONITOR.value == "monitor"


def test_candidate_dataclass_frozen() -> None:
    """Verifies Candidate is a frozen dataclass."""
    c = Candidate(
        raw="Flask>=2.0",
        ecosystem=Ecosystem.PYPI,
        normalized="flask",
        source=Source.CLI,
        version_spec=">=2.0",
    )
    assert c.raw == "Flask>=2.0"
    assert c.ecosystem == Ecosystem.PYPI
    assert c.normalized == "flask"
    assert c.source == Source.CLI
    assert c.version_spec == ">=2.0"

    with pytest.raises(AttributeError):
        # frozen=True prevents attribute reassignment
        c.raw = "other"  # type: ignore[misc]


def test_package_metadata_and_registry_result() -> None:
    """Verifies PackageMetadata and RegistryResult fields."""
    now = datetime.now(timezone.utc)
    meta = PackageMetadata(
        name="requests",
        first_release_at=now,
        latest_release_at=now,
        release_count=50,
        maintainers=["author"],
        downloads_last_month=1000000,
        dependents_count=None,
        dependency_names=["urllib3", "certifi"],
        summary="HTTP for Humans",
        has_repo_url=True,
        payload_truncated=False,
    )
    assert meta.name == "requests"
    assert meta.payload_truncated is False

    res = RegistryResult(
        resolution=Resolution.RESOLVES,
        metadata=meta,
        fetched_at=now,
        from_cache=False,
        error=None,
    )
    assert res.resolution == Resolution.RESOLVES
    assert res.metadata is meta
    assert res.error is None


def test_evidence_model_output_verdict() -> None:
    """Verifies EvidenceItem, ModelOutput, and Verdict types."""
    item = EvidenceItem(
        code="A_SCORE",
        message="Hallucination score",
        value=0.85,
        weight=None,
    )
    assert item.code == "A_SCORE"
    assert item.value == 0.85

    out = ModelOutput(
        model="A",
        score=0.85,
        evidence=[item],
        missing_fraction=0.0,
        model_version_id=1,
        features={"length": 10.0},
    )
    assert out.model == "A"
    assert out.score == 0.85

    verdict = Verdict(
        tier=Tier.HIGH,
        category="LIKELY_HALLUCINATED",
        score=0.85,
        evidence=[item],
        explanation="Likely hallucinated package",
        resolution=Resolution.NOT_FOUND,
        model_version_id=1,
        fusion_config_id=1,
        watchlisted=False,
    )
    assert verdict.tier == Tier.HIGH
    assert verdict.resolution == Resolution.NOT_FOUND


def test_domain_errors() -> None:
    """Verifies domain errors hierarchy per TRD §4."""
    for err_cls in (InvalidIdentifier, UnsupportedEcosystem, ModelNotAvailable, InternalError):
        err = err_cls("test error")
        assert isinstance(err, FalconError)
        assert isinstance(err, Exception)
        assert str(err) == "test error"
