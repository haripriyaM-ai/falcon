"""Tests for database repositories, activation helpers, and query patterns.

Verifies BACKEND_SCHEMA §2, §3, §4, §5, §9 and IMPLEMENTATION_PLAN P1-T3, P1-T4, P1-T5.
"""
from pathlib import Path

from falcon.storage.db import get_engine, run_migrations
from falcon.storage.queries import (
    check_split_leakage,
    find_watchlist_promotion_candidates,
    get_active_fusion_config_id,
    get_active_model_id,
    get_maintainer_history,
    get_recheck_candidates,
    lookup_pipeline_watchlist,
    read_registry_cache,
)
from falcon.storage.repositories import (
    CheckRequestsRepository,
    DatasetSamplesRepository,
    DatasetSnapshotsRepository,
    FeedbackRepository,
    FusionConfigsRepository,
    LLMSourcesRepository,
    ModelVersionsRepository,
    PackagesRepository,
    ProbeObservationsRepository,
    ProbeRunsRepository,
    RegistryCacheRepository,
    VerdictsRepository,
    WatchlistRepository,
    activate_fusion,
    activate_model,
)


def test_repositories_crud(tmp_path: Path) -> None:
    """Verifies dataclass-returning repositories for every table."""
    db_file = tmp_path / "repo_crud.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    # 1. LLM Sources
    llm_repo = LLMSourcesRepository(engine)
    src = llm_repo.create(
        name="local-open-1",
        kind="open_source",
        model_id="deepseek-coder",
        base_url="http://127.0.0.1:11434/v1",
        provider="local",
    )
    assert src.id is not None
    assert src.name == "local-open-1"
    assert llm_repo.get_by_name("local-open-1") == src
    assert src in llm_repo.list_all()
    assert len(llm_repo.list_all()) == 3  # 2 seeded (gemini, gemma) + 1 added

    # Update source
    assert llm_repo.update("local-open-1", model_id="deepseek-coder-v2") is True
    updated_src = llm_repo.get_by_name("local-open-1")
    assert updated_src is not None
    assert updated_src.model_id == "deepseek-coder-v2"
    assert llm_repo.update("nonexistent", model_id="foo") is False

    # 2. Dataset Snapshots
    snap_repo = DatasetSnapshotsRepository(engine)
    snap = snap_repo.create(
        name="snap-2026-10-23",
        row_count=100,
        sha256="a" * 64,
        split_seed=42,
        config_json='{"split":{"train":0.7}}',
    )
    assert snap.id is not None
    assert snap_repo.get_by_name("snap-2026-10-23") == snap

    # 3. Dataset Samples
    sample_repo = DatasetSamplesRepository(engine)
    sample = sample_repo.create(
        snapshot_id=snap.id,
        role="A",
        ecosystem="pypi",
        normalized_name="fast-date-utils",
        group_key="fastdateutils",
        label=1,
        source_kind="probe",
        split="train",
        source_llm_id=src.id,
    )
    assert sample.id is not None
    samples = sample_repo.get_by_snapshot(snap.id)
    assert len(samples) == 1
    assert samples[0].normalized_name == "fast-date-utils"

    # 4. Model Versions
    model_repo = ModelVersionsRepository(engine)
    m_v1 = model_repo.create(
        model_type="A",
        version="2026-10-23-001",
        variant="A0",
        ecosystems_json='["pypi"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="models/a/2026-10-23-001",
        artifact_sha256="b" * 64,
        feature_spec_sha256="c" * 64,
        seed=42,
        metrics_json='{"validation":{}}',
    )
    assert m_v1.id is not None
    assert m_v1.is_active == 0
    assert model_repo.get_by_id(m_v1.id) == m_v1

    # 5. Fusion Configs
    fusion_repo = FusionConfigsRepository(engine)
    # 002 already seeded active fusion config v1
    active_fc = fusion_repo.get_active()
    assert active_fc is not None
    assert active_fc.version == 1

    # 6. Packages, Maintainers, Dependencies
    pkg_repo = PackagesRepository(engine)
    pkg = pkg_repo.upsert(
        ecosystem="pypi",
        name="requests",
        first_release_at="2011-02-14T00:00:00Z",
        latest_release_at="2026-01-01T00:00:00Z",
        release_count=45,
        downloads_last_month=15000000,
        dependents_count=None,
        summary="HTTP for Humans",
        has_repo_url=1,
        payload_truncated=0,
    )
    assert pkg.id is not None
    assert pkg_repo.get_by_name("pypi", "requests") == pkg

    # Upsert maintainers & dependencies
    pkg_repo.set_maintainers(pkg.id, "pypi", ["kennethreitz", "nateprewitt"])
    assert set(pkg_repo.get_maintainers(pkg.id)) == {"kennethreitz", "nateprewitt"}

    pkg_repo.set_dependencies(pkg.id, ["urllib3", "certifi", "idna"])
    assert set(pkg_repo.get_dependencies(pkg.id)) == {"urllib3", "certifi", "idna"}

    # 7. Registry Cache
    cache_repo = RegistryCacheRepository(engine)
    cached = cache_repo.upsert(
        ecosystem="pypi",
        normalized_name="requests",
        resolution="resolves",
        package_id=pkg.id,
        http_status=200,
        fetched_at="2026-10-23T00:00:00Z",
        expires_at="2026-10-24T00:00:00Z",
    )
    assert cached.resolution == "resolves"
    assert cache_repo.get("pypi", "requests", now_iso="2026-10-23T12:00:00Z") is not None
    assert cache_repo.get("pypi", "requests", now_iso="2026-10-25T00:00:00Z") is None

    # 8. Check Requests, Verdicts, Feedback
    chk_repo = CheckRequestsRepository(engine)
    chk = chk_repo.create(
        source="cli",
        raw_identifier="Requests",
        ecosystem="pypi",
        normalized_name="requests",
        status="ok",
        latency_ms=120,
        from_cache=0,
    )
    assert chk.id is not None

    verdict_repo = VerdictsRepository(engine)
    verdict = verdict_repo.create(
        check_request_id=chk.id,
        ecosystem="pypi",
        normalized_name="requests",
        resolution="resolves",
        tier="LOW",
        category="NO_ANOMALY_SIGNALS",
        score=0.1,
        missing_fraction=0.0,
        model_version_id=m_v1.id,
        fusion_config_id=active_fc.id,
        package_id=pkg.id,
        watchlisted=0,
        evidence_json='[{"code":"REGISTRY_RESOLVES","message":"OK"}]',
        explanation="Package resolves normally",
    )
    assert verdict.id is not None
    assert verdict_repo.get_by_id(verdict.id) == verdict

    fb_repo = FeedbackRepository(engine)
    fb = fb_repo.create(
        verdict_id=verdict.id,
        action="installed",
        source="cli",
        note="Installed successfully",
    )
    assert fb.id is not None
    assert len(fb_repo.get_by_verdict_id(verdict.id)) == 1

    # 9. Probe Runs and Observations
    pr_repo = ProbeRunsRepository(engine)
    pr = pr_repo.create(
        llm_source_id=src.id,
        ecosystem="pypi",
        prompts_file="prompts_pypi.jsonl",
        prompts_sha256="d" * 64,
        temperature=0.7,
        status="running",
    )
    assert pr.id is not None

    obs_repo = ProbeObservationsRepository(engine)
    obs = obs_repo.create(
        probe_run_id=pr.id,
        prompt_id="prompt-1",
        prompt_category="web",
        response_sha256="e" * 64,
        raw_identifier="fast-date-utils",
        normalized_name="fast-date-utils",
        ecosystem="pypi",
        resolution_at_probe="not_found",
        observed_at="2026-10-23T01:00:00Z",
    )
    assert obs.id is not None

    pr_repo.update_progress(
        pr.id,
        attempted=1,
        succeeded=1,
        status="completed",
        finished_at="2026-10-23T01:05:00Z",
    )

    # 10. Watchlist and Alerts
    watch_repo = WatchlistRepository(engine)
    w_entry = watch_repo.upsert_watching(
        ecosystem="pypi",
        normalized_name="fast-date-utils",
        observed_at="2026-10-23T01:00:00Z",
        run_count=2,
        source_llm_count=1,
    )
    assert w_entry.status == "watching"

    alert = watch_repo.create_alert(
        watchlist_id=w_entry.id,
        verdict_id=verdict.id,
        created_at="2026-10-23T02:00:00Z",
    )
    assert alert.watchlist_id == w_entry.id


def test_activation_helpers(tmp_path: Path) -> None:
    """Verifies atomic model and fusion activation (P1-T4)."""
    db_file = tmp_path / "activation.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    snap_repo = DatasetSnapshotsRepository(engine)
    snap = snap_repo.create("snap-1", 10, "f" * 64, 42, "{}")

    model_repo = ModelVersionsRepository(engine)
    m1 = model_repo.create(
        model_type="A",
        version="v1",
        variant="A0",
        ecosystems_json='["pypi"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="dir1",
        artifact_sha256="1" * 64,
        feature_spec_sha256="1" * 64,
        seed=42,
        metrics_json="{}",
    )
    m2 = model_repo.create(
        model_type="A",
        version="v2",
        variant="A1",
        ecosystems_json='["pypi"]',
        dataset_snapshot_id=snap.id,
        artifact_dir="dir2",
        artifact_sha256="2" * 64,
        feature_spec_sha256="2" * 64,
        seed=42,
        metrics_json="{}",
    )

    # Initially none active
    assert model_repo.get_active("A") is None

    # Activate m1
    activate_model(engine, "A", m1.id)
    active = model_repo.get_active("A")
    assert active is not None and active.id == m1.id and active.is_active == 1

    # Activate m2 -> m1 deactivated, m2 active atomically
    activate_model(engine, "A", m2.id)
    active2 = model_repo.get_active("A")
    assert active2 is not None and active2.id == m2.id
    m1_updated = model_repo.get_by_id(m1.id)
    assert m1_updated is not None and m1_updated.is_active == 0

    # Fusion activation
    fusion_repo = FusionConfigsRepository(engine)
    fc2 = fusion_repo.create(
        version=2,
        a_review=0.45,
        a_high=0.75,
        b_review=0.90,
        b_high=0.95,
        max_missing_fraction=0.4,
        origin="manual",
    )
    assert fc2.is_active == 0

    activate_fusion(engine, fc2.id)
    active_fc = fusion_repo.get_active()
    assert active_fc is not None and active_fc.id == fc2.id
    fc1 = fusion_repo.get_by_version(1)
    assert fc1 is not None and fc1.is_active == 0


def test_query_helpers(tmp_path: Path) -> None:
    """Verifies query helpers for BACKEND_SCHEMA §9.1–§9.7 (P1-T5)."""
    db_file = tmp_path / "queries.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    # §9.4 Active artefacts helper
    assert get_active_model_id(engine, "A") is None
    assert get_active_fusion_config_id(engine) == 1

    # §9.1 Watchlist promotion query
    llm_repo = LLMSourcesRepository(engine)
    s1 = llm_repo.create("llm-1", "open_source", "m1")
    s2 = llm_repo.create("llm-2", "commercial", "m2")

    pr_repo = ProbeRunsRepository(engine)
    r1 = pr_repo.create(s1.id, "pypi", "p.jsonl", "0" * 64, 0.7, status="completed")
    r2 = pr_repo.create(s2.id, "pypi", "p.jsonl", "0" * 64, 0.7, status="completed")

    obs_repo = ProbeObservationsRepository(engine)
    # pkg1: not_found in 2 distinct runs
    obs_repo.create(
        r1.id, "p1", "web", "1" * 64, "pkg1", "pkg1", "pypi", "not_found", "2026-10-23T01:00:00Z"
    )
    obs_repo.create(
        r2.id, "p2", "web", "2" * 64, "pkg1", "pkg1", "pypi", "not_found", "2026-10-23T02:00:00Z"
    )
    # pkg2: not_found in only 1 run
    obs_repo.create(
        r1.id, "p3", "web", "3" * 64, "pkg2", "pkg2", "pypi", "not_found", "2026-10-23T01:00:00Z"
    )

    candidates = find_watchlist_promotion_candidates(engine, k=2)
    assert len(candidates) == 1
    assert candidates[0]["normalized_name"] == "pkg1"
    assert candidates[0]["run_count"] == 2
    assert candidates[0]["source_llm_count"] == 2

    # §9.2 Recheck candidates
    watch_repo = WatchlistRepository(engine)
    w1 = watch_repo.upsert_watching("pypi", "pkg1", "2026-10-23T01:00:00Z", 2, 2)
    rechecks = get_recheck_candidates(engine)
    assert len(rechecks) == 1
    assert rechecks[0].id == w1.id

    # §9.3 Leakage check
    snap_repo = DatasetSnapshotsRepository(engine)
    snap = snap_repo.create("snap-leakage", 10, "9" * 64, 42, "{}")
    sample_repo = DatasetSamplesRepository(engine)

    # Valid non-leaking split
    sample_repo.create(snap.id, "A", "pypi", "foo-bar", "foobar", 1, "probe", "train")
    sample_repo.create(snap.id, "A", "pypi", "other", "other", 0, "n2_popular", "val")
    leakage = check_split_leakage(engine, snap.id)
    assert len(leakage) == 0

    # Introduce leakage: same group_key in test split
    sample_repo.create(snap.id, "A", "pypi", "foo_bar", "foobar", 1, "probe", "test")
    leakage2 = check_split_leakage(engine, snap.id)
    assert len(leakage2) == 1
    assert leakage2[0]["group_key"] == "foobar"

    # §9.5 Watchlist lookup in pipeline
    lookup = lookup_pipeline_watchlist(engine, "pypi", "pkg1")
    assert lookup is not None
    assert lookup.id == w1.id
    assert lookup.status == "watching"
    assert lookup_pipeline_watchlist(engine, "pypi", "non-existent") is None

    # §9.6 Maintainer history
    pkg_repo = PackagesRepository(engine)
    p1 = pkg_repo.upsert("pypi", "pkg-a", first_release_at="2020-01-01T00:00:00Z")
    p2 = pkg_repo.upsert("pypi", "pkg-b", first_release_at="2022-01-01T00:00:00Z")
    p3 = pkg_repo.upsert("pypi", "pkg-c", first_release_at="2024-01-01T00:00:00Z")

    # Maintainer 'alice' maintains p1 and p2; 'bob' maintains p1 and p3
    pkg_repo.set_maintainers(p1.id, "pypi", ["alice", "bob"])
    pkg_repo.set_maintainers(p2.id, "pypi", ["alice"])
    pkg_repo.set_maintainers(p3.id, "pypi", ["bob"])

    other_count, release_dates = get_maintainer_history(engine, p1.id)
    assert other_count == 2  # p2 and p3
    assert len(release_dates) == 2

    # §9.7 Cache read
    cache_repo = RegistryCacheRepository(engine)
    cache_repo.upsert(
        "pypi", "pkg-a", "resolves", p1.id, 200, "2026-10-23T00:00:00Z", "2026-10-24T00:00:00Z"
    )
    hit = read_registry_cache(engine, "pypi", "pkg-a", now_iso="2026-10-23T12:00:00Z")
    assert hit is not None and hit.resolution == "resolves"
    miss = read_registry_cache(engine, "pypi", "pkg-a", now_iso="2026-10-25T00:00:00Z")
    assert miss is None



