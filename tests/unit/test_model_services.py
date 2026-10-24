"""Unit tests for ModelAService and ModelBService protocols and stubs (P3-T3)."""
from pathlib import Path

import pytest
from sqlalchemy import Engine

from falcon.domain.errors import ModelNotAvailable
from falcon.models.services import (
    ModelAService,
    ModelBService,
    load_active_model_a,
    load_active_model_b,
)
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    DatasetSnapshotsRepository,
    ModelVersionsRepository,
)


@pytest.fixture
def migrated_engine(tmp_path: Path) -> Engine:
    db_file = tmp_path / "models.db"
    engine = get_engine(db_file)
    run_migrations(engine)
    return engine


def test_load_active_model_a_missing_raises(migrated_engine: Engine) -> None:
    """When no active Model A is in the DB, load_active_model_a raises ModelNotAvailable."""
    with pytest.raises(ModelNotAvailable, match="No active Model A"):
        load_active_model_a(migrated_engine)


def test_load_active_model_b_missing_raises(migrated_engine: Engine) -> None:
    """When no active Model B is in the DB, load_active_model_b raises ModelNotAvailable."""
    with pytest.raises(ModelNotAvailable, match="No active Model B"):
        load_active_model_b(migrated_engine)


def test_load_active_model_a_active_stub_raises(migrated_engine: Engine) -> None:
    """When active Model A exists before P7, stub raises ModelNotAvailable with version info."""
    snap_repo = DatasetSnapshotsRepository(migrated_engine)
    snap = snap_repo.create(
        name="test_snap",
        row_count=10,
        sha256="a" * 64,
        split_seed=42,
        config_json='{"test": 1}',
    )
    mv_repo = ModelVersionsRepository(migrated_engine)
    mv_repo.create(
        model_type="A",
        version="v0.1.0",
        variant="A1",
        ecosystems_json='["pypi"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="models/a/v0.1.0",
        artifact_sha256="b" * 64,
        feature_spec_sha256="c" * 64,
        seed=42,
        metrics_json='{"seed": 42}',
        is_active=1,
        activated_at="2026-10-24T00:00:00Z",
    )
    with pytest.raises(ModelNotAvailable, match="Model A artifact loading not yet implemented"):
        load_active_model_a(migrated_engine)


def test_protocols_runtime_checkable() -> None:
    """Verify ModelAService and ModelBService protocol signatures."""
    assert hasattr(ModelAService, "score")
    assert hasattr(ModelBService, "score")
