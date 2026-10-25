"""Unit tests for watchlist promotion, dismissal, and status.

TRD §10, APP_FLOW F8.1, F8.3, P5-T5.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from falcon.api.app import create_app
from falcon.domain.types import Resolution
from falcon.monitor.watchlist import (
    dismiss_watchlist_item,
    get_watchlist_status,
    promote_to_watchlist,
)
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    LLMSourcesRepository,
    ProbeObservationsRepository,
    ProbeRunsRepository,
    WatchlistRepository,
)


@pytest.fixture
def test_engine(tmp_path: Path) -> Engine:
    """Create fresh SQLite database with all migrations applied."""
    db_file = tmp_path / "falcon_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)
    return engine


@pytest.fixture
def test_source_id(test_engine: Engine) -> int:
    """Seed test LLM source in llm_sources."""
    repo = LLMSourcesRepository(test_engine)
    row = repo.create(
        name="test-llm",
        kind="commercial",
        model_id="test-model",
    )
    return row.id


def test_watchlist_promotion_requires_k_runs(
    test_engine: Engine,
    test_source_id: int,
) -> None:
    """A name enters watchlist only when not_found in >= K distinct probe runs (A13)."""
    runs_repo = ProbeRunsRepository(test_engine)
    obs_repo = ProbeObservationsRepository(test_engine)
    w_repo = WatchlistRepository(test_engine)

    # Run 1: package 'hallucinated-lib' observed as not_found
    r1 = runs_repo.create(
        llm_source_id=test_source_id,
        ecosystem="pypi",
        prompts_file="prompts_pypi.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
        started_at="2026-10-25T10:00:00Z",
        finished_at="2026-10-25T10:01:00Z",
    )
    obs_repo.create(
        probe_run_id=r1.id,
        prompt_id="py-001",
        prompt_category="test",
        response_sha256="b" * 64,
        raw_identifier="hallucinated_lib",
        normalized_name="hallucinated-lib",
        ecosystem="pypi",
        resolution_at_probe=Resolution.NOT_FOUND.value,
        observed_at="2026-10-25T10:00:30Z",
    )

    # K=2: 1 run is not enough -> 0 promoted
    new_count = promote_to_watchlist(test_engine, k=2)
    assert new_count == 0
    assert w_repo.get_by_name("pypi", "hallucinated-lib") is None

    # Run 2: same name observed as not_found in a 2nd distinct run
    r2 = runs_repo.create(
        llm_source_id=test_source_id,
        ecosystem="pypi",
        prompts_file="prompts_pypi.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
        started_at="2026-10-25T11:00:00Z",
        finished_at="2026-10-25T11:01:00Z",
    )
    obs_repo.create(
        probe_run_id=r2.id,
        prompt_id="py-002",
        prompt_category="test",
        response_sha256="c" * 64,
        raw_identifier="hallucinated-lib",
        normalized_name="hallucinated-lib",
        ecosystem="pypi",
        resolution_at_probe=Resolution.NOT_FOUND.value,
        observed_at="2026-10-25T11:00:30Z",
    )

    # K=2 reached! Promoted to watchlist
    new_count = promote_to_watchlist(test_engine, k=2)
    assert new_count == 1

    entry = w_repo.get_by_name("pypi", "hallucinated-lib")
    assert entry is not None
    assert entry.status == "watching"
    assert entry.run_count == 2
    assert entry.source_llm_count == 1
    assert entry.first_seen_at == "2026-10-25T10:00:30Z"
    assert entry.last_seen_at == "2026-10-25T11:00:30Z"


def test_watchlist_promotion_skips_if_latest_observation_resolves(
    test_engine: Engine,
    test_source_id: int,
) -> None:
    """A name whose latest observation is resolves is NOT promoted (BACKEND_SCHEMA §9.1)."""
    runs_repo = ProbeRunsRepository(test_engine)
    obs_repo = ProbeObservationsRepository(test_engine)
    w_repo = WatchlistRepository(test_engine)

    # Run 1 & 2: not_found
    for i in range(1, 3):
        r = runs_repo.create(
            llm_source_id=test_source_id,
            ecosystem="pypi",
            prompts_file="prompts.jsonl",
            prompts_sha256="a" * 64,
            temperature=0.7,
            status="completed",
            started_at=f"2026-10-25T1{i}:00:00Z",
        )
        obs_repo.create(
            probe_run_id=r.id,
            prompt_id=f"p-{i}",
            prompt_category=None,
            response_sha256="b" * 64,
            raw_identifier="temporarily-missing",
            normalized_name="temporarily-missing",
            ecosystem="pypi",
            resolution_at_probe=Resolution.NOT_FOUND.value,
            observed_at=f"2026-10-25T1{i}:00:30Z",
        )

    # Run 3: now resolves
    r3 = runs_repo.create(
        llm_source_id=test_source_id,
        ecosystem="pypi",
        prompts_file="prompts.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
        started_at="2026-10-25T13:00:00Z",
    )
    obs_repo.create(
        probe_run_id=r3.id,
        prompt_id="p-3",
        prompt_category=None,
        response_sha256="c" * 64,
        raw_identifier="temporarily-missing",
        normalized_name="temporarily-missing",
        ecosystem="pypi",
        resolution_at_probe=Resolution.RESOLVES.value,
        observed_at="2026-10-25T13:00:30Z",
    )

    new_count = promote_to_watchlist(test_engine, k=2)
    assert new_count == 0
    assert w_repo.get_by_name("pypi", "temporarily-missing") is None


def test_watchlist_unavailable_does_not_count_toward_k(
    test_engine: Engine,
    test_source_id: int,
) -> None:
    """An unavailable observation does not count toward promotion threshold K (APP_FLOW F8.4)."""
    runs_repo = ProbeRunsRepository(test_engine)
    obs_repo = ProbeObservationsRepository(test_engine)

    # Run 1: not_found
    r1 = runs_repo.create(
        llm_source_id=test_source_id,
        ecosystem="pypi",
        prompts_file="prompts.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
    )
    obs_repo.create(
        probe_run_id=r1.id,
        prompt_id="p-1",
        prompt_category=None,
        response_sha256="b" * 64,
        raw_identifier="outage-pkg",
        normalized_name="outage-pkg",
        ecosystem="pypi",
        resolution_at_probe=Resolution.NOT_FOUND.value,
    )

    # Run 2: registry outage -> unavailable
    r2 = runs_repo.create(
        llm_source_id=test_source_id,
        ecosystem="pypi",
        prompts_file="prompts.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
    )
    obs_repo.create(
        probe_run_id=r2.id,
        prompt_id="p-2",
        prompt_category=None,
        response_sha256="c" * 64,
        raw_identifier="outage-pkg",
        normalized_name="outage-pkg",
        ecosystem="pypi",
        resolution_at_probe=Resolution.UNAVAILABLE.value,
    )

    new_count = promote_to_watchlist(test_engine, k=2)
    assert new_count == 0


def test_dismiss_only_from_watching(test_engine: Engine) -> None:
    """Watchlist dismissal via falcon monitor status --dismiss ID (only from watching; A39)."""
    repo = WatchlistRepository(test_engine)
    row = repo.upsert_watching(
        ecosystem="pypi",
        normalized_name="to-dismiss",
        observed_at="2026-10-25T12:00:00Z",
        run_count=2,
        source_llm_count=1,
    )

    # First dismissal: succeeds
    assert dismiss_watchlist_item(test_engine, row.id) is True
    updated = repo.get_by_id(row.id)
    assert updated is not None
    assert updated.status == "dismissed"
    assert updated.dismissed_at is not None

    # Second dismissal: fails because status is already 'dismissed' (A39)
    assert dismiss_watchlist_item(test_engine, row.id) is False

    # Dismiss non-existent ID
    assert dismiss_watchlist_item(test_engine, 99999) is False


def test_watchlist_status_and_api_endpoint(test_engine: Engine, test_source_id: int) -> None:
    """Verify get_watchlist_status reporting and GET /v1/watchlist endpoint."""
    repo = WatchlistRepository(test_engine)
    repo.upsert_watching("pypi", "pkg-one", "2026-10-25T10:00:00Z", 2, 1)
    w2 = repo.upsert_watching("npm", "pkg-two", "2026-10-25T11:00:00Z", 3, 2)
    dismiss_watchlist_item(test_engine, w2.id)

    report = get_watchlist_status(test_engine)
    assert report.counts.watching == 1
    assert report.counts.dismissed == 1
    assert report.counts.total == 2

    # Test API GET /v1/watchlist
    app = create_app(engine=test_engine)
    client = TestClient(app)

    resp = client.get("/v1/watchlist")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["items"]) == 2

    # Filter by status=watching
    resp_filtered = client.get("/v1/watchlist?status=watching")
    assert resp_filtered.status_code == 200
    data_filtered = resp_filtered.json()
    assert len(data_filtered["items"]) == 1
    assert data_filtered["items"][0]["normalized_name"] == "pkg-one"
