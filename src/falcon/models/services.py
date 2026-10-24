"""Model service protocols and loader stubs (TRD §5, §7.6, §8.4)."""
from __future__ import annotations

from typing import Protocol

from sqlalchemy import Engine

from falcon.domain.errors import ModelNotAvailable
from falcon.domain.types import Candidate, ModelOutput, PackageMetadata
from falcon.storage.repositories import ModelVersionsRepository


class ModelAService(Protocol):
    """Protocol for Model A hallucination-likelihood scorer (TRD §5, §7)."""

    def score(self, c: Candidate) -> ModelOutput:
        """Score candidate name for hallucination likelihood.

        Raises:
            ModelNotAvailable: If model is not available or scoring fails.
        """
        ...


class ModelBService(Protocol):
    """Protocol for Model B ecosystem anomaly detector (TRD §5, §8)."""

    def score(self, c: Candidate, m: PackageMetadata) -> ModelOutput:
        """Score resolving package metadata for ecosystem anomaly.

        Raises:
            ModelNotAvailable: If model is not available or scoring fails.
        """
        ...


def load_active_model_a(engine: Engine) -> ModelAService:
    """Load the active Model A service from the database (P3-T3 stub).

    Raises ModelNotAvailable if no active Model A version exists or artifacts are missing.
    Full artifact loader arrives in P7.
    """
    repo = ModelVersionsRepository(engine)
    row = repo.get_active("A")
    if row is None:
        raise ModelNotAvailable("No active Model A registered in database")
    raise ModelNotAvailable(
        f"Model A artifact loading not yet implemented for version {row.version}"
    )


def load_active_model_b(engine: Engine) -> ModelBService:
    """Load the active Model B service from the database (P3-T3 stub).

    Raises ModelNotAvailable if no active Model B version exists or artifacts are missing.
    Full artifact loader arrives in P8.
    """
    repo = ModelVersionsRepository(engine)
    row = repo.get_active("B")
    if row is None:
        raise ModelNotAvailable("No active Model B registered in database")
    raise ModelNotAvailable(
        f"Model B artifact loading not yet implemented for version {row.version}"
    )
