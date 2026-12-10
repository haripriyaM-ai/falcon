"""Storage row dataclasses representing database entities.

All repositories return these dataclasses, never raw ORM or database objects (TRD §6.6).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class LlmSourceRow:
    id: int
    name: str
    kind: str
    provider: str | None
    model_id: str
    base_url: str | None
    created_at: str


@dataclass(frozen=True)
class DatasetSnapshotRow:
    id: int
    name: str
    created_at: str
    row_count: int
    sha256: str
    split_seed: int
    config_json: str
    notes: str | None


@dataclass(frozen=True)
class DatasetSampleRow:
    id: int
    snapshot_id: int
    role: str
    ecosystem: str
    normalized_name: str
    group_key: str
    label: int
    source_kind: str
    source_llm_id: int | None
    split: str
    collected_at: str


@dataclass(frozen=True)
class ModelVersionRow:
    id: int
    model_type: str
    version: str
    variant: str
    ecosystems_json: str
    dataset_snapshot_id: int
    artifact_dir: str
    artifact_sha256: str
    feature_spec_sha256: str
    seed: int
    metrics_json: str
    is_active: int
    created_at: str
    activated_at: str | None


@dataclass(frozen=True)
class FusionConfigRow:
    id: int
    version: int
    a_review: float
    a_high: float
    b_review: float
    b_high: float
    max_missing_fraction: float
    origin: str
    derived_from_model_a_id: int | None
    derived_from_model_b_id: int | None
    notes: str | None
    is_active: int
    created_at: str


@dataclass(frozen=True)
class PackageRow:
    id: int
    ecosystem: str
    name: str
    first_release_at: str | None
    latest_release_at: str | None
    release_count: int | None
    downloads_last_month: int | None
    dependents_count: int | None
    summary: str | None
    has_repo_url: int | None
    payload_truncated: int
    fetched_at: str


@dataclass(frozen=True)
class MaintainerRow:
    id: int
    ecosystem: str
    handle: str


@dataclass(frozen=True)
class RegistryCacheRow:
    ecosystem: str
    normalized_name: str
    resolution: str
    package_id: int | None
    http_status: int
    fetched_at: str
    expires_at: str


@dataclass(frozen=True)
class CheckRequestRow:
    id: int
    created_at: str
    source: str
    batch_id: str | None
    raw_identifier: str
    ecosystem: str
    normalized_name: str | None
    version_spec: str | None
    status: str
    error_code: str | None
    error_message: str | None
    latency_ms: int | None
    from_cache: int | None


@dataclass(frozen=True)
class VerdictRow:
    id: int
    check_request_id: int
    ecosystem: str
    normalized_name: str
    resolution: str
    tier: str
    category: str
    score: float | None
    missing_fraction: float | None
    model_version_id: int | None
    fusion_config_id: int
    package_id: int | None
    watchlisted: int
    evidence_json: str
    features_json: str | None
    explanation: str
    created_at: str


@dataclass(frozen=True)
class FeedbackRow:
    id: int
    verdict_id: int
    action: str
    note: str | None
    source: str
    created_at: str


@dataclass(frozen=True)
class ProbeRunRow:
    id: int
    llm_source_id: int
    ecosystem: str
    prompts_file: str
    prompts_sha256: str
    temperature: float
    prompts_attempted: int
    prompts_succeeded: int
    status: str
    error_message: str | None
    started_at: str
    finished_at: str | None
    model_id_used: str | None = None
    max_tokens: int | None = None


@dataclass(frozen=True)
class ProbeObservationRow:
    id: int
    probe_run_id: int
    prompt_id: str
    prompt_category: str | None
    response_sha256: str
    raw_identifier: str
    normalized_name: str
    ecosystem: str
    resolution_at_probe: str
    observed_at: str


@dataclass(frozen=True)
class WatchlistRow:
    id: int
    ecosystem: str
    normalized_name: str
    status: str
    first_seen_at: str
    last_seen_at: str
    run_count: int
    source_llm_count: int
    last_checked_at: str | None
    registered_at: str | None
    dismissed_at: str | None


@dataclass(frozen=True)
class WatchlistAlertRow:
    id: int
    watchlist_id: int
    verdict_id: int
    created_at: str


@dataclass(frozen=True)
class WatchlistLookupRow:
    id: int
    status: str
    run_count: int
    source_llm_count: int
    registered_at: str | None
