"""Pydantic v2 schemas for Falcon local HTTP API per TRD §5.1, §5.2."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class HealthResponse(BaseModel):
    """Response for GET /v1/health."""

    status: str
    version: str
    db_ok: bool
    active_model_a_id: int | None = None
    active_model_b_id: int | None = None
    fusion_config_id: int | None = None


class CheckRequest(BaseModel):
    """Request schema for POST /v1/check."""

    identifier: str = Field(..., description="Package identifier to check")
    ecosystem: str = Field(..., description="Ecosystem: pypi or npm")
    source: str = Field(default="api", description="Source client: api, cli, ide, monitor")
    version_spec: str | None = Field(default=None, description="Optional version constraint")


class ModelInfo(BaseModel):
    """Identifies the model variant and version used in scoring."""

    id: Literal["A", "B"]
    version_id: int


class EvidenceItemSchema(BaseModel):
    """Individual item of evidence emitted by registry or model."""

    code: str
    message: str
    value: Any = None
    weight: float | None = None


class CheckResponse(BaseModel):
    """Response schema for POST /v1/check and GET /v1/verdicts/{id} (TRD §5.1)."""

    verdict_id: int | None = None
    identifier: str
    normalized: str
    ecosystem: str
    resolution: str
    tier: str
    category: str
    score: float | None = None
    model: ModelInfo | None = None
    fusion_config_id: int
    evidence: list[EvidenceItemSchema]
    explanation: str
    registry_metadata: dict[str, Any] | None = None
    from_cache: bool = False
    watchlisted: bool = False
    latency_ms: int = 0
    persisted: bool = True
    created_at: str | None = None


class ErrorDetail(BaseModel):
    """Structured error detail conforming to TRD §5.1 / BACKEND_SCHEMA §6.3."""

    code: str
    message: str
    details: Any = None


class ErrorResponse(BaseModel):
    """Standard error body returned by all API error status codes."""

    error: ErrorDetail


class ErrorItem(BaseModel):
    """Item-level failure inside POST /v1/check/batch results."""

    index: int
    error: ErrorDetail


class BatchCheckRequest(BaseModel):
    """Request schema for POST /v1/check/batch (max 50 items)."""

    items: list[CheckRequest] = Field(..., max_length=50)
    source: str = Field(default="api")


class BatchCheckResponse(BaseModel):
    """Response schema for POST /v1/check/batch."""

    results: list[CheckResponse | ErrorItem]


class FeedbackRequest(BaseModel):
    """Request schema for POST /v1/feedback."""

    verdict_id: int
    action: Literal[
        "installed",
        "cancelled",
        "overridden",
        "false_positive",
        "confirmed_risk",
    ]
    note: str | None = Field(default=None, max_length=1000)


class FeedbackResponse(BaseModel):
    """Response schema for POST /v1/feedback."""

    id: int


class WatchlistItem(BaseModel):
    """Individual watchlist item returned by GET /v1/watchlist."""

    id: int
    ecosystem: str
    normalized_name: str
    status: str
    first_seen_at: str
    last_seen_at: str
    run_count: int
    source_llm_count: int
    last_checked_at: str | None = None
    registered_at: str | None = None
    dismissed_at: str | None = None


class WatchlistResponse(BaseModel):
    """Response schema for GET /v1/watchlist."""

    items: list[WatchlistItem]
