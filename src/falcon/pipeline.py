"""Pipeline orchestrator for dependency verification.

Implements TRD §6.5 (run_check), FR-02, FR-07, FR-09, AC-05.1, AC-06.1, AC-07.3, AC-09.1.
Enforces invariant: Model A runs only for not_found; Model B runs only for resolves.
Neither runs for unavailable.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import Engine

from falcon.domain.errors import (
    InvalidIdentifier,
    ModelNotAvailable,
    UnsupportedEcosystem,
)
from falcon.domain.types import (
    Candidate,
    Ecosystem,
    EvidenceItem,
    ModelOutput,
    PackageMetadata,
    RegistryResult,
    Resolution,
    Source,
    Verdict,
)
from falcon.fusion import FusionConfig, WatchInfo, fuse, load_active_fusion_config
from falcon.models.services import (
    ModelAService,
    ModelBService,
    load_active_model_a,
    load_active_model_b,
)
from falcon.normalize import normalize_and_validate
from falcon.registry.base import RegistryAdapter
from falcon.registry.cache import CachedRegistryAdapter
from falcon.registry.npm import NpmRegistryAdapter
from falcon.registry.pypi import PyPIRegistryAdapter
from falcon.storage.repositories import (
    CheckRequestsRepository,
    PackagesRepository,
    VerdictsRepository,
    WatchlistRepository,
)

logger = logging.getLogger(__name__)

_MAX_PIPELINE_TIMEOUT_SECONDS = 8.0


@dataclass
class Deps:
    """Runtime dependencies for run_check orchestrator."""

    engine: Engine
    registry_adapters: dict[Ecosystem, RegistryAdapter] | None = None
    model_a: ModelAService | None = None
    model_b: ModelBService | None = None
    fusion_config: FusionConfig | None = None
    bypass_cache: bool = False
    batch_id: str | None = None


def _get_adapter(
    ecosystem: Ecosystem,
    deps: Deps,
) -> RegistryAdapter:
    """Obtain or instantiate the appropriate registry adapter for the ecosystem."""
    if deps.registry_adapters and ecosystem in deps.registry_adapters:
        return deps.registry_adapters[ecosystem]

    if ecosystem == Ecosystem.PYPI:
        return CachedRegistryAdapter(PyPIRegistryAdapter(), deps.engine)
    elif ecosystem == Ecosystem.NPM:
        return CachedRegistryAdapter(NpmRegistryAdapter(), deps.engine)
    else:
        raise UnsupportedEcosystem(f"Unsupported ecosystem: {ecosystem}")


def run_check(c: Candidate, deps: Deps) -> Verdict:
    """Execute the 7-step dependency verification pipeline (TRD §6.5).

    Fixed step order:
    1. Validate + normalise (InvalidIdentifier -> writes check_requests, raises; no verdict)
    2. Registry lookup (cache -> live; failure becomes UNAVAILABLE)
    3. Watchlist lookup (read-only; ignored on error)
    4. Branch: not_found -> Model A; resolves -> Model B; unavailable -> skip
    5. fuse(...) -> Verdict
    6. Persist check_requests + verdicts (persisted=False on DB failure)
    7. Return Verdict
    """
    start_time = time.perf_counter()
    source_str = c.source.value if isinstance(c.source, Source) else str(c.source)
    eco_str = c.ecosystem.value if isinstance(c.ecosystem, Ecosystem) else str(c.ecosystem)

    # -------------------------------------------------------------------------
    # Step 1: Validate + normalise
    # -------------------------------------------------------------------------
    norm_name: str
    norm_ev: EvidenceItem | None = None
    try:
        norm_name, norm_evidence = normalize_and_validate(c.raw, c.ecosystem)
        if norm_evidence:
            norm_ev = norm_evidence[0]
    except InvalidIdentifier as exc:
        latency_ms = int((time.perf_counter() - start_time) * 1000)
        try:
            CheckRequestsRepository(deps.engine).create(
                source=source_str,
                raw_identifier=c.raw,
                ecosystem=eco_str,
                status="invalid",
                batch_id=deps.batch_id,
                normalized_name=None,
                version_spec=c.version_spec,
                error_code="INVALID_IDENTIFIER",
                error_message=str(exc),
                latency_ms=latency_ms,
                from_cache=None,
            )
        except Exception as db_err:
            logger.error("Failed to record invalid check request: %s", db_err)
        raise
    except UnsupportedEcosystem as exc:
        latency_ms = int((time.perf_counter() - start_time) * 1000)
        try:
            CheckRequestsRepository(deps.engine).create(
                source=source_str,
                raw_identifier=c.raw,
                ecosystem=eco_str,
                status="error",
                batch_id=deps.batch_id,
                normalized_name=None,
                version_spec=c.version_spec,
                error_code="UNSUPPORTED_ECOSYSTEM",
                error_message=str(exc),
                latency_ms=latency_ms,
                from_cache=None,
            )
        except Exception as db_err:
            logger.error("Failed to record unsupported ecosystem check request: %s", db_err)
        raise

    # -------------------------------------------------------------------------
    # Step 2: Registry lookup (cache -> live)
    # -------------------------------------------------------------------------
    adapter = _get_adapter(c.ecosystem, deps)
    reg_result: RegistryResult
    try:
        reg_result = adapter.lookup(norm_name, bypass_cache=deps.bypass_cache)
    except Exception as exc:
        logger.warning("Registry lookup failed for %s (%s): %s", norm_name, eco_str, exc)
        reg_result = RegistryResult(
            resolution=Resolution.UNAVAILABLE,
            metadata=None,
            fetched_at=time.time(),  # type: ignore[arg-type]
            from_cache=False,
            error=str(exc),
        )

    # -------------------------------------------------------------------------
    # Step 3: Watchlist lookup (read-only, ignore on error)
    # -------------------------------------------------------------------------
    watch: WatchInfo | None = None
    try:
        watch_row = WatchlistRepository(deps.engine).get_by_name(eco_str, norm_name)
        if watch_row is not None:
            watch = WatchInfo(
                id=watch_row.id,
                status=watch_row.status,
                run_count=watch_row.run_count,
                source_llm_count=watch_row.source_llm_count,
                registered_at=watch_row.registered_at,
            )
    except Exception as exc:
        logger.warning("Watchlist lookup ignored on error: %s", exc)
        watch = None

    # -------------------------------------------------------------------------
    # Step 4: Branch (Model A / Model B / neither)
    # -------------------------------------------------------------------------
    a_out: ModelOutput | None = None
    b_out: ModelOutput | None = None

    try:
        if reg_result.resolution == Resolution.NOT_FOUND:
            model_a = deps.model_a or load_active_model_a(deps.engine)
            # Update candidate with validated normalized name
            checked_candidate = Candidate(
                raw=c.raw,
                ecosystem=c.ecosystem,
                normalized=norm_name,
                source=c.source,
                version_spec=c.version_spec,
            )
            a_out = model_a.score(checked_candidate)
        elif reg_result.resolution == Resolution.RESOLVES:
            model_b = deps.model_b or load_active_model_b(deps.engine)
            checked_candidate = Candidate(
                raw=c.raw,
                ecosystem=c.ecosystem,
                normalized=norm_name,
                source=c.source,
                version_spec=c.version_spec,
            )
            metadata = reg_result.metadata or PackageMetadata(name=norm_name)
            b_out = model_b.score(checked_candidate, metadata)
        elif reg_result.resolution == Resolution.UNAVAILABLE:
            a_out = None
            b_out = None
    except ModelNotAvailable as exc:
        latency_ms = int((time.perf_counter() - start_time) * 1000)
        try:
            CheckRequestsRepository(deps.engine).create(
                source=source_str,
                raw_identifier=c.raw,
                ecosystem=eco_str,
                status="error",
                batch_id=deps.batch_id,
                normalized_name=norm_name,
                version_spec=c.version_spec,
                error_code="MODEL_NOT_AVAILABLE",
                error_message=str(exc),
                latency_ms=latency_ms,
                from_cache=1 if reg_result.from_cache else 0,
            )
        except Exception as db_err:
            logger.error("Failed to record model error check request: %s", db_err)
        raise

    # -------------------------------------------------------------------------
    # Step 5: Risk fusion
    # -------------------------------------------------------------------------
    cfg = deps.fusion_config or load_active_fusion_config(deps.engine)
    verdict = fuse(
        resolution=reg_result.resolution,
        a=a_out,
        b=b_out,
        cfg=cfg,
        watch=watch,
        name=norm_name,
        ecosystem=c.ecosystem,
        normalized_changed_evidence=norm_ev,
    )

    # -------------------------------------------------------------------------
    # Step 6: Persist check_requests + verdicts (persisted=False on DB failure)
    # -------------------------------------------------------------------------
    latency_ms = int((time.perf_counter() - start_time) * 1000)
    if (time.perf_counter() - start_time) > _MAX_PIPELINE_TIMEOUT_SECONDS:
        logger.warning(
            "Check pipeline exceeded timeout: %d ms for %s", latency_ms, norm_name
        )

    evidence_json = json.dumps([asdict(e) for e in verdict.evidence])
    features_dict: dict[str, Any] | None = None
    if a_out is not None and a_out.features:
        features_dict = a_out.features
    elif b_out is not None and b_out.features:
        features_dict = b_out.features
    features_json = json.dumps(features_dict) if features_dict is not None else None

    # Retrieve package_id if resolves
    pkg_id: int | None = None
    if reg_result.resolution == Resolution.RESOLVES:
        try:
            pkg_row = PackagesRepository(deps.engine).get_by_name(eco_str, norm_name)
            if pkg_row is not None:
                pkg_id = pkg_row.id
        except Exception as exc:
            logger.warning("Could not retrieve package_id for %s: %s", norm_name, exc)

    try:
        check_row = CheckRequestsRepository(deps.engine).create(
            source=source_str,
            raw_identifier=c.raw,
            ecosystem=eco_str,
            status="ok",
            batch_id=deps.batch_id,
            normalized_name=norm_name,
            version_spec=c.version_spec,
            error_code=None,
            error_message=None,
            latency_ms=latency_ms,
            from_cache=1 if reg_result.from_cache else 0,
        )

        missing_frac = b_out.missing_fraction if b_out is not None else None
        v_row = VerdictsRepository(deps.engine).create(
            check_request_id=check_row.id,
            ecosystem=eco_str,
            normalized_name=norm_name,
            resolution=verdict.resolution.value,
            tier=verdict.tier.value,
            category=verdict.category,
            fusion_config_id=verdict.fusion_config_id,
            explanation=verdict.explanation,
            score=verdict.score,
            missing_fraction=missing_frac,
            model_version_id=verdict.model_version_id,
            package_id=pkg_id,
            watchlisted=1 if verdict.watchlisted else 0,
            evidence_json=evidence_json,
            features_json=features_json,
        )
        verdict.id = v_row.id
        verdict.created_at = v_row.created_at
        verdict.persisted = True
    except Exception as db_err:
        logger.error("Failed to persist check request and verdict to database: %s", db_err)
        verdict.persisted = False

    # -------------------------------------------------------------------------
    # Step 7: Return verdict
    # -------------------------------------------------------------------------
    return verdict
