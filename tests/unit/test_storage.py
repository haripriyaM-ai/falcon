"""Tests for Falcon storage, migrations, and database schema constraints."""
import sqlite3
from pathlib import Path

import pytest

from falcon.storage.db import get_engine, run_migrations


def test_migrations_apply_and_idempotent(tmp_path: Path) -> None:
    """Verifies migrations apply once and second run is a no-op."""
    db_file = tmp_path / "test.db"
    engine = get_engine(db_file)

    # First migration run: 001, 002, 003, 004, and 005 should apply
    applied_count = run_migrations(engine)
    assert applied_count == 5

    # Second migration run should be a no-op
    applied_second = run_migrations(engine)
    assert applied_second == 0

    # Verify seed defaults: exactly one active fusion_configs row and zero model_versions
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM fusion_configs WHERE is_active = 1")
        row = cursor.fetchone()
        assert row is not None and row[0] == 1

        cursor.execute("SELECT COUNT(*) FROM fusion_configs")
        row = cursor.fetchone()
        assert row is not None and row[0] == 1

        cursor.execute("SELECT COUNT(*) FROM model_versions")
        row = cursor.fetchone()
        assert row is not None and row[0] == 0


def test_json_self_check_failure(tmp_path: Path) -> None:
    """Verifies that engine startup checks SQLite JSON functions."""
    db_file = tmp_path / "json_fail.db"
    engine = get_engine(db_file)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        res = cursor.execute("SELECT json_valid('{}')").fetchone()
        assert res is not None and res[0] == 1


def test_check_constraints_verdict_pairings(tmp_path: Path) -> None:
    """Verifies all 7 valid verdict category/tier pairings and that invalid ones are rejected."""
    db_file = tmp_path / "checks.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    valid_cases = [
        # (category, tier, resolution, score, model_type)
        ("INSUFFICIENT_EVIDENCE", "REVIEW", "unavailable", None, None),
        ("LIKELY_HALLUCINATED", "HIGH", "not_found", 0.9, "A"),
        ("POSSIBLY_HALLUCINATED", "REVIEW", "not_found", 0.6, "A"),
        ("NOT_FOUND_LOW_SIGNAL", "LOW", "not_found", 0.3, "A"),
        ("ANOMALOUS_RESOLVING_PACKAGE", "HIGH", "resolves", 0.99, "B"),
        ("SUSPICIOUS_RESOLVING_PACKAGE", "REVIEW", "resolves", 0.96, "B"),
        ("NO_ANOMALY_SIGNALS", "LOW", "resolves", 0.4, "B"),
    ]

    with engine.connect() as conn:
        cursor = conn.connection.cursor()

        # Seed snapshot and model versions A and B
        cursor.execute(
            """INSERT INTO dataset_snapshots
               (id, name, created_at, row_count, sha256, split_seed, config_json)
               VALUES (1, 'snap-1', '2026-10-23T00:00:00Z', 10,
                       '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                       42, '{}')"""
        )
        cursor.execute(
            """INSERT INTO model_versions
               (id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json, created_at)
               VALUES
               (1, 'A', 'v1', 'A0', '["pypi"]', 1, 'models/a/v1',
                '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                42, '{}', '2026-10-23T00:00:00Z'),
               (2, 'B', 'v1', 'iforest', '["pypi"]', 1, 'models/b/v1',
                '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                42, '{}', '2026-10-23T00:00:00Z')"""
        )
        conn.commit()

        # Insert 7 valid cases
        for idx, (cat, tier, res, score, m_type) in enumerate(valid_cases, start=1):
            cursor.execute(
                """INSERT INTO check_requests
                   (id, created_at, source, raw_identifier, ecosystem, normalized_name, status)
                   VALUES (?, '2026-10-23T00:00:00Z', 'cli', 'pkg', 'pypi', 'pkg', 'ok')""",
                (idx,),
            )
            model_vid = 1 if m_type == "A" else (2 if m_type == "B" else None)
            cursor.execute(
                """INSERT INTO verdicts
                   (id, check_request_id, ecosystem, normalized_name, resolution, tier, category,
                    score, model_version_id, fusion_config_id, evidence_json,
                    explanation, created_at)
                   VALUES (?, ?, 'pypi', 'pkg', ?, ?, ?, ?, ?, 1, '[]',
                           'explanation', '2026-10-23T00:00:00Z')""",
                (idx, idx, res, tier, cat, score, model_vid),
            )
        conn.commit()

        # Test invalid tier for each category is rejected
        # AC-07.2: unavailable never yields HIGH
        invalid_cases = [
            ("INSUFFICIENT_EVIDENCE", "HIGH", "unavailable", None, None),
            ("LIKELY_HALLUCINATED", "LOW", "not_found", 0.9, 1),
            ("POSSIBLY_HALLUCINATED", "HIGH", "not_found", 0.6, 1),
            ("NOT_FOUND_LOW_SIGNAL", "HIGH", "not_found", 0.3, 1),
            ("ANOMALOUS_RESOLVING_PACKAGE", "LOW", "resolves", 0.99, 2),
            ("SUSPICIOUS_RESOLVING_PACKAGE", "HIGH", "resolves", 0.96, 2),
            ("NO_ANOMALY_SIGNALS", "HIGH", "resolves", 0.4, 2),
        ]

        for req_id, (cat, bad_tier, res, score, m_id) in enumerate(invalid_cases, start=100):
            cursor.execute(
                """INSERT INTO check_requests
                   (id, created_at, source, raw_identifier, ecosystem, normalized_name, status)
                   VALUES (?, '2026-10-23T00:00:00Z', 'cli', 'pkg', 'pypi', 'pkg', 'ok')""",
                (req_id,),
            )
            with pytest.raises(sqlite3.IntegrityError):
                cursor.execute(
                    """INSERT INTO verdicts
                       (check_request_id, ecosystem, normalized_name, resolution, tier, category,
                        score, model_version_id, fusion_config_id, evidence_json,
                        explanation, created_at)
                       VALUES (?, 'pypi', 'pkg', ?, ?, ?, ?, ?, 1, '[]',
                               'explanation', '2026-10-23T00:00:00Z')""",
                    (req_id, res, bad_tier, cat, score, m_id),
                )


def test_registry_cache_rejects_unavailable(tmp_path: Path) -> None:
    """Verifies AC-04.3: registry_cache rejects resolution='unavailable'."""
    db_file = tmp_path / "cache.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        with pytest.raises(sqlite3.IntegrityError):
            cursor.execute(
                """INSERT INTO registry_cache
                   (ecosystem, normalized_name, resolution, http_status, fetched_at, expires_at)
                   VALUES ('pypi', 'some-pkg', 'unavailable', 500,
                           '2026-10-23T00:00:00Z', '2026-10-23T01:00:00Z')"""
            )


def test_single_active_model_and_fusion_constraint(tmp_path: Path) -> None:
    """Verifies AC-13.2: at most one active model per type and one active fusion config."""
    db_file = tmp_path / "active_constraints.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()

        # Seed snapshot
        cursor.execute(
            """INSERT INTO dataset_snapshots
               (id, name, created_at, row_count, sha256, split_seed, config_json)
               VALUES (1, 'snap-1', '2026-10-23T00:00:00Z', 10,
                       '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                       42, '{}')"""
        )

        # First active model A
        cursor.execute(
            """INSERT INTO model_versions
               (id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                is_active, created_at, activated_at)
               VALUES
               (1, 'A', 'v1', 'A0', '["pypi"]', 1, 'models/a/v1',
                '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                42, '{}', 1, '2026-10-23T00:00:00Z', '2026-10-23T00:00:00Z')"""
        )
        conn.commit()

        # Second active model of type 'A' must be rejected (AC-13.2)
        with pytest.raises(sqlite3.IntegrityError):
            cursor.execute(
                """INSERT INTO model_versions
                   (id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                    artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                    is_active, created_at, activated_at)
                   VALUES
                   (2, 'A', 'v2', 'A1', '["pypi"]', 1, 'models/a/v2',
                    '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                    '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                    42, '{}', 1, '2026-10-23T00:00:00Z', '2026-10-23T00:00:00Z')"""
            )

        # 002 already seeded active fusion_config id=1. Second active fusion_config must be rejected
        with pytest.raises(sqlite3.IntegrityError):
            cursor.execute(
                """INSERT INTO fusion_configs
                   (id, version, a_review, a_high, b_review, b_high, max_missing_fraction,
                    origin, is_active, created_at)
                   VALUES (2, 2, 0.4, 0.7, 0.9, 0.98, 0.5, 'manual', 1, '2026-10-23T00:00:00Z')"""
            )


def test_dataset_samples_label_source_mismatch(tmp_path: Path) -> None:
    """Verifies dataset_samples CHECK: label=1 exactly matches positive source_kind."""
    db_file = tmp_path / "samples.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """INSERT INTO dataset_snapshots
               (id, name, created_at, row_count, sha256, split_seed, config_json)
               VALUES (1, 'snap-1', '2026-10-23T00:00:00Z', 10,
                       '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
                       42, '{}')"""
        )

        # Mismatch 1: label 1 with negative source_kind 'n2_popular'
        with pytest.raises(sqlite3.IntegrityError):
            cursor.execute(
                """INSERT INTO dataset_samples
                   (snapshot_id, role, ecosystem, normalized_name, group_key,
                    label, source_kind, split, collected_at)
                   VALUES (1, 'A', 'pypi', 'popular-pkg', 'popularpkg',
                           1, 'n2_popular', 'train', '2026-10-23T00:00:00Z')"""
            )

        # Mismatch 2: label 0 with positive source_kind 'probe'
        with pytest.raises(sqlite3.IntegrityError):
            cursor.execute(
                """INSERT INTO dataset_samples
                   (snapshot_id, role, ecosystem, normalized_name, group_key,
                    label, source_kind, split, collected_at)
                   VALUES (1, 'A', 'pypi', 'probe-pkg', 'probepkg',
                           0, 'probe', 'train', '2026-10-23T00:00:00Z')"""
            )


def test_cascade_delete_check_request_removes_verdict_and_feedback(tmp_path: Path) -> None:
    """Verifies deleting a check_requests row cascades to verdicts and feedback."""
    db_file = tmp_path / "cascade.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """INSERT INTO check_requests
               (id, created_at, source, raw_identifier, ecosystem, normalized_name, status)
               VALUES (1, '2026-10-23T00:00:00Z', 'cli', 'bad-pkg', 'pypi', 'bad-pkg', 'ok')"""
        )
        cursor.execute(
            """INSERT INTO verdicts
               (id, check_request_id, ecosystem, normalized_name, resolution, tier, category,
                fusion_config_id, evidence_json, explanation, created_at)
               VALUES (1, 1, 'pypi', 'bad-pkg', 'unavailable', 'REVIEW', 'INSUFFICIENT_EVIDENCE',
                       1, '[]', 'explanation', '2026-10-23T00:00:00Z')"""
        )
        cursor.execute(
            """INSERT INTO feedback
               (id, verdict_id, action, source, created_at)
               VALUES (1, 1, 'cancelled', 'cli', '2026-10-23T00:00:00Z')"""
        )
        conn.commit()

        # Delete check_request
        cursor.execute("DELETE FROM check_requests WHERE id = 1")
        conn.commit()

        cursor.execute("SELECT COUNT(*) FROM verdicts WHERE id = 1")
        row = cursor.fetchone()
        assert row is not None and row[0] == 0

        cursor.execute("SELECT COUNT(*) FROM feedback WHERE id = 1")
        row = cursor.fetchone()
        assert row is not None and row[0] == 0


def test_unique_watchlist_alerts_watchlist_id(tmp_path: Path) -> None:
    """Verifies unique watchlist_alerts.watchlist_id constraint."""
    db_file = tmp_path / "alerts.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """INSERT INTO watchlist
               (id, ecosystem, normalized_name, status, first_seen_at, last_seen_at,
                run_count, source_llm_count)
               VALUES (1, 'pypi', 'hallucinated-lib', 'watching',
                       '2026-10-23T00:00:00Z', '2026-10-23T00:00:00Z', 2, 1)"""
        )
        cursor.execute(
            """INSERT INTO check_requests
               (id, created_at, source, raw_identifier, ecosystem, normalized_name, status)
               VALUES (1, '2026-10-23T00:00:00Z', 'monitor', 'hallucinated-lib',
                       'pypi', 'hallucinated-lib', 'ok')"""
        )
        cursor.execute(
            """INSERT INTO verdicts
               (id, check_request_id, ecosystem, normalized_name, resolution, tier, category,
                fusion_config_id, evidence_json, explanation, created_at)
               VALUES (1, 1, 'pypi', 'hallucinated-lib', 'unavailable', 'REVIEW',
                       'INSUFFICIENT_EVIDENCE', 1, '[]', 'explanation', '2026-10-23T00:00:00Z')"""
        )
        cursor.execute(
            """INSERT INTO watchlist_alerts (id, watchlist_id, verdict_id, created_at)
               VALUES (1, 1, 1, '2026-10-23T00:00:00Z')"""
        )
        conn.commit()

        with pytest.raises(sqlite3.IntegrityError):
            cursor.execute(
                """INSERT INTO watchlist_alerts (id, watchlist_id, verdict_id, created_at)
                   VALUES (2, 1, 1, '2026-10-23T00:00:00Z')"""
            )


def test_probe_runs_max_tokens_check_constraint(tmp_path: Path) -> None:
    """Migration 005 adds max_tokens column enforcing NULL or > 0."""
    db_file = tmp_path / "max_tokens.db"
    engine = get_engine(db_file)
    run_migrations(engine)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        with pytest.raises(sqlite3.IntegrityError):
            cursor.execute(
                """INSERT INTO probe_runs
                   (llm_source_id, ecosystem, prompts_file, prompts_sha256, temperature,
                    status, started_at, max_tokens)
                   VALUES (1, 'pypi', 'prompts.jsonl', ?, 0.7, 'running',
                           '2026-12-10T00:00:00Z', 0)""",
                ("a" * 64,),
            )
