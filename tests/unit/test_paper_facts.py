"""Unit tests for research/06_paper_facts.py."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    DatasetSamplesRepository,
    DatasetSnapshotsRepository,
    LLMSourcesRepository,
    ProbeObservationsRepository,
    ProbeRunsRepository,
)


def _load_module() -> object:
    mod_path = Path(__file__).resolve().parents[2] / "research" / "06_paper_facts.py"
    spec = importlib.util.spec_from_file_location("paper_facts_mod", mod_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_paper_facts_runs_on_db_copy_and_fixture(tmp_path: Path) -> None:
    """Script runs cleanly on a DB copy (or migrated fixture copy) and writes facts."""
    mod = _load_module()
    write_paper_facts = getattr(mod, "write_paper_facts")

    real_db = Path(__file__).resolve().parents[2] / "var" / "falcon.db"
    if real_db.is_file():
        db_copy = tmp_path / "falcon_copy.db"
        src = sqlite3.connect(f"file:{real_db}?mode=ro", uri=True)
        dst = sqlite3.connect(db_copy)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()

        out_dir = tmp_path / "paper_material"
        facts = write_paper_facts(db_path=db_copy, output_dir=out_dir)
        assert (out_dir / "facts.json").is_file()
        assert (out_dir / "FACTS.md").is_file()
        assert facts["dataset"]["snapshot_present"] is True
        assert any(
            r["source"] == "ollama-llama32-1b" and r["ecosystem"] == "pypi"
            for r in facts["probe_source_ecosystem_stats"]
        )

    # Also test against a minimal self-contained DB copy so test passes without var/falcon.db
    fix_db = tmp_path / "fixture.db"
    engine = get_engine(fix_db)
    run_migrations(engine)

    llm = LLMSourcesRepository(engine).get_by_name("gemini")
    assert llm is not None
    run = ProbeRunsRepository(engine).create(
        llm_source_id=llm.id,
        ecosystem="pypi",
        prompts_file="prompts_pypi.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.8,
        status="completed",
        model_id_used="gemini-test",
        max_tokens=200,
    )
    obs_repo = ProbeObservationsRepository(engine)
    obs_repo.create(
        probe_run_id=run.id,
        prompt_id="py-1",
        prompt_category="web",
        response_sha256="b" * 64,
        raw_identifier="fake-pkg",
        normalized_name="fake-pkg",
        ecosystem="pypi",
        resolution_at_probe="not_found",
        observed_at="2026-12-01T00:00:00Z",
    )
    obs_repo.create(
        probe_run_id=run.id,
        prompt_id="py-2",
        prompt_category="web",
        response_sha256="c" * 64,
        raw_identifier="requests",
        normalized_name="requests",
        ecosystem="pypi",
        resolution_at_probe="resolves",
        observed_at="2026-12-01T00:01:00Z",
    )
    snap = DatasetSnapshotsRepository(engine).create(
        name="snap-1",
        row_count=2,
        sha256="d" * 64,
        split_seed=42,
        config_json=json.dumps(
            {
                "pilot": False,
                "min_stratum_size": 20,
                "double_check": {"performed_at": "2026-12-01T00:02:00Z", "dropped_registered": 0},
                "source_availability": {"probe": {"available": True, "count": 1}},
            }
        ),
    )
    s_repo = DatasetSamplesRepository(engine)
    s_repo.create(snap.id, "A", "pypi", "fake-pkg", "fakepkg", 1, "probe", "train", llm.id)
    s_repo.create(
        snap.id, "A", "pypi", "requests", "requests", 0, "n1_llm_resolving", "test", llm.id
    )
    engine.dispose()

    fix_copy = tmp_path / "fixture_copy.db"
    src_fix = sqlite3.connect(f"file:{fix_db}?mode=ro", uri=True)
    dst_fix = sqlite3.connect(fix_copy)
    try:
        src_fix.backup(dst_fix)
    finally:
        dst_fix.close()
        src_fix.close()

    fix_out = tmp_path / "fix_paper_material"
    fix_facts = write_paper_facts(db_path=fix_copy, output_dir=fix_out)
    assert fix_facts["probe_source_ecosystem_stats"][0]["not_found_rate_extractions"] == 0.5
    assert fix_facts["source_sampling_and_timestamps"][0]["max_tokens_values"] == [200]
