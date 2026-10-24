"""Integration tests for pipeline orchestrator run_check (TRD §6.5, AC-05.1, AC-06.1, AC-07.3)."""
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine

from falcon.domain.errors import InvalidIdentifier, ModelNotAvailable
from falcon.domain.types import (
    Candidate,
    Ecosystem,
    PackageMetadata,
    RegistryResult,
    Resolution,
    Source,
    Tier,
)
from falcon.pipeline import Deps, run_check
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    CheckRequestsRepository,
    DatasetSnapshotsRepository,
    ModelVersionsRepository,
    VerdictsRepository,
    WatchlistRepository,
)
from tests.fakes import FakeModelA, FakeModelB


@pytest.fixture
def test_engine(tmp_path: Path) -> Engine:
    """Migrated database engine with fake model versions registered (AC-07.3)."""
    db_file = tmp_path / "pipeline_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    # Register fake model versions A (id=1) and B (id=2) for foreign key validity
    snap_repo = DatasetSnapshotsRepository(engine)
    snap = snap_repo.create(
        name="test_snap",
        row_count=100,
        sha256="0" * 64,
        split_seed=42,
        config_json='{"split": {"train": 0.7}}',
    )
    mv_repo = ModelVersionsRepository(engine)
    mv_repo.create(
        model_type="A",
        version="v0.1.0-fake",
        variant="A1",
        ecosystems_json='["pypi", "npm"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="models/a/fake",
        artifact_sha256="1" * 64,
        feature_spec_sha256="2" * 64,
        seed=42,
        metrics_json='{"seed": 42}',
        is_active=0,
    )
    mv_repo.create(
        model_type="B",
        version="v0.1.0-fake",
        variant="iforest",
        ecosystems_json='["pypi", "npm"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="models/b/fake",
        artifact_sha256="3" * 64,
        feature_spec_sha256="4" * 64,
        seed=42,
        metrics_json='{"seed": 42}',
        is_active=0,
    )
    return engine


class MockRegistryAdapter:
    def __init__(self, result: RegistryResult, ecosystem: Ecosystem = Ecosystem.PYPI) -> None:
        self.result = result
        self.ecosystem = ecosystem
        self.lookup_calls: list[tuple[str, bool]] = []

    def normalize(self, raw: str) -> str:
        return raw.strip().lower()

    def validate(self, normalized: str) -> None:
        pass

    def lookup(self, normalized: str, *, bypass_cache: bool = False) -> RegistryResult:
        self.lookup_calls.append((normalized, bypass_cache))
        return self.result


def test_not_found_runs_only_model_a(test_engine: Engine) -> None:
    """AC-05.1: not_found branch calls Model A, never calls Model B."""
    now = datetime.now(timezone.utc)
    mock_reg = MockRegistryAdapter(
        RegistryResult(
            resolution=Resolution.NOT_FOUND,
            metadata=None,
            fetched_at=now,
            from_cache=False,
        )
    )
    model_a = FakeModelA(score=0.85, model_version_id=1)
    model_b = FakeModelB(score=0.95, model_version_id=2)

    deps = Deps(
        engine=test_engine,
        registry_adapters={Ecosystem.PYPI: mock_reg},
        model_a=model_a,
        model_b=model_b,
    )
    cand = Candidate(
        raw="fake-pkg-name",
        ecosystem=Ecosystem.PYPI,
        normalized="fake-pkg-name",
        source=Source.CLI,
    )

    verdict = run_check(cand, deps)

    assert len(model_a.calls) == 1
    assert len(model_b.calls) == 0
    assert verdict.tier == Tier.HIGH
    assert verdict.category == "LIKELY_HALLUCINATED"
    assert verdict.model_version_id == 1
    assert verdict.persisted is True

    # Verify persistence
    check_repo = CheckRequestsRepository(test_engine)
    verdict_repo = VerdictsRepository(test_engine)
    check_row = check_repo.get_by_id(1)
    assert check_row is not None
    assert check_row.status == "ok"
    assert check_row.normalized_name == "fake-pkg-name"

    verdict_row = verdict_repo.get_by_check_request_id(1)
    assert verdict_row is not None
    assert verdict_row.tier == "HIGH"
    assert verdict_row.model_version_id == 1
    assert verdict_row.fusion_config_id == 1
    assert "REGISTRY_NOT_FOUND" in verdict_row.evidence_json
    assert "A_SCORE" in verdict_row.evidence_json


def test_resolves_runs_only_model_b(test_engine: Engine) -> None:
    """AC-06.1: resolves branch calls Model B, never calls Model A."""
    now = datetime.now(timezone.utc)
    mock_reg = MockRegistryAdapter(
        RegistryResult(
            resolution=Resolution.RESOLVES,
            metadata=PackageMetadata(name="requests"),
            fetched_at=now,
            from_cache=False,
        )
    )
    model_a = FakeModelA(score=0.85, model_version_id=1)
    model_b = FakeModelB(score=0.40, model_version_id=2)

    deps = Deps(
        engine=test_engine,
        registry_adapters={Ecosystem.PYPI: mock_reg},
        model_a=model_a,
        model_b=model_b,
    )
    cand = Candidate(
        raw="requests",
        ecosystem=Ecosystem.PYPI,
        normalized="requests",
        source=Source.CLI,
    )

    verdict = run_check(cand, deps)

    assert len(model_b.calls) == 1
    assert len(model_a.calls) == 0
    assert verdict.tier == Tier.LOW
    assert verdict.category == "NO_ANOMALY_SIGNALS"
    assert verdict.model_version_id == 2
    assert verdict.persisted is True


def test_unavailable_runs_neither_model(test_engine: Engine) -> None:
    """AC-07.2: unavailable yields REVIEW/INSUFFICIENT_EVIDENCE and calls neither model."""
    now = datetime.now(timezone.utc)
    mock_reg = MockRegistryAdapter(
        RegistryResult(
            resolution=Resolution.UNAVAILABLE,
            metadata=None,
            fetched_at=now,
            from_cache=False,
            error="Connection timed out",
        )
    )
    model_a = FakeModelA(score=0.85, model_version_id=1)
    model_b = FakeModelB(score=0.95, model_version_id=2)

    deps = Deps(
        engine=test_engine,
        registry_adapters={Ecosystem.PYPI: mock_reg},
        model_a=model_a,
        model_b=model_b,
    )
    cand = Candidate(
        raw="some-pkg",
        ecosystem=Ecosystem.PYPI,
        normalized="some-pkg",
        source=Source.CLI,
    )

    verdict = run_check(cand, deps)

    assert len(model_a.calls) == 0
    assert len(model_b.calls) == 0
    assert verdict.tier == Tier.REVIEW
    assert verdict.category == "INSUFFICIENT_EVIDENCE"
    assert verdict.score is None
    assert verdict.model_version_id is None
    assert verdict.persisted is True


def test_invalid_identifier_makes_zero_registry_calls(test_engine: Engine) -> None:
    """AC-03.3: Invalid identifier writes check_request with status='invalid' and makes 0 calls."""
    mock_reg = MockRegistryAdapter(
        RegistryResult(
            resolution=Resolution.NOT_FOUND,
            metadata=None,
            fetched_at=datetime.now(timezone.utc),
            from_cache=False,
        )
    )
    deps = Deps(
        engine=test_engine,
        registry_adapters={Ecosystem.PYPI: mock_reg},
    )
    cand = Candidate(
        raw="https://evil.com/pkg",
        ecosystem=Ecosystem.PYPI,
        normalized="https://evil.com/pkg",
        source=Source.CLI,
    )

    with pytest.raises(InvalidIdentifier, match="cannot be a URL"):
        run_check(cand, deps)

    assert len(mock_reg.lookup_calls) == 0

    # Verify check_requests row with status='invalid'
    check_repo = CheckRequestsRepository(test_engine)
    rows = [check_repo.get_by_id(1)]
    assert rows[0] is not None
    assert rows[0].status == "invalid"
    assert rows[0].error_code == "INVALID_IDENTIFIER"
    assert rows[0].normalized_name is None

    # Zero verdicts
    verdict_repo = VerdictsRepository(test_engine)
    assert verdict_repo.get_by_check_request_id(1) is None


def test_missing_model_raises_model_not_available_and_logs_error(test_engine: Engine) -> None:
    """TRD §6.5: Missing model for needed branch raises ModelNotAvailable, never yields LOW."""
    now = datetime.now(timezone.utc)
    mock_reg = MockRegistryAdapter(
        RegistryResult(
            resolution=Resolution.NOT_FOUND,
            metadata=None,
            fetched_at=now,
            from_cache=False,
        )
    )
    # No model_a provided; DB has is_active=0 for all model versions
    deps = Deps(
        engine=test_engine,
        registry_adapters={Ecosystem.PYPI: mock_reg},
        model_a=None,
    )
    cand = Candidate(
        raw="unresolving-pkg",
        ecosystem=Ecosystem.PYPI,
        normalized="unresolving-pkg",
        source=Source.CLI,
    )

    with pytest.raises(ModelNotAvailable, match="No active Model A"):
        run_check(cand, deps)

    # Verify check_requests row with status='error' and MODEL_NOT_AVAILABLE
    check_repo = CheckRequestsRepository(test_engine)
    check_row = check_repo.get_by_id(1)
    assert check_row is not None
    assert check_row.status == "error"
    assert check_row.error_code == "MODEL_NOT_AVAILABLE"

    # No verdict created
    verdict_repo = VerdictsRepository(test_engine)
    assert verdict_repo.get_by_check_request_id(1) is None


def test_watchlist_attached_to_verdict(test_engine: Engine) -> None:
    """BACKEND_SCHEMA §6.2, TRD §10: Watchlist entry attaches evidence without changing tier."""
    wl_repo = WatchlistRepository(test_engine)
    wl_repo.upsert_watching(
        ecosystem="pypi",
        normalized_name="watched-candidate",
        observed_at="2026-10-24T00:00:00Z",
        run_count=3,
        source_llm_count=2,
    )

    now = datetime.now(timezone.utc)
    mock_reg = MockRegistryAdapter(
        RegistryResult(
            resolution=Resolution.NOT_FOUND,
            metadata=None,
            fetched_at=now,
            from_cache=False,
        )
    )
    model_a = FakeModelA(score=0.40, model_version_id=1)  # Low score < 0.50 -> LOW
    deps = Deps(
        engine=test_engine,
        registry_adapters={Ecosystem.PYPI: mock_reg},
        model_a=model_a,
    )
    cand = Candidate(
        raw="watched-candidate",
        ecosystem=Ecosystem.PYPI,
        normalized="watched-candidate",
        source=Source.CLI,
    )

    verdict = run_check(cand, deps)

    assert verdict.tier == Tier.LOW
    assert verdict.category == "NOT_FOUND_LOW_SIGNAL"
    assert verdict.watchlisted is True
    codes = [e.code for e in verdict.evidence]
    assert "WATCHLISTED_NAME" in codes


def test_db_failure_sets_persisted_false(test_engine: Engine) -> None:
    """TRD §6.5 row 6: Persistence failure logs error and returns verdict with persisted=False."""
    now = datetime.now(timezone.utc)
    mock_reg = MockRegistryAdapter(
        RegistryResult(
            resolution=Resolution.NOT_FOUND,
            metadata=None,
            fetched_at=now,
            from_cache=False,
        )
    )
    model_a = FakeModelA(score=0.85, model_version_id=999)  # FK violation (id 999 does not exist)
    deps = Deps(
        engine=test_engine,
        registry_adapters={Ecosystem.PYPI: mock_reg},
        model_a=model_a,
    )
    cand = Candidate(
        raw="test-pkg",
        ecosystem=Ecosystem.PYPI,
        normalized="test-pkg",
        source=Source.CLI,
    )

    verdict = run_check(cand, deps)

    # Verdict was successfully computed despite DB failure
    assert verdict.tier == Tier.HIGH
    assert verdict.persisted is False
