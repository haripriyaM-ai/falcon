"""Test fakes for offline pipeline and CLI integration tests.

Implements P3-T6: FakeModelA and FakeModelB returning scripted outputs.
Rule 3 of §1: Test-only, never used in production.
"""
from __future__ import annotations

from falcon.domain.types import (
    Candidate,
    EvidenceItem,
    ModelOutput,
    PackageMetadata,
)


class FakeModelA:
    """Scripted fake implementing ModelAService protocol for testing."""

    def __init__(
        self,
        score: float = 0.85,
        model_version_id: int = 1,
        evidence: list[EvidenceItem] | None = None,
        missing_fraction: float = 0.0,
        features: dict[str, float | None] | None = None,
        raise_error: Exception | None = None,
    ) -> None:
        self.score_val = score
        self.model_version_id = model_version_id
        self.evidence = evidence if evidence is not None else [
            EvidenceItem(code="A_SCORE", message=f"{score:.2f}", value=score)
        ]
        self.missing_fraction = missing_fraction
        self.features = features if features is not None else {}
        self.raise_error = raise_error
        self.calls: list[Candidate] = []

    def score(self, c: Candidate) -> ModelOutput:
        """Record the call and return scripted output or raise scripted error."""
        self.calls.append(c)
        if self.raise_error is not None:
            raise self.raise_error
        return ModelOutput(
            model="A",
            score=self.score_val,
            evidence=list(self.evidence),
            missing_fraction=self.missing_fraction,
            model_version_id=self.model_version_id,
            features=dict(self.features),
        )


class FakeModelB:
    """Scripted fake implementing ModelBService protocol for testing."""

    def __init__(
        self,
        score: float = 0.95,
        model_version_id: int = 2,
        evidence: list[EvidenceItem] | None = None,
        missing_fraction: float = 0.0,
        features: dict[str, float | None] | None = None,
        raise_error: Exception | None = None,
    ) -> None:
        self.score_val = score
        self.model_version_id = model_version_id
        self.evidence = evidence if evidence is not None else [
            EvidenceItem(code="B_SCORE", message=f"{score:.2f}", value=score)
        ]
        self.missing_fraction = missing_fraction
        self.features = features if features is not None else {}
        self.raise_error = raise_error
        self.calls: list[tuple[Candidate, PackageMetadata]] = []

    def score(self, c: Candidate, m: PackageMetadata) -> ModelOutput:
        """Record the call and return scripted output or raise scripted error."""
        self.calls.append((c, m))
        if self.raise_error is not None:
            raise self.raise_error
        return ModelOutput(
            model="B",
            score=self.score_val,
            evidence=list(self.evidence),
            missing_fraction=self.missing_fraction,
            model_version_id=self.model_version_id,
            features=dict(self.features),
        )
