"""Model service protocols and verified artifact loaders (TRD §5, §7.6, §8.4, AC-05.2)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Protocol

import joblib
import numpy as np
from sqlalchemy import Engine

from falcon.config import load_config
from falcon.domain.errors import ModelNotAvailable
from falcon.domain.types import Candidate, EvidenceItem, ModelOutput, PackageMetadata
from falcon.models.experiment_a import PackagedModelA
from falcon.models.features_a import (
    FeatureSpecA,
    compute_top_zscore_features,
    extract_name_features,
)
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


class LoadedModelA:
    """Verified, calibrated Model A loaded from disk artifacts (AC-05.1, AC-05.2)."""

    def __init__(
        self,
        *,
        version_id: int,
        ecosystems: set[str],
        bundle: PackagedModelA,
        spec: FeatureSpecA,
    ) -> None:
        self.version_id = version_id
        self.ecosystems = ecosystems
        self.bundle = bundle
        self.spec = spec

    def score(self, c: Candidate) -> ModelOutput:
        eco = c.ecosystem.value
        if eco not in self.ecosystems:
            raise ModelNotAvailable(
                f"Active Model A (version_id={self.version_id}) excludes ecosystem '{eco}'"
            )

        feats = extract_name_features(c.normalized, eco, self.spec)
        prob = float(
            np.clip(self.bundle.predict_proba([c.normalized], [eco], self.spec)[0], 0.0, 1.0)
        )
        evidence: list[EvidenceItem] = [
            EvidenceItem(
                code="A_SCORE",
                message=f"Hallucination-likelihood score {prob:.3f} (dataset-calibrated).",
                value=round(prob, 6),
            )
        ]
        for code, z_val, _fname, msg in compute_top_zscore_features(feats, self.spec, top_k=3):
            evidence.append(EvidenceItem(code=code, message=msg, value=round(z_val, 4)))

        return ModelOutput(
            model="A",
            score=prob,
            evidence=evidence,
            missing_fraction=0.0,
            model_version_id=self.version_id,
            features={k: float(v) for k, v in feats.items()},
        )


def load_active_model_a(
    engine: Engine,
    *,
    models_dir: Path | None = None,
) -> ModelAService:
    """Load and SHA-256 verify the active Model A artifact bundle (AC-05.2)."""
    repo = ModelVersionsRepository(engine)
    row = repo.get_active("A")
    if row is None:
        raise ModelNotAvailable("No active Model A registered in database")

    base_dir = models_dir if models_dir is not None else load_config().models.dir
    art_dir = base_dir / row.artifact_dir
    model_path = art_dir / "model.joblib"
    spec_path = art_dir / "feature_spec.json"

    if not model_path.is_file() or not spec_path.is_file():
        raise ModelNotAvailable(
            f"Model A artifacts missing for version {row.version} in {art_dir}"
        )

    art_sha = hashlib.sha256(model_path.read_bytes()).hexdigest()
    if art_sha != row.artifact_sha256:
        raise ModelNotAvailable(
            f"Model A artifact SHA-256 mismatch for version {row.version}"
        )
    spec_sha = hashlib.sha256(spec_path.read_bytes()).hexdigest()
    if spec_sha != row.feature_spec_sha256:
        raise ModelNotAvailable(
            f"Model A feature_spec SHA-256 mismatch for version {row.version}"
        )

    spec = FeatureSpecA.from_json(spec_path.read_text(encoding="utf-8"))
    bundle = joblib.load(model_path)
    ecosystems = {str(e).lower() for e in json.loads(row.ecosystems_json)}
    return LoadedModelA(
        version_id=row.id,
        ecosystems=ecosystems,
        bundle=bundle,
        spec=spec,
    )


def load_active_model_b(engine: Engine) -> ModelBService:
    """Load the active Model B service from the database (out of research-first scope).

    Raises ModelNotAvailable if no active Model B version exists.
    """
    repo = ModelVersionsRepository(engine)
    row = repo.get_active("B")
    if row is None:
        raise ModelNotAvailable("No active Model B registered in database")
    raise ModelNotAvailable(
        f"Model B artifact loading not yet implemented for version {row.version}"
    )
