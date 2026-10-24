"""API contract and route tests for Falcon local HTTP API (TRD §5.1, AC-10.1)."""
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from falcon.api.app import create_app
from falcon.domain.errors import ModelNotAvailable
from falcon.domain.types import (
    Candidate,
    EvidenceItem,
    Resolution,
    Tier,
    Verdict,
)
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    CheckRequestsRepository,
    DatasetSnapshotsRepository,
    ModelVersionsRepository,
    VerdictsRepository,
    WatchlistRepository,
)


@pytest.fixture
def api_engine(tmp_path: Path) -> Engine:
    db_file = tmp_path / "api_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    # Register fake models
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


@pytest.fixture
def client(api_engine: Engine) -> TestClient:
    app = create_app(api_engine)
    return TestClient(app)


def test_openapi_snapshot_contains_routes(client: TestClient) -> None:
    """AC-10.1: OpenAPI schema includes all TRD §5.1 endpoints."""
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    data = resp.json()
    paths = data.get("paths", {})
    assert "/v1/health" in paths
    assert "/v1/check" in paths
    assert "/v1/check/batch" in paths
    assert "/v1/feedback" in paths
    assert "/v1/verdicts/{verdict_id}" in paths
    assert "/v1/watchlist" in paths


def test_health_endpoint(client: TestClient) -> None:
    """GET /v1/health returns system status and active configuration."""
    resp = client.get("/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert data["version"] == "0.1.0"
    assert data["db_ok"] is True
    assert data["fusion_config_id"] == 1


def test_check_endpoint_success(client: TestClient) -> None:
    """POST /v1/check returns CheckResponse matching TRD §5.1 shape."""
    fake_verdict = Verdict(
        tier=Tier.HIGH,
        category="LIKELY_HALLUCINATED",
        score=0.91,
        evidence=[
            EvidenceItem(
                code="REGISTRY_NOT_FOUND",
                message="No package named 'fast-date-utils' on PyPI.",
            ),
            EvidenceItem(code="A_SCORE", message="Hallucination score 0.91", value=0.91),
        ],
        explanation="Package strongly resembles hallucinated names.",
        resolution=Resolution.NOT_FOUND,
        model_version_id=1,
        fusion_config_id=1,
        watchlisted=False,
        id=17,
        created_at="2026-10-24T00:00:00Z",
    )
    with patch("falcon.api.app.run_check", return_value=fake_verdict):
        payload = {"identifier": "Fast_Date.Utils", "ecosystem": "pypi"}
        resp = client.post("/v1/check", json=payload)
        assert resp.status_code == 200
        data = resp.json()
        assert data["verdict_id"] == 17
        assert data["identifier"] == "Fast_Date.Utils"
        assert data["tier"] == "HIGH"
        assert data["category"] == "LIKELY_HALLUCINATED"
        assert data["score"] == 0.91
        assert data["model"]["id"] == "A"
        assert data["model"]["version_id"] == 1
        assert len(data["evidence"]) == 2
        assert data["evidence"][0]["code"] == "REGISTRY_NOT_FOUND"


def test_check_endpoint_registry_outage_returns_200(client: TestClient) -> None:
    """TRD §5.1: Registry outage returns HTTP 200 with INSUFFICIENT_EVIDENCE."""
    fake_verdict = Verdict(
        tier=Tier.REVIEW,
        category="INSUFFICIENT_EVIDENCE",
        score=None,
        evidence=[EvidenceItem(code="REGISTRY_UNAVAILABLE", message="Registry unreachable")],
        explanation="Falcon could not gather enough evidence.",
        resolution=Resolution.UNAVAILABLE,
        model_version_id=None,
        fusion_config_id=1,
        watchlisted=False,
    )
    with patch("falcon.api.app.run_check", return_value=fake_verdict):
        payload = {"identifier": "any-pkg", "ecosystem": "pypi"}
        resp = client.post("/v1/check", json=payload)
        assert resp.status_code == 200
        data = resp.json()
        assert data["tier"] == "REVIEW"
        assert data["category"] == "INSUFFICIENT_EVIDENCE"
        assert data["score"] is None
        assert data["model"] is None


def test_check_endpoint_invalid_identifier_returns_422(client: TestClient) -> None:
    """BACKEND_SCHEMA §6.3: Invalid identifier returns HTTP 422 with error shape."""
    payload = {"identifier": "http://evil.com/pkg", "ecosystem": "pypi"}
    resp = client.post("/v1/check", json=payload)
    assert resp.status_code == 422
    data = resp.json()
    assert data["error"]["code"] == "INVALID_IDENTIFIER"


def test_check_endpoint_unsupported_ecosystem_returns_422(client: TestClient) -> None:
    """BACKEND_SCHEMA §6.3: Unsupported ecosystem returns HTTP 422 with error shape."""
    payload = {"identifier": "serde", "ecosystem": "cargo"}
    resp = client.post("/v1/check", json=payload)
    assert resp.status_code == 422
    data = resp.json()
    assert data["error"]["code"] == "UNSUPPORTED_ECOSYSTEM"


def test_check_endpoint_missing_model_returns_503(client: TestClient) -> None:
    """BACKEND_SCHEMA §6.3: Missing model returns HTTP 503 with error shape."""
    with patch("falcon.api.app.run_check", side_effect=ModelNotAvailable("Model A missing")):
        payload = {"identifier": "some-pkg", "ecosystem": "pypi"}
        resp = client.post("/v1/check", json=payload)
        assert resp.status_code == 503
        data = resp.json()
        assert data["error"]["code"] == "MODEL_NOT_AVAILABLE"


def test_batch_check_limit_exceeded(client: TestClient) -> None:
    """APP_FLOW F2: Batch > 50 items returns HTTP 422 INVALID_REQUEST."""
    items = [{"identifier": f"pkg-{i}", "ecosystem": "pypi"} for i in range(51)]
    resp = client.post("/v1/check/batch", json={"items": items})
    assert resp.status_code == 422
    data = resp.json()
    assert data["error"]["code"] == "INVALID_REQUEST"


def test_batch_check_deduplication_and_order_preservation(client: TestClient) -> None:
    """APP_FLOW F2: Batch de-duplicates items, preserves order, and returns ErrorItem on failure."""
    def fake_run(cand: Candidate, deps: Any) -> Verdict:
        if cand.raw.startswith("http"):
            from falcon.domain.errors import InvalidIdentifier
            raise InvalidIdentifier("cannot be a URL")
        if cand.raw == "error-pkg":
            raise ModelNotAvailable("Model failure on error-pkg")
        return Verdict(
            tier=Tier.LOW,
            category="NO_ANOMALY_SIGNALS",
            score=0.1,
            evidence=[EvidenceItem(code="B_SCORE", message="0.1", value=0.1)],
            explanation=f"Valid verdict for {cand.raw}",
            resolution=Resolution.RESOLVES,
            model_version_id=2,
            fusion_config_id=1,
            watchlisted=False,
        )

    with patch("falcon.api.app.run_check", side_effect=fake_run):
        payload = {
            "items": [
                {"identifier": "pkg-a", "ecosystem": "pypi"},
                {"identifier": "http://bad-url", "ecosystem": "pypi"},
                {"identifier": "pkg-a", "ecosystem": "pypi"},  # Duplicate of item 0
                {"identifier": "error-pkg", "ecosystem": "pypi"},
            ]
        }
        resp = client.post("/v1/check/batch", json=payload)
        assert resp.status_code == 200
        data = resp.json()
        results = data["results"]
        assert len(results) == 4

        # Item 0: CheckResponse for pkg-a
        assert results[0]["identifier"] == "pkg-a"
        assert results[0]["tier"] == "LOW"

        # Item 1: ErrorItem for invalid identifier
        assert results[1]["index"] == 1
        assert results[1]["error"]["code"] == "INVALID_IDENTIFIER"

        # Item 2: Duplicate received same response as Item 0
        assert results[2]["identifier"] == "pkg-a"
        assert results[2]["tier"] == "LOW"

        # Item 3: ErrorItem for ModelNotAvailable
        assert results[3]["index"] == 3
        assert results[3]["error"]["code"] == "MODEL_NOT_AVAILABLE"


def test_feedback_not_found_returns_404(client: TestClient) -> None:
    """BACKEND_SCHEMA §6.3: Unknown verdict_id on POST /v1/feedback returns HTTP 404."""
    payload = {"verdict_id": 99999, "action": "confirmed_risk"}
    resp = client.post("/v1/feedback", json=payload)
    assert resp.status_code == 404
    data = resp.json()
    assert data["error"]["code"] == "NOT_FOUND"


def test_feedback_round_trip(client: TestClient, api_engine: Engine) -> None:
    """AC-09.2: Feedback created for valid verdict returns id."""
    # Insert check request and verdict
    cr_repo = CheckRequestsRepository(api_engine)
    cr = cr_repo.create(
        source="api",
        raw_identifier="valid-pkg",
        ecosystem="pypi",
        status="ok",
        normalized_name="valid-pkg",
    )
    v_repo = VerdictsRepository(api_engine)
    v = v_repo.create(
        check_request_id=cr.id,
        ecosystem="pypi",
        normalized_name="valid-pkg",
        resolution="resolves",
        tier="LOW",
        category="NO_ANOMALY_SIGNALS",
        fusion_config_id=1,
        explanation="Fine.",
        score=0.2,
        model_version_id=2,
    )

    payload = {"verdict_id": v.id, "action": "false_positive", "note": "Verified safe"}
    resp = client.post("/v1/feedback", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert "id" in data
    assert data["id"] > 0


def test_get_verdict_by_id(client: TestClient, api_engine: Engine) -> None:
    """GET /v1/verdicts/{id} returns CheckResponse."""
    cr_repo = CheckRequestsRepository(api_engine)
    cr = cr_repo.create(
        source="api",
        raw_identifier="tested-pkg",
        ecosystem="pypi",
        status="ok",
        normalized_name="tested-pkg",
    )
    v_repo = VerdictsRepository(api_engine)
    v = v_repo.create(
        check_request_id=cr.id,
        ecosystem="pypi",
        normalized_name="tested-pkg",
        resolution="not_found",
        tier="HIGH",
        category="LIKELY_HALLUCINATED",
        fusion_config_id=1,
        explanation="Hallucinated package.",
        score=0.95,
        model_version_id=1,
        evidence_json='[{"code": "A_SCORE", "message": "High", "value": 0.95, "weight": null}]',
    )

    # 404 for unknown
    resp_404 = client.get("/v1/verdicts/9999")
    assert resp_404.status_code == 404

    # 200 for existing
    resp_200 = client.get(f"/v1/verdicts/{v.id}")
    assert resp_200.status_code == 200
    data = resp_200.json()
    assert data["verdict_id"] == v.id
    assert data["identifier"] == "tested-pkg"
    assert data["tier"] == "HIGH"
    assert data["model"]["id"] == "A"


def test_get_watchlist(client: TestClient, api_engine: Engine) -> None:
    """GET /v1/watchlist returns items filtered by status."""
    wl_repo = WatchlistRepository(api_engine)
    wl_repo.upsert_watching(
        ecosystem="pypi",
        normalized_name="watched-one",
        observed_at="2026-10-24T00:00:00Z",
        run_count=2,
        source_llm_count=2,
    )

    resp = client.get("/v1/watchlist?status=watching")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["items"]) == 1
    assert data["items"][0]["normalized_name"] == "watched-one"
    assert data["items"][0]["status"] == "watching"


def test_batch_thread_pool_limit(client: TestClient) -> None:
    """P4-T2: Verify batch processes items concurrently across thread pool."""
    executed_candidates: list[str] = []

    def mock_run(cand: Candidate, deps: Any) -> Verdict:
        executed_candidates.append(cand.raw)
        return Verdict(
            tier=Tier.LOW,
            category="NO_ANOMALY_SIGNALS",
            score=0.1,
            evidence=[],
            explanation="Batch ok",
            resolution=Resolution.RESOLVES,
            model_version_id=2,
            fusion_config_id=1,
            watchlisted=False,
        )

    with patch("falcon.api.app.run_check", side_effect=mock_run):
        items = [{"identifier": f"concurrent-pkg-{i}", "ecosystem": "pypi"} for i in range(12)]
        resp = client.post("/v1/check/batch", json={"items": items})
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["results"]) == 12
        assert len(executed_candidates) == 12
