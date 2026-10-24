"""FastAPI application factory and routes for Falcon HTTP API (TRD §5.1, §14)."""
from __future__ import annotations

import json
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from falcon.api.schemas import (
    BatchCheckRequest,
    BatchCheckResponse,
    CheckRequest,
    CheckResponse,
    ErrorDetail,
    ErrorItem,
    EvidenceItemSchema,
    FeedbackRequest,
    FeedbackResponse,
    HealthResponse,
    ModelInfo,
    WatchlistItem,
    WatchlistResponse,
)
from falcon.config import load_config
from falcon.domain.errors import (
    InternalError,
    InvalidIdentifier,
    ModelNotAvailable,
    UnsupportedEcosystem,
)
from falcon.domain.types import Candidate, Ecosystem, Resolution, Source, Verdict
from falcon.pipeline import Deps, run_check
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.models import WatchlistRow
from falcon.storage.repositories import (
    CheckRequestsRepository,
    FeedbackRepository,
    FusionConfigsRepository,
    ModelVersionsRepository,
    PackagesRepository,
    VerdictsRepository,
    WatchlistRepository,
)

logger = logging.getLogger(__name__)


def _verdict_to_response(
    verdict: Verdict,
    candidate: Candidate,
    engine: Engine,
    latency_ms: int = 0,
    from_cache: bool = False,
) -> CheckResponse:
    model_info: ModelInfo | None = None
    if verdict.model_version_id is not None:
        model_type: Any = "A" if verdict.resolution == Resolution.NOT_FOUND else "B"
        model_info = ModelInfo(id=model_type, version_id=verdict.model_version_id)

    pkg_metadata: dict[str, Any] | None = None
    if verdict.resolution == Resolution.RESOLVES:
        eco_str = candidate.ecosystem.value
        norm_name = candidate.normalized
        pkg = PackagesRepository(engine).get_by_name(eco_str, norm_name)
        if pkg is not None:
            pkg_metadata = {
                "name": pkg.name,
                "first_release_at": pkg.first_release_at,
                "latest_release_at": pkg.latest_release_at,
                "release_count": pkg.release_count,
                "downloads_last_month": pkg.downloads_last_month,
                "dependents_count": pkg.dependents_count,
                "summary": pkg.summary,
                "has_repo_url": bool(pkg.has_repo_url) if pkg.has_repo_url is not None else None,
                "payload_truncated": bool(pkg.payload_truncated),
            }

    evidence_schemas = [
        EvidenceItemSchema(code=e.code, message=e.message, value=e.value, weight=e.weight)
        for e in verdict.evidence
    ]

    return CheckResponse(
        verdict_id=verdict.id,
        identifier=candidate.raw,
        normalized=candidate.normalized,
        ecosystem=candidate.ecosystem.value,
        resolution=verdict.resolution.value,
        tier=verdict.tier.value,
        category=verdict.category,
        score=verdict.score,
        model=model_info,
        fusion_config_id=verdict.fusion_config_id,
        evidence=evidence_schemas,
        explanation=verdict.explanation,
        registry_metadata=pkg_metadata,
        from_cache=from_cache,
        watchlisted=verdict.watchlisted,
        latency_ms=latency_ms,
        persisted=verdict.persisted,
        created_at=verdict.created_at,
    )


def create_app(engine: Engine | None = None) -> FastAPI:
    """Create and configure the Falcon FastAPI application."""
    if engine is None:
        cfg = load_config()
        db_engine = get_engine(Path(cfg.db_path))
    else:
        db_engine = engine

    run_migrations(db_engine)

    # CORS is disabled (local tool only, TRD §14)
    app = FastAPI(
        title="Falcon API",
        version="0.1.0",
        description="Falcon HTTP API for dependency verification and risk assessment",
    )

    # Custom exception handlers mapping to BACKEND_SCHEMA §6.3 shapes
    @app.exception_handler(InvalidIdentifier)
    async def invalid_identifier_handler(
        request: Request, exc: InvalidIdentifier
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "code": "INVALID_IDENTIFIER",
                    "message": str(exc),
                    "details": None,
                }
            },
        )

    @app.exception_handler(UnsupportedEcosystem)
    async def unsupported_ecosystem_handler(
        request: Request, exc: UnsupportedEcosystem
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "code": "UNSUPPORTED_ECOSYSTEM",
                    "message": str(exc),
                    "details": None,
                }
            },
        )

    @app.exception_handler(ModelNotAvailable)
    async def model_not_available_handler(
        request: Request, exc: ModelNotAvailable
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "error": {
                    "code": "MODEL_NOT_AVAILABLE",
                    "message": str(exc),
                    "details": None,
                }
            },
        )

    @app.exception_handler(InternalError)
    async def internal_error_handler(request: Request, exc: InternalError) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": str(exc),
                    "details": None,
                }
            },
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        code_str = "NOT_FOUND" if exc.status_code == 404 else "INVALID_REQUEST"
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": code_str,
                    "message": str(exc.detail),
                    "details": None,
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "code": "INVALID_REQUEST",
                    "message": "Invalid request schema",
                    "details": exc.errors(),
                }
            },
        )

    @app.get("/v1/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        db_ok = True
        try:
            with db_engine.connect() as conn:
                conn.connection.cursor().execute("SELECT 1")
        except Exception:
            db_ok = False

        mv_repo = ModelVersionsRepository(db_engine)
        mod_a = mv_repo.get_active("A")
        mod_b = mv_repo.get_active("B")
        fc_repo = FusionConfigsRepository(db_engine)
        fc = fc_repo.get_active()

        return HealthResponse(
            status="ok",
            version="0.1.0",
            db_ok=db_ok,
            active_model_a_id=mod_a.id if mod_a else None,
            active_model_b_id=mod_b.id if mod_b else None,
            fusion_config_id=fc.id if fc else None,
        )

    @app.post("/v1/check", response_model=CheckResponse)
    def check_package(req: CheckRequest) -> CheckResponse:
        eco_clean = req.ecosystem.strip().lower()
        if eco_clean not in ("pypi", "npm"):
            raise UnsupportedEcosystem(f"Unsupported ecosystem: '{req.ecosystem}'")

        eco = Ecosystem(eco_clean)
        source = Source(req.source) if req.source in [s.value for s in Source] else Source.API
        cand = Candidate(
            raw=req.identifier,
            ecosystem=eco,
            normalized=req.identifier,
            source=source,
            version_spec=req.version_spec,
        )
        deps = Deps(engine=db_engine)
        verdict = run_check(cand, deps)
        return _verdict_to_response(verdict, cand, db_engine)

    @app.post("/v1/check/batch", response_model=BatchCheckResponse)
    def check_batch(req: BatchCheckRequest) -> Any:
        if len(req.items) > 50:
            return JSONResponse(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                content={
                    "error": {
                        "code": "INVALID_REQUEST",
                        "message": "Batch size cannot exceed 50 items",
                        "details": None,
                    }
                },
            )

        batch_id = str(uuid.uuid4())
        results: list[CheckResponse | ErrorItem | None] = [None] * len(req.items)
        groups: dict[tuple[str, str], list[int]] = {}

        for i, item in enumerate(req.items):
            eco_clean = item.ecosystem.strip().lower()
            if eco_clean not in ("pypi", "npm"):
                results[i] = ErrorItem(
                    index=i,
                    error=ErrorDetail(
                        code="UNSUPPORTED_ECOSYSTEM",
                        message=f"Unsupported ecosystem: '{item.ecosystem}'",
                    ),
                )
                continue
            key = (eco_clean, item.identifier)
            groups.setdefault(key, []).append(i)

        source = (
            Source(req.source) if req.source in [s.value for s in Source] else Source.API
        )

        def process_candidate(
            eco_str: str, ident: str, version_spec: str | None
        ) -> tuple[CheckResponse | None, ErrorDetail | None]:
            eco = Ecosystem(eco_str)
            cand = Candidate(
                raw=ident,
                ecosystem=eco,
                normalized=ident,
                source=source,
                version_spec=version_spec,
            )
            deps = Deps(engine=db_engine, batch_id=batch_id)
            try:
                verdict = run_check(cand, deps)
                resp = _verdict_to_response(verdict, cand, db_engine)
                return resp, None
            except InvalidIdentifier as exc:
                return None, ErrorDetail(code="INVALID_IDENTIFIER", message=str(exc))
            except UnsupportedEcosystem as exc:
                return None, ErrorDetail(code="UNSUPPORTED_ECOSYSTEM", message=str(exc))
            except ModelNotAvailable as exc:
                return None, ErrorDetail(code="MODEL_NOT_AVAILABLE", message=str(exc))
            except Exception as exc:
                return None, ErrorDetail(code="INTERNAL_ERROR", message=str(exc))

        keys = list(groups.keys())
        if keys:
            max_workers = min(8, len(keys))
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {
                    pool.submit(
                        process_candidate,
                        k[0],
                        k[1],
                        req.items[groups[k][0]].version_spec,
                    ): k
                    for k in keys
                }
                for fut in futures:
                    key = futures[fut]
                    indices = groups[key]
                    resp, err = fut.result()
                    for idx in indices:
                        if err is not None:
                            results[idx] = ErrorItem(index=idx, error=err)
                        else:
                            results[idx] = resp

        final_results = [cast(CheckResponse | ErrorItem, r) for r in results]
        return BatchCheckResponse(results=final_results)

    @app.post("/v1/feedback", response_model=FeedbackResponse)
    def submit_feedback(req: FeedbackRequest) -> FeedbackResponse:
        v_repo = VerdictsRepository(db_engine)
        verdict = v_repo.get_by_id(req.verdict_id)
        if verdict is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Verdict {req.verdict_id} not found",
            )

        fb_repo = FeedbackRepository(db_engine)
        fb_row = fb_repo.create(
            verdict_id=req.verdict_id,
            action=req.action,
            source="api",
            note=req.note,
        )
        return FeedbackResponse(id=fb_row.id)

    @app.get("/v1/verdicts/{verdict_id}", response_model=CheckResponse)
    def get_verdict(verdict_id: int) -> CheckResponse:
        v_repo = VerdictsRepository(db_engine)
        v_row = v_repo.get_by_id(verdict_id)
        if v_row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Verdict {verdict_id} not found",
            )

        check_repo = CheckRequestsRepository(db_engine)
        check_row = check_repo.get_by_id(v_row.check_request_id)
        raw_ident = check_row.raw_identifier if check_row else v_row.normalized_name
        latency = check_row.latency_ms if check_row and check_row.latency_ms else 0
        from_cache = bool(check_row.from_cache) if check_row and check_row.from_cache else False

        evidence_schemas = [
            EvidenceItemSchema(**item) for item in json.loads(v_row.evidence_json)
        ]

        model_info: ModelInfo | None = None
        if v_row.model_version_id is not None:
            model_type: Any = "A" if v_row.resolution == "not_found" else "B"
            model_info = ModelInfo(id=model_type, version_id=v_row.model_version_id)

        pkg_metadata: dict[str, Any] | None = None
        if v_row.resolution == "resolves":
            pkg = PackagesRepository(db_engine).get_by_name(v_row.ecosystem, v_row.normalized_name)
            if pkg is not None:
                pkg_metadata = {
                    "name": pkg.name,
                    "first_release_at": pkg.first_release_at,
                    "latest_release_at": pkg.latest_release_at,
                    "release_count": pkg.release_count,
                    "downloads_last_month": pkg.downloads_last_month,
                    "dependents_count": pkg.dependents_count,
                    "summary": pkg.summary,
                    "has_repo_url": (
                        bool(pkg.has_repo_url) if pkg.has_repo_url is not None else None
                    ),
                    "payload_truncated": bool(pkg.payload_truncated),
                }

        return CheckResponse(
            verdict_id=v_row.id,
            identifier=raw_ident,
            normalized=v_row.normalized_name,
            ecosystem=v_row.ecosystem,
            resolution=v_row.resolution,
            tier=v_row.tier,
            category=v_row.category,
            score=v_row.score,
            model=model_info,
            fusion_config_id=v_row.fusion_config_id,
            evidence=evidence_schemas,
            explanation=v_row.explanation,
            registry_metadata=pkg_metadata,
            from_cache=from_cache,
            watchlisted=bool(v_row.watchlisted),
            latency_ms=latency,
            persisted=True,
            created_at=v_row.created_at,
        )

    @app.get("/v1/watchlist", response_model=WatchlistResponse)
    def list_watchlist(
        status_filter: str | None = Query(None, alias="status"),
    ) -> WatchlistResponse:
        repo = WatchlistRepository(db_engine)
        if status_filter:
            rows = repo.list_by_status(status_filter)
        else:
            with db_engine.connect() as conn:
                cursor = conn.connection.cursor()
                cursor.execute(
                    """SELECT id, ecosystem, normalized_name, status,
                              first_seen_at, last_seen_at, run_count,
                              source_llm_count, last_checked_at,
                              registered_at, dismissed_at
                       FROM watchlist ORDER BY id ASC"""
                )
                rows = [WatchlistRow(*r) for r in cursor.fetchall()]

        items = [
            WatchlistItem(
                id=r.id,
                ecosystem=r.ecosystem,
                normalized_name=r.normalized_name,
                status=r.status,
                first_seen_at=r.first_seen_at,
                last_seen_at=r.last_seen_at,
                run_count=r.run_count,
                source_llm_count=r.source_llm_count,
                last_checked_at=r.last_checked_at,
                registered_at=r.registered_at,
                dismissed_at=r.dismissed_at,
            )
            for r in rows
        ]
        return WatchlistResponse(items=items)

    return app
