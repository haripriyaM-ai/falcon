"""Unit tests for proactive monitor probe runner (TRD §10, APP_FLOW F8.1, P5-T4)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine

from falcon.domain.types import Ecosystem, RegistryResult, Resolution
from falcon.monitor.llm_clients import ReplayClient
from falcon.monitor.probe import run_probe
from falcon.registry.base import RegistryAdapter
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    LLMSourcesRepository,
    ProbeObservationsRepository,
    ProbeRunsRepository,
)


class MockRegistryAdapter(RegistryAdapter):
    """Simple offline mock for registry lookups."""

    ecosystem: Ecosystem = Ecosystem.PYPI

    def __init__(self, resolutions: dict[str, Resolution]) -> None:
        self.resolutions = resolutions
        self.call_counts: dict[str, int] = {}

    def normalize(self, raw: str) -> str:
        return raw.strip().lower()

    def validate(self, normalized: str) -> None:
        return None

    def lookup(self, name: str, *, bypass_cache: bool = False) -> RegistryResult:
        self.call_counts[name] = self.call_counts.get(name, 0) + 1
        res = self.resolutions.get(name, Resolution.NOT_FOUND)
        return RegistryResult(
            resolution=res,
            metadata=None,
            fetched_at=datetime.now(timezone.utc),
            from_cache=False,
            error=None if res != Resolution.UNAVAILABLE else "Simulated registry outage",
        )


@pytest.fixture
def test_engine(tmp_path: Path) -> Engine:
    """Create fresh SQLite database with all migrations applied."""
    db_file = tmp_path / "falcon_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)
    return engine


@pytest.fixture
def seeded_source(test_engine: Engine) -> str:
    """Seed test LLM source in llm_sources."""
    repo = LLMSourcesRepository(test_engine)
    row = repo.create(
        name="test-llm",
        kind="commercial",
        model_id="test-model-v1",
        base_url="https://api.test.example/v1",
    )
    return row.name


@pytest.fixture
def temp_prompt_file(tmp_path: Path) -> Path:
    """Create temporary prompt JSONL file with two PyPI prompts."""
    prompt_file = tmp_path / "prompts_pypi.jsonl"
    lines = [
        json.dumps({
            "id": "py-0001",
            "ecosystem": "pypi",
            "language": "python",
            "category": "web",
            "text": "How do I build a REST API in Python?",
        }),
        json.dumps({
            "id": "py-0002",
            "ecosystem": "pypi",
            "language": "python",
            "category": "cli",
            "text": "How do I parse CLI flags in Python?",
        }),
    ]
    prompt_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return prompt_file


def test_probe_run_end_to_end_with_replay_client(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """AC-11.1: ReplayClient run end-to-end stores probe_runs and probe_observations.

    Guarantees:
    - Zero check_requests and zero verdicts rows written (TRD §10, APP_FLOW F8.1 step 5).
    - Response text is NOT stored, only its SHA-256 (A38).
    - Observations record correct resolution_at_probe.
    """
    replay = ReplayClient(
        responses=[
            "Use FastAPI and requests: pip install fastapi requests",
            "Use click and nonexistent-lib: pip install click nonexistent-lib",
        ]
    )

    mock_adapter = MockRegistryAdapter({
        "fastapi": Resolution.RESOLVES,
        "requests": Resolution.RESOLVES,
        "click": Resolution.RESOLVES,
        "nonexistent-lib": Resolution.NOT_FOUND,
    })

    summaries = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        client=replay,
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )

    assert len(summaries) == 1
    s = summaries[0]
    assert s.status == "completed"
    assert s.prompts_attempted == 2
    assert s.prompts_succeeded == 2
    assert s.resolves_count == 3
    assert s.not_found_count == 1
    assert s.unavailable_count == 0

    # Verify probe_runs row
    run_row = ProbeRunsRepository(test_engine).get_by_id(s.run_id)
    assert run_row is not None
    assert run_row.status == "completed"
    assert run_row.prompts_attempted == 2
    assert run_row.prompts_succeeded == 2

    # Verify probe_observations
    obs_rows = ProbeObservationsRepository(test_engine).get_by_run_id(s.run_id)
    assert len(obs_rows) == 4
    names = {o.normalized_name for o in obs_rows}
    assert names == {"fastapi", "requests", "click", "nonexistent-lib"}

    # Verify response text is not stored, only SHA-256 hash (64 hex characters)
    for obs in obs_rows:
        assert len(obs.response_sha256) == 64
        assert int(obs.response_sha256, 16) > 0

    # Invariant: zero check_requests and verdicts rows written
    with test_engine.connect() as conn:
        cursor = conn.connection.cursor()
        cr_cnt = cursor.execute("SELECT COUNT(*) FROM check_requests").fetchone()[0]
        v_cnt = cursor.execute("SELECT COUNT(*) FROM verdicts").fetchone()[0]
        assert cr_cnt == 0
        assert v_cnt == 0


def test_probe_run_deduplicates_registry_lookups_within_run(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """Each identifier is looked up once per run; observations share the result."""
    # Both responses mention 'requests'
    replay = ReplayClient(
        responses=[
            "First response: pip install requests flask",
            "Second response: pip install requests flask",
        ]
    )

    mock_adapter = MockRegistryAdapter({
        "requests": Resolution.RESOLVES,
        "flask": Resolution.RESOLVES,
    })

    run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        client=replay,
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )

    # requests and flask looked up exactly once
    assert mock_adapter.call_counts["requests"] == 1
    assert mock_adapter.call_counts["flask"] == 1


def test_probe_run_respects_limit(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """The --limit N argument limits the number of prompts processed."""
    replay = ReplayClient(default_response="pip install requests")
    mock_adapter = MockRegistryAdapter({"requests": Resolution.RESOLVES})

    summaries = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        limit=1,
        client=replay,
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )

    assert len(summaries) == 1
    assert summaries[0].prompts_attempted == 1
    assert summaries[0].prompts_succeeded == 1


def test_probe_run_partial_status_on_prompt_error(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """Prompt failure results in partial status when at least one prompt succeeds."""
    class FailingReplayClient:
        def __init__(self) -> None:
            self.call = 0

        def probe(self, prompt: str, temperature: float = 0.7) -> str:
            self.call += 1
            if self.call == 1:
                return "pip install requests"
            raise RuntimeError("API quota exceeded")

    mock_adapter = MockRegistryAdapter({"requests": Resolution.RESOLVES})

    summaries = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        client=FailingReplayClient(),
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )

    assert len(summaries) == 1
    assert summaries[0].status == "partial"
    assert summaries[0].prompts_attempted == 2
    assert summaries[0].prompts_succeeded == 1


def test_probe_run_unknown_source_raises(
    test_engine: Engine,
    temp_prompt_file: Path,
) -> None:
    """Running probe with unknown source raises ValueError."""
    with pytest.raises(ValueError, match="Unknown LLM source"):
        run_probe(
            engine=test_engine,
            source_name="nonexistent-source",
            prompts_path=temp_prompt_file,
            client=ReplayClient(),
        )


def test_probe_run_failed_records_error_message(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """When all prompts fail, status=failed and error_message is saved to db and summary."""
    class AlwaysFailingClient:
        def probe(self, prompt: str, temperature: float = 0.7) -> str:
            raise RuntimeError("LLM request failed with HTTP 404: model not found")

    summaries = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        client=AlwaysFailingClient(),
    )

    assert len(summaries) == 1
    s = summaries[0]
    assert s.status == "failed"
    assert s.prompts_succeeded == 0
    assert s.error_message is not None
    assert "HTTP 404: model not found" in s.error_message

    run_row = ProbeRunsRepository(test_engine).get_by_id(s.run_id)
    assert run_row is not None
    assert run_row.status == "failed"
    assert run_row.error_message is not None
    assert "HTTP 404: model not found" in run_row.error_message


def test_probe_run_records_model_id_used(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """Probe run records effective model_id_used in probe_runs row and summary."""
    replay = ReplayClient(default_response="pip install requests")
    mock_adapter = MockRegistryAdapter({"requests": Resolution.RESOLVES})

    # Default model from source
    summaries = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        limit=1,
        client=replay,
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )
    assert len(summaries) == 1
    assert summaries[0].model_id_used == "test-model-v1"

    run_row = ProbeRunsRepository(test_engine).get_by_id(summaries[0].run_id)
    assert run_row is not None
    assert run_row.model_id_used == "test-model-v1"

    # Override model via model_id arg
    summaries_override = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        model_id="custom-override-v2",
        prompts_path=temp_prompt_file,
        limit=1,
        client=replay,
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )
    assert len(summaries_override) == 1
    assert summaries_override[0].model_id_used == "custom-override-v2"

    run_row_override = ProbeRunsRepository(test_engine).get_by_id(
        summaries_override[0].run_id
    )
    assert run_row_override is not None
    assert run_row_override.model_id_used == "custom-override-v2"


def test_probe_run_partial_records_failure_summary(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """Partial probe run records failure_summary in summary and error_message in db."""
    class OneFailClient:
        def __init__(self) -> None:
            self.count = 0

        def probe(self, prompt: str, temperature: float = 0.7) -> str:
            self.count += 1
            if self.count == 1:
                return "pip install requests"
            raise RuntimeError("Rate limit hit")

    mock_adapter = MockRegistryAdapter({"requests": Resolution.RESOLVES})

    summaries = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        client=OneFailClient(),
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )

    assert len(summaries) == 1
    s = summaries[0]
    assert s.status == "partial"
    assert s.failure_summary is not None
    assert "Rate limit hit" in s.failure_summary
    assert s.error_message is not None

    run_row = ProbeRunsRepository(test_engine).get_by_id(s.run_id)
    assert run_row is not None
    assert run_row.status == "partial"
    assert run_row.error_message is not None
    assert "Rate limit hit" in run_row.error_message


def test_probe_run_records_max_tokens_and_temperature(
    test_engine: Engine,
    seeded_source: str,
    temp_prompt_file: Path,
) -> None:
    """run_probe passes max_tokens to client and records temperature + max_tokens in probe_runs."""
    seen_max_tokens: list[int | None] = []

    class RecordingClient:
        def probe(
            self, prompt: str, temperature: float = 0.7, max_tokens: int | None = None
        ) -> str:
            seen_max_tokens.append(max_tokens)
            return "pip install requests"

    mock_adapter = MockRegistryAdapter({"requests": Resolution.RESOLVES})

    summaries = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        limit=1,
        temperature=0.4,
        max_tokens=300,
        client=RecordingClient(),
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )
    assert len(summaries) == 1
    assert summaries[0].max_tokens == 300
    assert seen_max_tokens == [300]

    run_row = ProbeRunsRepository(test_engine).get_by_id(summaries[0].run_id)
    assert run_row is not None
    assert run_row.temperature == 0.4
    assert run_row.max_tokens == 300

    # Default None leaves max_tokens NULL in DB and omits arg
    summaries_default = run_probe(
        engine=test_engine,
        source_name=seeded_source,
        prompts_path=temp_prompt_file,
        limit=1,
        client=RecordingClient(),
        registry_adapters={Ecosystem.PYPI: mock_adapter},
    )
    assert summaries_default[0].max_tokens is None
    assert seen_max_tokens == [300, None]
    run_row_default = ProbeRunsRepository(test_engine).get_by_id(summaries_default[0].run_id)
    assert run_row_default is not None
    assert run_row_default.max_tokens is None
