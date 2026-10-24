"""Domain types for Falcon per TRD §4."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Literal


class Ecosystem(str, Enum):
    PYPI = "pypi"
    NPM = "npm"


class Resolution(str, Enum):
    RESOLVES = "resolves"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


class Tier(str, Enum):
    LOW = "LOW"
    REVIEW = "REVIEW"
    HIGH = "HIGH"


class Source(str, Enum):
    CLI = "cli"
    API = "api"
    IDE = "ide"
    MONITOR = "monitor"


@dataclass(frozen=True)
class Candidate:
    raw: str
    ecosystem: Ecosystem
    normalized: str
    source: Source
    version_spec: str | None = None


@dataclass
class PackageMetadata:
    name: str
    first_release_at: datetime | None = None
    latest_release_at: datetime | None = None
    release_count: int | None = None
    maintainers: list[str] | None = None
    downloads_last_month: int | None = None
    dependents_count: int | None = None
    dependency_names: list[str] | None = None
    summary: str | None = None
    has_repo_url: bool | None = None
    payload_truncated: bool = False


@dataclass
class RegistryResult:
    resolution: Resolution
    metadata: PackageMetadata | None
    fetched_at: datetime
    from_cache: bool
    error: str | None = None


@dataclass
class EvidenceItem:
    code: str
    message: str
    value: float | str | dict[str, Any] | None = None
    weight: float | None = None


@dataclass
class ModelOutput:
    model: Literal["A", "B"]
    score: float
    evidence: list[EvidenceItem]
    missing_fraction: float
    model_version_id: int
    features: dict[str, float | None]


@dataclass
class Verdict:
    tier: Tier
    category: str
    score: float | None
    evidence: list[EvidenceItem]
    explanation: str
    resolution: Resolution
    model_version_id: int | None
    fusion_config_id: int
    watchlisted: bool
    persisted: bool = True
    id: int | None = None
    created_at: str | None = None
