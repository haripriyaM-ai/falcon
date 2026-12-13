"""Unit tests for monitor CLI commands (TRD §10, APP_FLOW F8.1, F8.3, P5-T6)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falcon.cli.main import app
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import LLMSourcesRepository, WatchlistRepository

runner = CliRunner()


@pytest.fixture
def test_db_path(tmp_path: Path) -> Path:
    """Create test SQLite database with all migrations applied."""
    db_file = tmp_path / "falcon_cli_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)
    return db_file


def test_seeded_llm_sources(test_db_path: Path) -> None:
    """Migration 003_seed_llm_sources seeds gemini and gemma in llm_sources."""
    engine = get_engine(test_db_path)
    repo = LLMSourcesRepository(engine)
    gemini = repo.get_by_name("gemini")
    assert gemini is not None
    assert gemini.kind == "commercial"
    assert gemini.model_id == "gemini-2.5-flash"
    assert gemini.base_url == "https://generativelanguage.googleapis.com/v1beta/openai/"

    gemma = repo.get_by_name("gemma")
    assert gemma is not None
    assert gemma.kind == "open_source"
    assert gemma.model_id == "gemma-4-31b-it"
    assert gemma.base_url == "https://generativelanguage.googleapis.com/v1beta/openai/"


def test_cli_monitor_help() -> None:
    """Verify monitor commands show help text."""
    res = runner.invoke(app, ["monitor", "--help"])
    assert res.exit_code == 0
    assert "run" in res.stdout
    assert "status" in res.stdout
    assert "add-source" in res.stdout


def test_cli_monitor_add_source(test_db_path: Path) -> None:
    """Add new source via falcon monitor add-source CLI command."""
    res = runner.invoke(
        app,
        [
            "monitor",
            "add-source",
            "--name",
            "custom-llm",
            "--kind",
            "commercial",
            "--model-id",
            "custom-v1",
            "--db",
            str(test_db_path),
        ],
    )
    assert res.exit_code == 0
    assert "Registered source 'custom-llm'" in res.stdout

    # Adding again reports already registered
    res2 = runner.invoke(
        app,
        [
            "monitor",
            "add-source",
            "--name",
            "custom-llm",
            "--kind",
            "commercial",
            "--model-id",
            "custom-v1",
            "--db",
            str(test_db_path),
        ],
    )
    assert res2.exit_code == 2
    assert "already registered" in res2.stderr

    # Invalid kind exits 2
    res_invalid = runner.invoke(
        app,
        [
            "monitor",
            "add-source",
            "--name",
            "bad-llm",
            "--kind",
            "invalid_kind",
            "--model-id",
            "m1",
            "--db",
            str(test_db_path),
        ],
    )
    assert res_invalid.exit_code == 2


def test_cli_monitor_status(test_db_path: Path) -> None:
    """falcon monitor status prints status and handles JSON output and dismiss."""
    engine = get_engine(test_db_path)
    w_repo = WatchlistRepository(engine)
    item = w_repo.upsert_watching("pypi", "test-pkg", "2026-10-25T10:00:00Z", 2, 1)

    # Text output
    res = runner.invoke(app, ["monitor", "status", "--db", str(test_db_path)])
    assert res.exit_code == 0
    assert "Falcon Monitoring Status" in res.stdout
    assert "Watching:   1" in res.stdout
    assert "Configured LLM sources:" in res.stdout
    assert "gemini" in res.stdout
    assert "gemini-2.5-flash" in res.stdout

    # JSON output
    res_json = runner.invoke(
        app, ["monitor", "status", "--json", "--db", str(test_db_path)]
    )
    assert res_json.exit_code == 0
    data = json.loads(res_json.stdout)
    assert data["counts"]["watching"] == 1
    assert "sources" in data
    assert any(
        s["name"] == "gemini" and s["model_id"] == "gemini-2.5-flash"
        for s in data["sources"]
    )

    # Dismiss watchlist item
    res_dismiss = runner.invoke(
        app,
        ["monitor", "status", "--dismiss", str(item.id), "--db", str(test_db_path)],
    )
    assert res_dismiss.exit_code == 0
    assert f"Watchlist item {item.id} dismissed" in res_dismiss.stdout

    # Dismissing again fails with exit 2
    res_dismiss2 = runner.invoke(
        app,
        ["monitor", "status", "--dismiss", str(item.id), "--db", str(test_db_path)],
    )
    assert res_dismiss2.exit_code == 2


def test_cli_monitor_run_unknown_source_exits_2(test_db_path: Path) -> None:
    """falcon monitor run with unknown source exits 2 (APP_FLOW F8.1 step 1)."""
    res = runner.invoke(
        app,
        ["monitor", "run", "--source", "nonexistent-model", "--db", str(test_db_path)],
    )
    assert res.exit_code == 2
    assert "Unknown LLM source" in res.stderr


def test_cli_monitor_update_source(test_db_path: Path) -> None:
    """falcon monitor update-source modifies existing source configuration."""
    res = runner.invoke(
        app,
        [
            "monitor",
            "update-source",
            "--name",
            "gemini",
            "--model-id",
            "gemini-1.5-flash",
            "--db",
            str(test_db_path),
        ],
    )
    assert res.exit_code == 0
    assert "Updated source 'gemini'" in res.stdout

    engine = get_engine(test_db_path)
    repo = LLMSourcesRepository(engine)
    updated = repo.get_by_name("gemini")
    assert updated is not None
    assert updated.model_id == "gemini-1.5-flash"

    # Create a probe run for gemini to test protection against model_id changes
    from falcon.storage.repositories import ProbeRunsRepository

    run_repo = ProbeRunsRepository(engine)
    run_repo.create(
        llm_source_id=updated.id,
        ecosystem="pypi",
        prompts_file="test.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
        model_id_used="gemini-1.5-flash",
    )

    # Attempting to change model_id without --force must fail with exit code 2
    res_blocked = runner.invoke(
        app,
        [
            "monitor",
            "update-source",
            "--name",
            "gemini",
            "--model-id",
            "gemini-3.8-flash",
            "--db",
            str(test_db_path),
        ],
    )
    assert res_blocked.exit_code == 2
    assert "already has 1 probe run(s)" in res_blocked.stderr

    # Changing model_id WITH --force succeeds
    res_forced = runner.invoke(
        app,
        [
            "monitor",
            "update-source",
            "--name",
            "gemini",
            "--model-id",
            "gemini-3.8-flash",
            "--force",
            "--db",
            str(test_db_path),
        ],
    )
    assert res_forced.exit_code == 0
    assert "Updated source 'gemini'" in res_forced.stdout


def test_cli_monitor_add_source_with_update_flag(test_db_path: Path) -> None:
    """falcon monitor add-source with --update modifies an existing source."""
    res = runner.invoke(
        app,
        [
            "monitor",
            "add-source",
            "--name",
            "gemma",
            "--kind",
            "open_source",
            "--model-id",
            "gemma-2-9b-it",
            "--update",
            "--db",
            str(test_db_path),
        ],
    )
    assert res.exit_code == 0
    assert "Updated source 'gemma'" in res.stdout

    engine = get_engine(test_db_path)
    repo = LLMSourcesRepository(engine)
    updated = repo.get_by_name("gemma")
    assert updated is not None
    assert updated.model_id == "gemma-2-9b-it"


def test_cli_monitor_run_forwards_max_tokens(
    test_db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """falcon monitor run --max-tokens forwards max_tokens to run_probe."""
    from falcon.monitor.probe import ProbeRunSummary

    captured: dict[str, object] = {}

    def fake_run_probe(**kwargs: object) -> list[ProbeRunSummary]:
        captured.update(kwargs)
        return [
            ProbeRunSummary(
                run_id=1,
                source="gemini",
                ecosystem="pypi",
                prompts_attempted=1,
                prompts_succeeded=1,
                status="completed",
                identifiers_extracted=0,
                resolves_count=0,
                not_found_count=0,
                unavailable_count=0,
                new_watchlist_entries=0,
                max_tokens=kwargs.get("max_tokens"),  # type: ignore[arg-type]
            )
        ]

    monkeypatch.setattr("falcon.cli.main.run_probe", fake_run_probe)
    res = runner.invoke(
        app,
        [
            "monitor",
            "run",
            "--source",
            "gemini",
            "--ecosystem",
            "pypi",
            "--limit",
            "1",
            "--max-tokens",
            "300",
            "--db",
            str(test_db_path),
        ],
    )
    assert res.exit_code == 0
    assert captured["max_tokens"] == 300


def test_cli_monitor_run_repeat_and_temperature_respx(
    test_db_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--repeat N creates N separate probe_runs rows, each recording --temperature."""
    import httpx
    import respx
    from sqlalchemy import text

    from falcon.monitor.probe import ProbeRunSummary  # noqa: F401

    prompts_file = tmp_path / "prompts_pypi.jsonl"
    prompts_file.write_text(
        json.dumps(
            {
                "id": "py-test-1",
                "ecosystem": "pypi",
                "language": "python",
                "category": "general",
                "text": "Suggest a package.",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("FALCON_LLM_GEMINI_API_KEY", "test-key")
    llm_payloads: list[dict[str, object]] = []

    with respx.mock(assert_all_called=True) as mock_router:

        def _llm_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            llm_payloads.append(body)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Run pip install totally-fake-pkg"}}]},
            )

        mock_router.post(
            "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        ).mock(side_effect=_llm_handler)
        mock_router.get("https://pypi.org/pypi/totally-fake-pkg/json").mock(
            return_value=httpx.Response(404)
        )

        res = runner.invoke(
            app,
            [
                "monitor",
                "run",
                "--source",
                "gemini",
                "--prompts",
                str(prompts_file),
                "--temperature",
                "0.9",
                "--repeat",
                "2",
                "--db",
                str(test_db_path),
            ],
        )
        assert res.exit_code == 0, res.stdout + res.stderr

    assert len(llm_payloads) == 2
    assert all(p.get("temperature") == 0.9 for p in llm_payloads)

    engine = get_engine(test_db_path)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, temperature, prompts_attempted, prompts_succeeded, status "
                "FROM probe_runs ORDER BY id"
            )
        ).fetchall()
    assert len(rows) == 2
    assert rows[0][0] != rows[1][0]
    assert all(float(r[1]) == pytest.approx(0.9) for r in rows)
    assert all(r[2] == 1 and r[3] == 1 and r[4] == "completed" for r in rows)
