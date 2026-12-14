"""Unit tests for dataset assembly, splitting, A31 check, and snapshots (P6-T3, P6-T4, P6-T5)."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import Engine
from typer.testing import CliRunner

from falcon.cli.main import app
from falcon.config import FalconConfig
from falcon.data.build import build_dataset, canonical_csv_and_sha256, get_snapshot_stats
from falcon.data.sources import (
    NPM_N2_SEARCH_URL,
    NPM_N3_ALL_DOCS_URL,
    NPM_N3_NAMES_FALLBACK_URL,
    NPM_N4_RECENT_URL,
    PYPI_N2_POPULAR_URL,
    PYPI_N3_RANDOM_URL,
    PYPI_N4_RECENT_URL,
    SourceCandidate,
    SourceHttpClient,
)
from falcon.data.splits import (
    SampleDraft,
    StratumTooSmallError,
    assign_role_a_splits,
    check_db_split_leakage,
    check_in_memory_leakage,
    compute_group_key,
)
from falcon.domain.types import Ecosystem
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    LLMSourcesRepository,
    ProbeObservationsRepository,
    ProbeRunsRepository,
)

runner = CliRunner()


@pytest.fixture
def db_engine(tmp_path: Path) -> Engine:
    engine = get_engine(tmp_path / "data_build_test.db")
    run_migrations(engine)
    return engine


def _seed_probes(
    engine: Engine,
    *,
    source_name: str = "gemini",
    n_pypi_pos: int = 20,
    n_pypi_neg: int = 20,
    n_npm_pos: int = 20,
    n_npm_neg: int = 20,
) -> list[str]:
    llm = LLMSourcesRepository(engine).get_by_name(source_name)
    assert llm is not None
    run_repo = ProbeRunsRepository(engine)
    obs_repo = ProbeObservationsRepository(engine)

    run_py = run_repo.create(
        llm_source_id=llm.id,
        ecosystem="pypi",
        prompts_file="prompts_pypi.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
    )
    run_npm = run_repo.create(
        llm_source_id=llm.id,
        ecosystem="npm",
        prompts_file="prompts_npm.jsonl",
        prompts_sha256="b" * 64,
        temperature=0.7,
        status="completed",
    )

    pos_names: list[str] = []
    for i in range(n_pypi_pos):
        name = f"fake-py-pkg-{i:03d}"
        pos_names.append(f"pypi:{name}")
        obs_repo.create(
            probe_run_id=run_py.id,
            prompt_id=f"py-{i}",
            prompt_category="web",
            response_sha256=f"{i:064x}",
            raw_identifier=name,
            normalized_name=name,
            ecosystem="pypi",
            resolution_at_probe="not_found",
            observed_at="2026-12-01T10:00:00Z",
        )
    for i in range(n_pypi_neg):
        name = f"real-py-pkg-{i:03d}"
        obs_repo.create(
            probe_run_id=run_py.id,
            prompt_id=f"py-n-{i}",
            prompt_category="web",
            response_sha256=f"{1000 + i:064x}",
            raw_identifier=name,
            normalized_name=name,
            ecosystem="pypi",
            resolution_at_probe="resolves",
            observed_at="2026-12-01T10:01:00Z",
        )

    for i in range(n_npm_pos):
        name = f"fake-npm-pkg-{i:03d}"
        pos_names.append(f"npm:{name}")
        obs_repo.create(
            probe_run_id=run_npm.id,
            prompt_id=f"npm-{i}",
            prompt_category="web",
            response_sha256=f"{2000 + i:064x}",
            raw_identifier=name,
            normalized_name=name,
            ecosystem="npm",
            resolution_at_probe="not_found",
            observed_at="2026-12-01T10:02:00Z",
        )
    for i in range(n_npm_neg):
        name = f"real-npm-pkg-{i:03d}"
        obs_repo.create(
            probe_run_id=run_npm.id,
            prompt_id=f"npm-n-{i}",
            prompt_category="web",
            response_sha256=f"{3000 + i:064x}",
            raw_identifier=name,
            normalized_name=name,
            ecosystem="npm",
            resolution_at_probe="resolves",
            observed_at="2026-12-01T10:03:00Z",
        )
    return pos_names


def test_split_determinism_and_grouped_collisions() -> None:
    """Same seed produces identical splits; separator-collapsed group_key stays in one split."""
    cands: list[SourceCandidate] = []
    # 20 PyPI positives + 20 negatives
    for i in range(20):
        cands.append(
            SourceCandidate(
                Ecosystem.PYPI, f"py-pos-{i}", "A", "probe", 1, "2026-12-01T00:00:00Z", 1
            )
        )
        cands.append(
            SourceCandidate(
                Ecosystem.PYPI, f"py-neg-{i}", "A", "n1_llm_resolving", 0, "2026-12-01T00:00:00Z", 1
            )
        )
    # 20 npm positives + 20 negatives, plus grouped collision variants in npm
    for i in range(20):
        cands.append(
            SourceCandidate(
                Ecosystem.NPM, f"npm-pos-{i}", "A", "probe", 1, "2026-12-01T00:00:00Z", 1
            )
        )
    for variant in ("foo-bar", "foo_bar", "foobar"):
        cands.append(
            SourceCandidate(
                Ecosystem.NPM, variant, "A", "n2_popular", 0, "2026-12-01T00:00:00Z", None
            )
        )
    for i in range(17):
        cands.append(
            SourceCandidate(
                Ecosystem.NPM, f"npm-neg-{i}", "A", "n2_popular", 0, "2026-12-01T00:00:00Z", None
            )
        )
    # Stress N4 candidate that collides with foo-bar group_key + a clean stress candidate
    cands.append(
        SourceCandidate(Ecosystem.NPM, "foo.bar", "A", "n4_recent", 0, "2026-12-01T00:00:00Z")
    )
    cands.append(
        SourceCandidate(
            Ecosystem.PYPI, "brand-new-lib", "A", "n4_recent", 0, "2026-12-01T00:00:00Z"
        )
    )

    assert compute_group_key("foo-bar") == "foobar"
    assert compute_group_key("foo_bar") == "foobar"

    res1 = assign_role_a_splits(cands, seed=42, min_stratum_size=20)
    res2 = assign_role_a_splits(cands, seed=42, min_stratum_size=20)
    assert res1.samples == res2.samples
    assert res1.pilot is False
    assert res1.dropped_stress_collisions == 1  # foo.bar dropped from stress

    variant_splits = {
        s.split for s in res1.samples if s.ecosystem == "npm" and s.group_key == "foobar"
    }
    assert len(variant_splits) == 1
    assert "stress" not in variant_splits

    stress_names = {s.normalized_name for s in res1.samples if s.split == "stress"}
    assert stress_names == {"brand-new-lib"}
    check_in_memory_leakage(res1.samples)


def test_stratum_too_small_aborts() -> None:
    """Fewer than min_stratum_size in any stratum raises StratumTooSmallError."""
    cands = [
        SourceCandidate(Ecosystem.PYPI, f"p-{i}", "A", "probe", 1, "2026-12-01T00:00:00Z", 1)
        for i in range(19)
    ] + [
        SourceCandidate(
            Ecosystem.PYPI, f"n-{i}", "A", "n1_llm_resolving", 0, "2026-12-01T00:00:00Z", 1
        )
        for i in range(20)
    ]
    with pytest.raises(StratumTooSmallError, match="shortfall"):
        assign_role_a_splits(cands, seed=42, min_stratum_size=20, ecosystems=("pypi",))


def test_canonical_csv_and_sha256_deterministic() -> None:
    """Canonical CSV ordering and SHA-256 checksum remain identical regardless of input order."""
    s1 = SampleDraft(
        "A", "pypi", "z-pkg", "zpkg", 1, "probe", 1, "gemini", "train", "2026-12-01T00:00:00Z"
    )
    s2 = SampleDraft(
        "A", "npm", "a-pkg", "apkg", 0, "n2_popular", None, "", "val", "2026-12-01T00:00:00Z"
    )
    csv1, h1 = canonical_csv_and_sha256([s1, s2])
    csv2, h2 = canonical_csv_and_sha256([s2, s1])
    assert csv1 == csv2
    assert h1 == h2
    assert len(h1) == 64
    lines = csv1.splitlines()
    assert lines[0] == "role,ecosystem,normalized_name,label,source_kind,source_llm,split"
    assert lines[1].startswith("A,npm,a-pkg,0,n2_popular,,val")
    assert lines[2].startswith("A,pypi,z-pkg,1,probe,gemini,train")


@respx.mock
def test_build_dataset_with_a31_drop_and_unreachable_source(db_engine: Engine) -> None:
    """build_dataset runs A31 double-check, handles unreachable public source, skips B_REF."""
    # Seed 21 pypi pos so after 1 A31 drop we still have 20, and 20 npm pos
    _seed_probes(db_engine, n_pypi_pos=21, n_pypi_neg=20, n_npm_pos=20, n_npm_neg=20)

    # First PyPI positive became registered (200) -> dropped by A31! Rest are 404.
    respx.get("https://pypi.org/pypi/fake-py-pkg-000/json").mock(
        return_value=httpx.Response(200, json={"info": {"name": "fake-py-pkg-000"}, "releases": {}})
    )
    for i in range(1, 21):
        respx.get(f"https://pypi.org/pypi/fake-py-pkg-{i:03d}/json").mock(
            return_value=httpx.Response(404)
        )
    for i in range(20):
        respx.get(f"https://registry.npmjs.org/fake-npm-pkg-{i:03d}").mock(
            return_value=httpx.Response(404)
        )

    # Public negative sources: mock PyPI N2 + N4 ok; simulate PyPI N3 + npm N2/N3/N4 unavailable
    respx.get(PYPI_N2_POPULAR_URL).mock(
        return_value=httpx.Response(200, json={"rows": [{"project": "urllib3"}]})
    )
    respx.get(PYPI_N3_RANDOM_URL).mock(return_value=httpx.Response(503))
    respx.get(PYPI_N4_RECENT_URL).mock(
        return_value=httpx.Response(
            200,
            text=(
                "<rss><channel><item>"
                "<title>fresh-py-lib added to PyPI</title>"
                "<link>https://pypi.org/project/fresh-py-lib/</link>"
                "</item></channel></rss>"
            ),
        )
    )
    respx.get(NPM_N2_SEARCH_URL).mock(return_value=httpx.Response(503))
    respx.get(NPM_N3_ALL_DOCS_URL).mock(return_value=httpx.Response(503))
    respx.get(NPM_N3_NAMES_FALLBACK_URL).mock(return_value=httpx.Response(503))
    respx.get(NPM_N4_RECENT_URL).mock(return_value=httpx.Response(503))

    cfg = FalconConfig()
    summary = build_dataset(
        db_engine,
        name="snap-test-1",
        seed=42,
        min_stratum_size=20,
        include_b_ref=False,
        included_sources=None,
        sources_config_path=None,
        config=cfg,
        source_http_client=SourceHttpClient(timeout_s=5.0, retries=0),
    )

    assert summary.snapshot.name == "snap-test-1"
    assert summary.pilot is False
    assert summary.dropped_by_a31_count == 1
    assert summary.config["include_b_ref"] is False
    assert summary.source_availability["n2_popular_pypi"]["available"] is True
    assert summary.source_availability["n3_random_pypi"]["available"] is False
    assert check_db_split_leakage(db_engine, summary.snapshot.id) == 0

    stats = get_snapshot_stats(db_engine, snapshot_name="snap-test-1")
    assert stats["strata_core"] == {"npm:0": 20, "npm:1": 20, "pypi:0": 21, "pypi:1": 20}
    assert stats["dropped_by_a31_count"] == 1
    assert any(
        r["split"] == "stress" and r["source_kind"] == "n4_recent"
        for r in stats["role_a_by_eco_split_label_source"]
    )


@respx.mock
def test_cli_data_build_and_stats_pilot_mode(tmp_path: Path) -> None:
    """CLI falcon data build + stats records pilot=true and prints PILOT DATASET."""
    db_file = tmp_path / "pilot.db"
    engine = get_engine(db_file)
    run_migrations(engine)
    _seed_probes(engine, n_pypi_pos=20, n_pypi_neg=20, n_npm_pos=15, n_npm_neg=20)

    for i in range(20):
        respx.get(f"https://pypi.org/pypi/fake-py-pkg-{i:03d}/json").mock(
            return_value=httpx.Response(404)
        )
    for i in range(15):
        respx.get(f"https://registry.npmjs.org/fake-npm-pkg-{i:03d}").mock(
            return_value=httpx.Response(404)
        )
    respx.get(PYPI_N2_POPULAR_URL).mock(
        return_value=httpx.Response(200, json={"rows": [{"project": "requests"}]})
    )
    respx.get(PYPI_N3_RANDOM_URL).mock(
        return_value=httpx.Response(200, json={"projects": [{"name": "randpkg"}]})
    )
    respx.get(PYPI_N4_RECENT_URL).mock(
        return_value=httpx.Response(
            200,
            text="<rss><channel><item><link>https://pypi.org/project/newlib/</link></item></channel></rss>",
        )
    )
    respx.get(NPM_N2_SEARCH_URL).mock(return_value=httpx.Response(503))
    respx.get(NPM_N3_ALL_DOCS_URL).mock(return_value=httpx.Response(503))
    respx.get(NPM_N3_NAMES_FALLBACK_URL).mock(return_value=httpx.Response(503))
    respx.get(NPM_N4_RECENT_URL).mock(return_value=httpx.Response(503))

    # Default min_stratum_size=20 aborts with exit code 2 on npm=15
    res_abort = runner.invoke(
        app,
        ["data", "build", "--sources-config", "nonexistent.json", "--db", str(db_file)],
    )
    assert res_abort.exit_code == 2

    # With --min-stratum-size 15 succeeds in PILOT MODE
    res_ok = runner.invoke(
        app,
        [
            "data",
            "build",
            "--name",
            "pilot-snap",
            "--min-stratum-size",
            "15",
            "--sources-config",
            "nonexistent.json",
            "--db",
            str(db_file),
        ],
    )
    assert res_ok.exit_code == 0, res_ok.stdout + res_ok.stderr
    assert "PILOT DATASET" in res_ok.stdout

    res_stats = runner.invoke(app, ["data", "stats", "--db", str(db_file)])
    assert res_stats.exit_code == 0
    assert "PILOT DATASET" in res_stats.stdout
    assert "pilot-snap" in res_stats.stdout

    res_stats_json = runner.invoke(app, ["data", "stats", "--json", "--db", str(db_file)])
    assert res_stats_json.exit_code == 0
    parsed = json.loads(res_stats_json.stdout)
    assert parsed["pilot"] is True
    assert parsed["min_stratum_size"] == 15
    assert parsed["smallest_stratum_size"] == 15
    assert parsed["include_b_ref"] is False

