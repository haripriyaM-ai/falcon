"""Proactive monitoring probe orchestrator (TRD §10, APP_FLOW F8.1, P5-T4)."""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from sqlalchemy import Engine

from falcon.domain.types import Ecosystem, Resolution
from falcon.monitor.extract import extract_identifiers
from falcon.monitor.llm_clients import (
    LLMProbeClient,
    OpenAICompatibleClient,
    get_api_key_for_source,
)
from falcon.monitor.prompts import load_prompts
from falcon.monitor.watchlist import promote_to_watchlist
from falcon.registry.base import RegistryAdapter
from falcon.registry.cache import CachedRegistryAdapter
from falcon.registry.npm import NpmRegistryAdapter
from falcon.registry.pypi import PyPIRegistryAdapter
from falcon.storage.repositories import (
    LLMSourcesRepository,
    ProbeObservationsRepository,
    ProbeRunsRepository,
)

logger = logging.getLogger(__name__)


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ProbeRunSummary:
    """Summary of a completed probe run for one ecosystem prompt file."""

    run_id: int
    source: str
    ecosystem: str
    prompts_attempted: int
    prompts_succeeded: int
    status: str
    identifiers_extracted: int
    resolves_count: int
    not_found_count: int
    unavailable_count: int
    new_watchlist_entries: int
    error_message: str | None = None
    model_id_used: str | None = None
    failure_summary: str | None = None
    max_tokens: int | None = None


def run_probe(
    engine: Engine,
    source_name: str,
    prompts_path: Path | str | None = None,
    limit: int | None = None,
    delay_s: float = 0.0,
    temperature: float = 0.7,
    max_tokens: int | None = None,
    k_runs: int = 2,
    model_id: str | None = None,
    timeout_s: float = 60.0,
    max_retries: int = 5,
    client: LLMProbeClient | None = None,
    registry_adapters: dict[Ecosystem, RegistryAdapter] | None = None,
    on_progress: Callable[[str, int, int, int, str], None] | None = None,
) -> list[ProbeRunSummary]:
    """Execute proactive monitor run (APP_FLOW F8.1).

    Steps:
    1. Resolve source row in llm_sources.
    2. Check API key (if client not provided).
    3. Select prompt file(s).
    4. For each prompt file, execute probe run:
       - Query each prompt up to limit (retrying transient failures).
       - Extract package identifiers.
       - Query registry adapter directly with cache (no models, no verdicts).
       - Store observations (response SHA-256 only, never response text).
       - Record run progress, error message, failure summary, and completion status.
    5. Trigger watchlist promotion (BACKEND_SCHEMA §9.1).
    6. Return run summaries.
    """
    if max_tokens is not None and max_tokens <= 0:
        raise ValueError("max_tokens must be a positive integer")

    # 1. Resolve source
    source = LLMSourcesRepository(engine).get_by_name(source_name)
    if source is None:
        raise ValueError(f"Unknown LLM source: '{source_name}'")

    effective_model_id = model_id or source.model_id

    # 2. Setup client if not provided
    if client is None:
        api_key = get_api_key_for_source(source_name)
        if source.base_url is not None and not api_key:
            raise ValueError(
                f"Missing API key environment variable for source '{source_name}'. "
                f"Expected FALCON_LLM_{source_name.upper()}_API_KEY."
            )
        client = OpenAICompatibleClient(
            model_id=effective_model_id,
            base_url=source.base_url or "",
            api_key=api_key or "",
            timeout_s=timeout_s,
            delay_s=delay_s,
            max_retries=max_retries,
        )

    # 3. Select prompt files
    if prompts_path is not None:
        prompt_files = [Path(prompts_path)]
    else:
        prompt_files = [
            Path("data/prompts/prompts_pypi.jsonl"),
            Path("data/prompts/prompts_npm.jsonl"),
        ]

    existing_files = [f for f in prompt_files if f.is_file()]
    if not existing_files:
        raise FileNotFoundError(f"No prompt files found among: {[str(p) for p in prompt_files]}")

    summaries: list[ProbeRunSummary] = []
    run_repo = ProbeRunsRepository(engine)
    obs_repo = ProbeObservationsRepository(engine)

    # 4. Run per ecosystem prompt file
    for pfile in existing_files:
        records, corrupt_count, file_sha = load_prompts(pfile)
        if corrupt_count > 0:
            logger.warning("Skipped %d invalid JSONL lines in %s", corrupt_count, pfile)

        if limit is not None and limit > 0:
            records = records[:limit]

        if not records:
            logger.info("No valid prompt records in %s, skipping", pfile)
            continue

        ecosystem = records[0].ecosystem

        run = run_repo.create(
            llm_source_id=source.id,
            ecosystem=ecosystem.value,
            prompts_file=str(pfile),
            prompts_sha256=file_sha,
            temperature=temperature,
            status="running",
            started_at=_now_utc(),
            model_id_used=effective_model_id,
            max_tokens=max_tokens,
        )

        # Setup registry adapter for this ecosystem
        if registry_adapters and ecosystem in registry_adapters:
            adapter = registry_adapters[ecosystem]
        elif ecosystem == Ecosystem.PYPI:
            adapter = CachedRegistryAdapter(PyPIRegistryAdapter(), engine)
        else:
            adapter = CachedRegistryAdapter(NpmRegistryAdapter(), engine)

        run_registry_cache: dict[str, Resolution] = {}
        prompts_attempted = 0
        prompts_succeeded = 0
        identifiers_extracted = 0
        resolves_count = 0
        not_found_count = 0
        unavailable_count = 0
        last_error_message: str | None = None
        prompt_failures: list[str] = []

        try:
            for prompt in records:
                prompts_attempted += 1

                # Query client (retries transient errors up to max_retries internally)
                response_text: str | None = None
                try:
                    if max_tokens is not None:
                        response_text = client.probe(
                            prompt.text, temperature=temperature, max_tokens=max_tokens
                        )
                    else:
                        response_text = client.probe(prompt.text, temperature=temperature)
                except Exception as exc:
                    last_error_message = str(exc)
                    prompt_failures.append(str(exc))
                    logger.warning("Prompt %s failed: %s", prompt.id, exc)

                if response_text is None:
                    if on_progress is not None:
                        on_progress(
                            ecosystem.value,
                            prompts_attempted,
                            len(records),
                            identifiers_extracted,
                            prompt.id,
                        )
                    continue

                prompts_succeeded += 1
                response_sha = hashlib.sha256(response_text.encode("utf-8")).hexdigest()

                # Extract identifiers (TRD §10, APP_FLOW F8.1 step 4)
                extracted = extract_identifiers(response_text, ecosystem)

                for item in extracted:
                    norm = item.normalized

                    # Registry lookup (once per run per identifier, step 5)
                    if norm not in run_registry_cache:
                        try:
                            res = adapter.lookup(norm, bypass_cache=False)
                            run_registry_cache[norm] = res.resolution
                        except Exception as exc:
                            logger.warning("Registry lookup failed for %s: %s", norm, exc)
                            run_registry_cache[norm] = Resolution.UNAVAILABLE

                    resolution = run_registry_cache[norm]

                    # Store observation (never stores response text, A38)
                    try:
                        obs_repo.create(
                            probe_run_id=run.id,
                            prompt_id=prompt.id,
                            prompt_category=prompt.category,
                            response_sha256=response_sha,
                            raw_identifier=item.raw,
                            normalized_name=norm,
                            ecosystem=ecosystem.value,
                            resolution_at_probe=resolution.value,
                        )
                        identifiers_extracted += 1
                        if resolution == Resolution.RESOLVES:
                            resolves_count += 1
                        elif resolution == Resolution.NOT_FOUND:
                            not_found_count += 1
                        elif resolution == Resolution.UNAVAILABLE:
                            unavailable_count += 1
                    except Exception as exc:
                        logger.debug(
                            "Duplicate observation skipped for %s in prompt %s: %s",
                            norm,
                            prompt.id,
                            exc,
                        )

                if on_progress is not None:
                    on_progress(
                        ecosystem.value,
                        prompts_attempted,
                        len(records),
                        identifiers_extracted,
                        prompt.id,
                    )
        except KeyboardInterrupt:
            status = "partial" if prompts_succeeded > 0 else "failed"
            interrupted_err = (
                f"Interrupted by user ({prompts_succeeded}/{prompts_attempted} succeeded)"
            )
            run_repo.update_progress(
                run_id=run.id,
                attempted=prompts_attempted,
                succeeded=prompts_succeeded,
                status=status,
                finished_at=_now_utc(),
                error_message=interrupted_err,
            )
            promote_to_watchlist(engine, k=k_runs)
            raise

        # Build one-line summary of failure reasons (Requirement 3)
        failure_summary: str | None = None
        if prompt_failures:
            counts: dict[str, int] = {}
            for f in prompt_failures:
                counts[f] = counts.get(f, 0) + 1
            summary_parts = [
                f"{cnt}x '{reason}'" if cnt > 1 else f"'{reason}'"
                for reason, cnt in counts.items()
            ]
            failure_summary = "; ".join(summary_parts)
            if len(failure_summary) > 500:
                failure_summary = failure_summary[:497] + "..."

        # Determine run status (APP_FLOW F8.1 step 7)
        if prompts_succeeded == prompts_attempted and prompts_attempted > 0:
            status = "completed"
        elif prompts_succeeded > 0:
            status = "partial"
        else:
            status = "failed"

        # Requirement 1: probe_runs.error_message must be filled for every failed or partial run
        error_to_record: str | None = None
        if status in ("failed", "partial"):
            error_to_record = (
                failure_summary
                or last_error_message
                or f"Run finished as {status} ({prompts_succeeded}/{prompts_attempted} succeeded)"
            )

        run_repo.update_progress(
            run_id=run.id,
            attempted=prompts_attempted,
            succeeded=prompts_succeeded,
            status=status,
            finished_at=_now_utc(),
            error_message=error_to_record,
        )

        # 5. Watchlist promotion after run (BACKEND_SCHEMA §9.1)
        new_watchlist = promote_to_watchlist(engine, k=k_runs)

        summary = ProbeRunSummary(
            run_id=run.id,
            source=source.name,
            ecosystem=ecosystem.value,
            prompts_attempted=prompts_attempted,
            prompts_succeeded=prompts_succeeded,
            status=status,
            identifiers_extracted=identifiers_extracted,
            resolves_count=resolves_count,
            not_found_count=not_found_count,
            unavailable_count=unavailable_count,
            new_watchlist_entries=new_watchlist,
            error_message=error_to_record,
            model_id_used=effective_model_id,
            failure_summary=failure_summary,
            max_tokens=max_tokens,
        )
        summaries.append(summary)

    return summaries
