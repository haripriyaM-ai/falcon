"""Unit tests for feedback storage (BACKEND_SCHEMA §3.3, IMPLEMENTATION_PLAN P4-T4, AC-09.2)."""
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    CheckRequestsRepository,
    DatasetSnapshotsRepository,
    FeedbackRepository,
    FusionConfigsRepository,
    ModelVersionsRepository,
    VerdictsRepository,
)


@pytest.fixture
def db_engine(tmp_path: Path) -> Engine:
    """Fixture providing a migrated SQLite database with sample verdict."""
    db_file = tmp_path / "feedback_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    # Setup foreign key entities
    snap_repo = DatasetSnapshotsRepository(engine)
    snap = snap_repo.create(
        name="test_snap",
        row_count=10,
        sha256="0" * 64,
        split_seed=42,
        config_json="{}",
    )

    mv_repo = ModelVersionsRepository(engine)
    mv = mv_repo.create(
        model_type="A",
        version="v1",
        variant="A1",
        ecosystems_json='["pypi"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="models/a",
        artifact_sha256="1" * 64,
        feature_spec_sha256="2" * 64,
        seed=42,
        metrics_json="{}",
        is_active=0,
    )

    fc_repo = FusionConfigsRepository(engine)
    fc = fc_repo.get_active()
    assert fc is not None

    chk_repo = CheckRequestsRepository(engine)
    chk = chk_repo.create(
        source="cli",
        raw_identifier="pkg-test",
        ecosystem="pypi",
        status="ok",
        normalized_name="pkg-test",
    )

    verdict_repo = VerdictsRepository(engine)
    _ = verdict_repo.create(
        check_request_id=chk.id,
        ecosystem="pypi",
        normalized_name="pkg-test",
        resolution="not_found",
        tier="HIGH",
        category="LIKELY_HALLUCINATED",
        score=0.85,
        model_version_id=mv.id,
        fusion_config_id=fc.id,
        explanation="Likely hallucinated test package",
    )

    return engine


def test_feedback_append_only_and_multi_rows(db_engine: Engine) -> None:
    """AC-09.2: Feedback is append-only; multiple rows per verdict are permitted."""
    fb_repo = FeedbackRepository(db_engine)

    # 1. Initial CLI action: user overrides
    row1 = fb_repo.create(
        verdict_id=1,
        action="overridden",
        source="cli",
        note="Developer chose to force install",
    )
    assert row1.id is not None
    assert row1.verdict_id == 1
    assert row1.action == "overridden"
    assert row1.source == "cli"

    # 2. Later API action: developer marks confirmed_risk
    row2 = fb_repo.create(
        verdict_id=1,
        action="confirmed_risk",
        source="api",
        note="Confirmed malicious package found in testing",
    )
    assert row2.id is not None
    assert row2.id != row1.id
    assert row2.action == "confirmed_risk"
    assert row2.source == "api"

    # 3. Retrieve all feedback rows for verdict
    items = fb_repo.get_by_verdict_id(1)
    assert len(items) == 2
    assert [item.action for item in items] == ["overridden", "confirmed_risk"]


def test_feedback_foreign_key_constraint(db_engine: Engine) -> None:
    """Inserting feedback for a non-existent verdict raises IntegrityError."""
    fb_repo = FeedbackRepository(db_engine)
    with pytest.raises((IntegrityError, sqlite3.IntegrityError)):
        fb_repo.create(
            verdict_id=999999,
            action="installed",
            source="cli",
        )


def test_feedback_check_constraints(db_engine: Engine) -> None:
    """Check constraints enforce valid actions, sources, and note length."""
    fb_repo = FeedbackRepository(db_engine)

    # Invalid action
    with pytest.raises((IntegrityError, sqlite3.IntegrityError)):
        fb_repo.create(
            verdict_id=1,
            action="invalid_action",
            source="cli",
        )

    # Invalid source
    with pytest.raises((IntegrityError, sqlite3.IntegrityError)):
        fb_repo.create(
            verdict_id=1,
            action="installed",
            source="unknown_source",
        )

    # Note exceeding 1000 characters
    long_note = "x" * 1001
    with pytest.raises((IntegrityError, sqlite3.IntegrityError)):
        fb_repo.create(
            verdict_id=1,
            action="installed",
            source="cli",
            note=long_note,
        )
