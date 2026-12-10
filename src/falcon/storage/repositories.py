"""Repositories for Falcon storage tables.

Implements BACKEND_SCHEMA §2, §3, §4, §5 and IMPLEMENTATION_PLAN P1-T3, P1-T4.
All repositories return dataclasses, never ORM or database cursor objects.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import Engine

from falcon.domain.errors import InternalError
from falcon.storage.models import (
    CheckRequestRow,
    DatasetSampleRow,
    DatasetSnapshotRow,
    FeedbackRow,
    FusionConfigRow,
    LlmSourceRow,
    ModelVersionRow,
    PackageRow,
    ProbeObservationRow,
    ProbeRunRow,
    RegistryCacheRow,
    VerdictRow,
    WatchlistAlertRow,
    WatchlistRow,
)


def _now_utc() -> str:
    """Return formatted UTC timestamp YYYY-MM-DDTHH:MM:SSZ."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LLMSourcesRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        name: str,
        kind: str,
        model_id: str,
        provider: str | None = None,
        base_url: str | None = None,
        created_at: str | None = None,
    ) -> LlmSourceRow:
        created_at = created_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO llm_sources (name, kind, provider, model_id, base_url, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (name, kind, provider, model_id, base_url, created_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return LlmSourceRow(row_id, name, kind, provider, model_id, base_url, created_at)

    def get_by_name(self, name: str) -> LlmSourceRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, name, kind, provider, model_id, base_url, created_at
                   FROM llm_sources WHERE name = ?""",
                (name,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            return LlmSourceRow(*row)

    def list_all(self) -> list[LlmSourceRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, name, kind, provider, model_id, base_url, created_at
                   FROM llm_sources ORDER BY id ASC"""
            )
            return [LlmSourceRow(*r) for r in cursor.fetchall()]

    def update(
        self,
        name: str,
        *,
        kind: str | None = None,
        model_id: str | None = None,
        provider: str | None = None,
        base_url: str | None = None,
    ) -> bool:
        """Update an existing LLM source by name."""
        fields: list[str] = []
        values: list[str] = []
        if kind is not None:
            fields.append("kind = ?")
            values.append(kind)
        if model_id is not None:
            fields.append("model_id = ?")
            values.append(model_id)
        if provider is not None:
            fields.append("provider = ?")
            values.append(provider)
        if base_url is not None:
            fields.append("base_url = ?")
            values.append(base_url)

        if not fields:
            return False

        values.append(name)
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                f"UPDATE llm_sources SET {', '.join(fields)} WHERE name = ?",
                tuple(values),
            )
            updated = cursor.rowcount > 0
            conn.connection.commit()
            return updated

    def count_runs_for_source(self, source_id: int) -> int:
        """Count probe_runs recorded for this source ID."""
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                "SELECT COUNT(*) FROM probe_runs WHERE llm_source_id = ?",
                (source_id,),
            )
            row = cursor.fetchone()
            return int(row[0]) if row else 0


class DatasetSnapshotsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        name: str,
        row_count: int,
        sha256: str,
        split_seed: int,
        config_json: str,
        notes: str | None = None,
        created_at: str | None = None,
    ) -> DatasetSnapshotRow:
        created_at = created_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO dataset_snapshots
                   (name, created_at, row_count, sha256, split_seed, config_json, notes)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (name, created_at, row_count, sha256, split_seed, config_json, notes),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return DatasetSnapshotRow(
                row_id, name, created_at, row_count, sha256, split_seed, config_json, notes
            )

    def get_by_id(self, snapshot_id: int) -> DatasetSnapshotRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, name, created_at, row_count, sha256, split_seed, config_json, notes
                   FROM dataset_snapshots WHERE id = ?""",
                (snapshot_id,),
            )
            row = cursor.fetchone()
            return DatasetSnapshotRow(*row) if row else None

    def get_by_name(self, name: str) -> DatasetSnapshotRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, name, created_at, row_count, sha256, split_seed, config_json, notes
                   FROM dataset_snapshots WHERE name = ?""",
                (name,),
            )
            row = cursor.fetchone()
            return DatasetSnapshotRow(*row) if row else None


class DatasetSamplesRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        snapshot_id: int,
        role: str,
        ecosystem: str,
        normalized_name: str,
        group_key: str,
        label: int,
        source_kind: str,
        split: str,
        source_llm_id: int | None = None,
        collected_at: str | None = None,
    ) -> DatasetSampleRow:
        collected_at = collected_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO dataset_samples
                   (snapshot_id, role, ecosystem, normalized_name, group_key, label,
                    source_kind, source_llm_id, split, collected_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (snapshot_id, role, ecosystem, normalized_name, group_key, label,
                 source_kind, source_llm_id, split, collected_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return DatasetSampleRow(
                row_id, snapshot_id, role, ecosystem, normalized_name, group_key,
                label, source_kind, source_llm_id, split, collected_at
            )

    def get_by_snapshot(self, snapshot_id: int) -> list[DatasetSampleRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, snapshot_id, role, ecosystem, normalized_name, group_key,
                          label, source_kind, source_llm_id, split, collected_at
                   FROM dataset_samples WHERE snapshot_id = ? ORDER BY id ASC""",
                (snapshot_id,),
            )
            return [DatasetSampleRow(*r) for r in cursor.fetchall()]


class ModelVersionsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        model_type: str,
        version: str,
        variant: str,
        ecosystems_json: str,
        dataset_snapshot_id: int,
        artifact_dir: str,
        artifact_sha256: str,
        feature_spec_sha256: str,
        seed: int,
        metrics_json: str,
        is_active: int = 0,
        created_at: str | None = None,
        activated_at: str | None = None,
    ) -> ModelVersionRow:
        created_at = created_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO model_versions
                   (model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                    artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                    is_active, created_at, activated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                 artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                 is_active, created_at, activated_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return ModelVersionRow(
                row_id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                is_active, created_at, activated_at
            )

    def get_by_id(self, model_id: int) -> ModelVersionRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                          artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                          is_active, created_at, activated_at
                   FROM model_versions WHERE id = ?""",
                (model_id,),
            )
            row = cursor.fetchone()
            return ModelVersionRow(*row) if row else None

    def get_active(self, model_type: str) -> ModelVersionRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                          artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                          is_active, created_at, activated_at
                   FROM model_versions WHERE model_type = ? AND is_active = 1""",
                (model_type,),
            )
            row = cursor.fetchone()
            return ModelVersionRow(*row) if row else None

    def list_by_type(self, model_type: str) -> list[ModelVersionRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                          artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                          is_active, created_at, activated_at
                   FROM model_versions WHERE model_type = ? ORDER BY id ASC""",
                (model_type,),
            )
            return [ModelVersionRow(*r) for r in cursor.fetchall()]

    def list_all(self) -> list[ModelVersionRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, model_type, version, variant, ecosystems_json, dataset_snapshot_id,
                          artifact_dir, artifact_sha256, feature_spec_sha256, seed, metrics_json,
                          is_active, created_at, activated_at
                   FROM model_versions ORDER BY id ASC"""
            )
            return [ModelVersionRow(*r) for r in cursor.fetchall()]


class FusionConfigsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        version: int,
        a_review: float,
        a_high: float,
        b_review: float,
        b_high: float,
        max_missing_fraction: float,
        origin: str,
        derived_from_model_a_id: int | None = None,
        derived_from_model_b_id: int | None = None,
        notes: str | None = None,
        is_active: int = 0,
        created_at: str | None = None,
    ) -> FusionConfigRow:
        created_at = created_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO fusion_configs
                   (version, a_review, a_high, b_review, b_high, max_missing_fraction,
                    origin, derived_from_model_a_id, derived_from_model_b_id, notes,
                    is_active, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (version, a_review, a_high, b_review, b_high, max_missing_fraction,
                 origin, derived_from_model_a_id, derived_from_model_b_id, notes,
                 is_active, created_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return FusionConfigRow(
                row_id, version, a_review, a_high, b_review, b_high, max_missing_fraction,
                origin, derived_from_model_a_id, derived_from_model_b_id, notes,
                is_active, created_at
            )

    def get_by_id(self, config_id: int) -> FusionConfigRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, version, a_review, a_high, b_review, b_high, max_missing_fraction,
                          origin, derived_from_model_a_id, derived_from_model_b_id, notes,
                          is_active, created_at
                   FROM fusion_configs WHERE id = ?""",
                (config_id,),
            )
            row = cursor.fetchone()
            return FusionConfigRow(*row) if row else None

    def get_by_version(self, version: int) -> FusionConfigRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, version, a_review, a_high, b_review, b_high, max_missing_fraction,
                          origin, derived_from_model_a_id, derived_from_model_b_id, notes,
                          is_active, created_at
                   FROM fusion_configs WHERE version = ?""",
                (version,),
            )
            row = cursor.fetchone()
            return FusionConfigRow(*row) if row else None

    def get_active(self) -> FusionConfigRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, version, a_review, a_high, b_review, b_high, max_missing_fraction,
                          origin, derived_from_model_a_id, derived_from_model_b_id, notes,
                          is_active, created_at
                   FROM fusion_configs WHERE is_active = 1"""
            )
            row = cursor.fetchone()
            return FusionConfigRow(*row) if row else None

    def list_all(self) -> list[FusionConfigRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, version, a_review, a_high, b_review, b_high, max_missing_fraction,
                          origin, derived_from_model_a_id, derived_from_model_b_id, notes,
                          is_active, created_at
                   FROM fusion_configs ORDER BY version ASC"""
            )
            return [FusionConfigRow(*r) for r in cursor.fetchall()]


class PackagesRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def upsert(
        self,
        ecosystem: str,
        name: str,
        first_release_at: str | None = None,
        latest_release_at: str | None = None,
        release_count: int | None = None,
        downloads_last_month: int | None = None,
        dependents_count: int | None = None,
        summary: str | None = None,
        has_repo_url: int | None = None,
        payload_truncated: int = 0,
        fetched_at: str | None = None,
    ) -> PackageRow:
        fetched_at = fetched_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO packages
                   (ecosystem, name, first_release_at, latest_release_at, release_count,
                    downloads_last_month, dependents_count, summary, has_repo_url,
                    payload_truncated, fetched_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(ecosystem, name) DO UPDATE SET
                    first_release_at = excluded.first_release_at,
                    latest_release_at = excluded.latest_release_at,
                    release_count = excluded.release_count,
                    downloads_last_month = excluded.downloads_last_month,
                    dependents_count = excluded.dependents_count,
                    summary = excluded.summary,
                    has_repo_url = excluded.has_repo_url,
                    payload_truncated = excluded.payload_truncated,
                    fetched_at = excluded.fetched_at""",
                (ecosystem, name, first_release_at, latest_release_at, release_count,
                 downloads_last_month, dependents_count, summary, has_repo_url,
                 payload_truncated, fetched_at),
            )
            conn.connection.commit()
            return self.get_by_name(ecosystem, name)  # type: ignore[return-value]

    def get_by_name(self, ecosystem: str, name: str) -> PackageRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, ecosystem, name, first_release_at, latest_release_at,
                          release_count, downloads_last_month, dependents_count, summary,
                          has_repo_url, payload_truncated, fetched_at
                   FROM packages WHERE ecosystem = ? AND name = ?""",
                (ecosystem, name),
            )
            row = cursor.fetchone()
            return PackageRow(*row) if row else None

    def get_by_id(self, package_id: int) -> PackageRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, ecosystem, name, first_release_at, latest_release_at,
                          release_count, downloads_last_month, dependents_count, summary,
                          has_repo_url, payload_truncated, fetched_at
                   FROM packages WHERE id = ?""",
                (package_id,),
            )
            row = cursor.fetchone()
            return PackageRow(*row) if row else None

    def set_maintainers(self, package_id: int, ecosystem: str, handles: list[str]) -> None:
        """Replace maintainers for package in single transaction (BACKEND_SCHEMA §4.3)."""
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            # Delete existing links for this package
            cursor.execute("DELETE FROM package_maintainers WHERE package_id = ?", (package_id,))
            for handle in handles:
                cursor.execute(
                    """INSERT INTO maintainers (ecosystem, handle) VALUES (?, ?)
                       ON CONFLICT(ecosystem, handle) DO NOTHING""",
                    (ecosystem, handle.lower()),
                )
                cursor.execute(
                    "SELECT id FROM maintainers WHERE ecosystem = ? AND handle = ?",
                    (ecosystem, handle.lower()),
                )
                m_row = cursor.fetchone()
                assert m_row is not None
                m_id = m_row[0]
                cursor.execute(
                    "INSERT INTO package_maintainers (package_id, maintainer_id) VALUES (?, ?)",
                    (package_id, m_id),
                )
            conn.connection.commit()

    def get_maintainers(self, package_id: int) -> list[str]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT m.handle FROM maintainers m
                   JOIN package_maintainers pm ON pm.maintainer_id = m.id
                   WHERE pm.package_id = ?""",
                (package_id,),
            )
            return [r[0] for r in cursor.fetchall()]

    def set_dependencies(self, package_id: int, dependency_names: list[str]) -> None:
        """Replace dependencies for package in single transaction (BACKEND_SCHEMA §4.3)."""
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute("DELETE FROM package_dependencies WHERE package_id = ?", (package_id,))
            for dep in dependency_names:
                cursor.execute(
                    "INSERT INTO package_dependencies (package_id, dependency_name) VALUES (?, ?)",
                    (package_id, dep),
                )
            conn.connection.commit()

    def get_dependencies(self, package_id: int) -> list[str]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                "SELECT dependency_name FROM package_dependencies WHERE package_id = ?",
                (package_id,),
            )
            return [r[0] for r in cursor.fetchall()]


class RegistryCacheRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def get(
        self, ecosystem: str, normalized_name: str, now_iso: str | None = None
    ) -> RegistryCacheRow | None:
        now_str = now_iso or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT ecosystem, normalized_name, resolution, package_id,
                          http_status, fetched_at, expires_at
                   FROM registry_cache
                   WHERE ecosystem = ? AND normalized_name = ? AND expires_at > ?""",
                (ecosystem, normalized_name, now_str),
            )
            row = cursor.fetchone()
            return RegistryCacheRow(*row) if row else None

    def upsert(
        self,
        ecosystem: str,
        normalized_name: str,
        resolution: str,
        package_id: int | None,
        http_status: int,
        fetched_at: str,
        expires_at: str,
    ) -> RegistryCacheRow:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO registry_cache
                   (ecosystem, normalized_name, resolution, package_id,
                    http_status, fetched_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(ecosystem, normalized_name) DO UPDATE SET
                     resolution = excluded.resolution,
                     package_id = excluded.package_id,
                     http_status = excluded.http_status,
                     fetched_at = excluded.fetched_at,
                     expires_at = excluded.expires_at""",
                (ecosystem, normalized_name, resolution, package_id,
                 http_status, fetched_at, expires_at),
            )
            conn.connection.commit()
            return RegistryCacheRow(
                ecosystem, normalized_name, resolution, package_id,
                http_status, fetched_at, expires_at
            )


class CheckRequestsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        source: str,
        raw_identifier: str,
        ecosystem: str,
        status: str,
        batch_id: str | None = None,
        normalized_name: str | None = None,
        version_spec: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        latency_ms: int | None = None,
        from_cache: int | None = None,
        created_at: str | None = None,
    ) -> CheckRequestRow:
        created_at = created_at or _now_utc()
        truncated_raw = raw_identifier[:256]
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO check_requests
                   (created_at, source, batch_id, raw_identifier, ecosystem, normalized_name,
                    version_spec, status, error_code, error_message, latency_ms, from_cache)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (created_at, source, batch_id, truncated_raw, ecosystem, normalized_name,
                 version_spec, status, error_code, error_message, latency_ms, from_cache),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return CheckRequestRow(
                row_id, created_at, source, batch_id, truncated_raw, ecosystem,
                normalized_name, version_spec, status, error_code, error_message,
                latency_ms, from_cache
            )

    def get_by_id(self, check_id: int) -> CheckRequestRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, created_at, source, batch_id, raw_identifier, ecosystem,
                          normalized_name, version_spec, status, error_code, error_message,
                          latency_ms, from_cache
                   FROM check_requests WHERE id = ?""",
                (check_id,),
            )
            row = cursor.fetchone()
            return CheckRequestRow(*row) if row else None


class VerdictsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        check_request_id: int,
        ecosystem: str,
        normalized_name: str,
        resolution: str,
        tier: str,
        category: str,
        fusion_config_id: int,
        explanation: str,
        score: float | None = None,
        missing_fraction: float | None = None,
        model_version_id: int | None = None,
        package_id: int | None = None,
        watchlisted: int = 0,
        evidence_json: str = "[]",
        features_json: str | None = None,
        created_at: str | None = None,
    ) -> VerdictRow:
        created_at = created_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO verdicts
                   (check_request_id, ecosystem, normalized_name, resolution, tier, category,
                    score, missing_fraction, model_version_id, fusion_config_id, package_id,
                    watchlisted, evidence_json, features_json, explanation, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (check_request_id, ecosystem, normalized_name, resolution, tier, category,
                 score, missing_fraction, model_version_id, fusion_config_id, package_id,
                 watchlisted, evidence_json, features_json, explanation, created_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return VerdictRow(
                row_id, check_request_id, ecosystem, normalized_name, resolution, tier,
                category, score, missing_fraction, model_version_id, fusion_config_id,
                package_id, watchlisted, evidence_json, features_json, explanation, created_at
            )

    def get_by_id(self, verdict_id: int) -> VerdictRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, check_request_id, ecosystem, normalized_name, resolution,
                          tier, category, score, missing_fraction, model_version_id,
                          fusion_config_id, package_id, watchlisted, evidence_json,
                          features_json, explanation, created_at
                   FROM verdicts WHERE id = ?""",
                (verdict_id,),
            )
            row = cursor.fetchone()
            return VerdictRow(*row) if row else None

    def get_by_check_request_id(self, check_request_id: int) -> VerdictRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, check_request_id, ecosystem, normalized_name, resolution,
                          tier, category, score, missing_fraction, model_version_id,
                          fusion_config_id, package_id, watchlisted, evidence_json,
                          features_json, explanation, created_at
                   FROM verdicts WHERE check_request_id = ?""",
                (check_request_id,),
            )
            row = cursor.fetchone()
            return VerdictRow(*row) if row else None


class FeedbackRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        verdict_id: int,
        action: str,
        source: str,
        note: str | None = None,
        created_at: str | None = None,
    ) -> FeedbackRow:
        created_at = created_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO feedback (verdict_id, action, note, source, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (verdict_id, action, note, source, created_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return FeedbackRow(row_id, verdict_id, action, note, source, created_at)

    def get_by_verdict_id(self, verdict_id: int) -> list[FeedbackRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, verdict_id, action, note, source, created_at
                   FROM feedback WHERE verdict_id = ? ORDER BY id ASC""",
                (verdict_id,),
            )
            return [FeedbackRow(*r) for r in cursor.fetchall()]


class ProbeRunsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        llm_source_id: int,
        ecosystem: str,
        prompts_file: str,
        prompts_sha256: str,
        temperature: float,
        status: str = "running",
        started_at: str | None = None,
        finished_at: str | None = None,
        model_id_used: str | None = None,
        max_tokens: int | None = None,
    ) -> ProbeRunRow:
        started_at = started_at or _now_utc()
        if status != "running" and finished_at is None:
            finished_at = _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO probe_runs
                   (llm_source_id, ecosystem, prompts_file, prompts_sha256, temperature,
                    prompts_attempted, prompts_succeeded, status, started_at, finished_at,
                    model_id_used, max_tokens)
                   VALUES (?, ?, ?, ?, ?, 0, 0, ?, ?, ?, ?, ?)""",
                (llm_source_id, ecosystem, prompts_file, prompts_sha256, temperature,
                 status, started_at, finished_at, model_id_used, max_tokens),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return ProbeRunRow(
                row_id, llm_source_id, ecosystem, prompts_file, prompts_sha256,
                temperature, 0, 0, status, None, started_at, finished_at,
                model_id_used, max_tokens,
            )

    def update_progress(
        self,
        run_id: int,
        attempted: int,
        succeeded: int,
        status: str,
        finished_at: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """UPDATE probe_runs SET
                     prompts_attempted = ?,
                     prompts_succeeded = ?,
                     status = ?,
                     finished_at = ?,
                     error_message = ?
                   WHERE id = ?""",
                (attempted, succeeded, status, finished_at, error_message, run_id),
            )
            conn.connection.commit()

    def get_by_id(self, run_id: int) -> ProbeRunRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, llm_source_id, ecosystem, prompts_file, prompts_sha256,
                          temperature, prompts_attempted, prompts_succeeded, status,
                          error_message, started_at, finished_at, model_id_used, max_tokens
                   FROM probe_runs WHERE id = ?""",
                (run_id,),
            )
            row = cursor.fetchone()
            return ProbeRunRow(*row) if row else None


class ProbeObservationsRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create(
        self,
        probe_run_id: int,
        prompt_id: str,
        prompt_category: str | None,
        response_sha256: str,
        raw_identifier: str,
        normalized_name: str,
        ecosystem: str,
        resolution_at_probe: str,
        observed_at: str | None = None,
    ) -> ProbeObservationRow:
        observed_at = observed_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO probe_observations
                   (probe_run_id, prompt_id, prompt_category, response_sha256, raw_identifier,
                    normalized_name, ecosystem, resolution_at_probe, observed_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (probe_run_id, prompt_id, prompt_category, response_sha256, raw_identifier,
                 normalized_name, ecosystem, resolution_at_probe, observed_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return ProbeObservationRow(
                row_id, probe_run_id, prompt_id, prompt_category, response_sha256,
                raw_identifier, normalized_name, ecosystem, resolution_at_probe, observed_at
            )

    def get_by_run_id(self, probe_run_id: int) -> list[ProbeObservationRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, probe_run_id, prompt_id, prompt_category, response_sha256,
                          raw_identifier, normalized_name, ecosystem, resolution_at_probe,
                          observed_at
                   FROM probe_observations WHERE probe_run_id = ? ORDER BY id ASC""",
                (probe_run_id,),
            )
            return [ProbeObservationRow(*r) for r in cursor.fetchall()]


class WatchlistRepository:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def upsert_watching(
        self,
        ecosystem: str,
        normalized_name: str,
        observed_at: str,
        run_count: int,
        source_llm_count: int,
    ) -> WatchlistRow:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO watchlist
                   (ecosystem, normalized_name, status, first_seen_at, last_seen_at,
                    run_count, source_llm_count)
                   VALUES (?, ?, 'watching', ?, ?, ?, ?)
                   ON CONFLICT(ecosystem, normalized_name) DO UPDATE SET
                     last_seen_at = excluded.last_seen_at,
                     run_count = excluded.run_count,
                     source_llm_count = excluded.source_llm_count
                   WHERE status = 'watching'""",
                (ecosystem, normalized_name, observed_at, observed_at, run_count, source_llm_count),
            )
            conn.connection.commit()
            return self.get_by_name(ecosystem, normalized_name)  # type: ignore[return-value]

    def set_registered(self, watchlist_id: int, registered_at: str | None = None) -> None:
        reg_at = registered_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                "UPDATE watchlist SET status = 'registered', registered_at = ? WHERE id = ?",
                (reg_at, watchlist_id),
            )
            conn.connection.commit()

    def set_dismissed(self, watchlist_id: int, dismissed_at: str | None = None) -> None:
        dis_at = dismissed_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """UPDATE watchlist SET status = 'dismissed', dismissed_at = ?
                   WHERE id = ? AND status = 'watching'""",
                (dis_at, watchlist_id),
            )
            conn.connection.commit()

    def update_last_checked(self, watchlist_id: int, last_checked_at: str | None = None) -> None:
        chk_at = last_checked_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                "UPDATE watchlist SET last_checked_at = ? WHERE id = ?",
                (chk_at, watchlist_id),
            )
            conn.connection.commit()

    def get_by_id(self, watchlist_id: int) -> WatchlistRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, ecosystem, normalized_name, status, first_seen_at, last_seen_at,
                          run_count, source_llm_count, last_checked_at, registered_at, dismissed_at
                   FROM watchlist WHERE id = ?""",
                (watchlist_id,),
            )
            row = cursor.fetchone()
            return WatchlistRow(*row) if row else None

    def get_by_name(self, ecosystem: str, normalized_name: str) -> WatchlistRow | None:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, ecosystem, normalized_name, status, first_seen_at, last_seen_at,
                          run_count, source_llm_count, last_checked_at, registered_at, dismissed_at
                   FROM watchlist WHERE ecosystem = ? AND normalized_name = ?""",
                (ecosystem, normalized_name),
            )
            row = cursor.fetchone()
            return WatchlistRow(*row) if row else None

    def list_by_status(self, status: str) -> list[WatchlistRow]:
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """SELECT id, ecosystem, normalized_name, status, first_seen_at, last_seen_at,
                          run_count, source_llm_count, last_checked_at, registered_at, dismissed_at
                   FROM watchlist WHERE status = ? ORDER BY id ASC""",
                (status,),
            )
            return [WatchlistRow(*r) for r in cursor.fetchall()]

    def create_alert(
        self, watchlist_id: int, verdict_id: int, created_at: str | None = None
    ) -> WatchlistAlertRow:
        created_at = created_at or _now_utc()
        with self.engine.connect() as conn:
            cursor = conn.connection.cursor()
            cursor.execute(
                """INSERT INTO watchlist_alerts (watchlist_id, verdict_id, created_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT (watchlist_id) DO NOTHING""",
                (watchlist_id, verdict_id, created_at),
            )
            row_id = cursor.lastrowid
            conn.connection.commit()
            return WatchlistAlertRow(row_id, watchlist_id, verdict_id, created_at)


def activate_model(engine: Engine, model_type: str, model_id: int) -> None:
    """Activate a model version in a single atomic transaction (P1-T4, BACKEND_SCHEMA §2.4)."""
    now_iso = _now_utc()
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        # Check target exists and matches model_type
        cursor.execute(
            "SELECT id FROM model_versions WHERE id = ? AND model_type = ?",
            (model_id, model_type),
        )
        if cursor.fetchone() is None:
            raise InternalError(f"Model version {model_id} of type {model_type} not found")

        # Atomic deactivate then activate
        cursor.execute(
            "UPDATE model_versions SET is_active = 0 WHERE model_type = ?",
            (model_type,),
        )
        cursor.execute(
            "UPDATE model_versions SET is_active = 1, activated_at = ? WHERE id = ?",
            (now_iso, model_id),
        )
        conn.connection.commit()


def activate_fusion(engine: Engine, fusion_id: int) -> None:
    """Activate a fusion config in a single atomic transaction (P1-T4, BACKEND_SCHEMA §2.5)."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute("SELECT id FROM fusion_configs WHERE id = ?", (fusion_id,))
        if cursor.fetchone() is None:
            raise InternalError(f"Fusion config {fusion_id} not found")

        # Atomic deactivate then activate
        cursor.execute("UPDATE fusion_configs SET is_active = 0")
        cursor.execute("UPDATE fusion_configs SET is_active = 1 WHERE id = ?", (fusion_id,))
        conn.connection.commit()

