"""Query helpers for common database patterns in BACKEND_SCHEMA §9.1–§9.7."""
from __future__ import annotations

from typing import Any

from sqlalchemy import Engine

from falcon.storage.models import RegistryCacheRow, WatchlistLookupRow, WatchlistRow


def find_watchlist_promotion_candidates(engine: Engine, k: int = 2) -> list[dict[str, Any]]:
    """Query candidates for watchlist promotion (BACKEND_SCHEMA §9.1, APP_FLOW F8 step 8).

    Promote only if:
    - distinct probe runs >= k
    - latest observation is not_found
    - no watchlist row with status 'dismissed' or 'registered' exists
    """
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        # Query distinct runs with not_found >= k
        query = """
        SELECT o.ecosystem, o.normalized_name,
               COUNT(DISTINCT o.probe_run_id)    AS run_count,
               COUNT(DISTINCT r.llm_source_id)   AS source_llm_count,
               MIN(o.observed_at)                AS first_seen_at,
               MAX(o.observed_at)                AS last_seen_at
        FROM probe_observations o
        JOIN probe_runs r ON r.id = o.probe_run_id
        WHERE o.resolution_at_probe = 'not_found'
        GROUP BY o.ecosystem, o.normalized_name
        HAVING COUNT(DISTINCT o.probe_run_id) >= ?
        """
        cursor.execute(query, (k,))
        rows = cursor.fetchall()

        candidates: list[dict[str, Any]] = []
        for row in rows:
            eco, name, run_cnt, src_llm_cnt, first_seen, last_seen = row

            # Check latest observation resolution across all runs for this candidate
            cursor.execute(
                """SELECT resolution_at_probe FROM probe_observations
                   WHERE ecosystem = ? AND normalized_name = ?
                   ORDER BY observed_at DESC, id DESC LIMIT 1""",
                (eco, name),
            )
            latest_res = cursor.fetchone()
            if not latest_res or latest_res[0] != "not_found":
                continue

            # Check if name already in registered or dismissed status in watchlist
            cursor.execute(
                "SELECT status FROM watchlist WHERE ecosystem = ? AND normalized_name = ?",
                (eco, name),
            )
            w_row = cursor.fetchone()
            if w_row and w_row[0] in ("registered", "dismissed"):
                continue

            candidates.append({
                "ecosystem": eco,
                "normalized_name": name,
                "run_count": run_cnt,
                "source_llm_count": src_llm_cnt,
                "first_seen_at": first_seen,
                "last_seen_at": last_seen,
            })
        return candidates


def get_recheck_candidates(engine: Engine) -> list[WatchlistRow]:
    """Query watchlist rows eligible for rechecking (BACKEND_SCHEMA §9.2, APP_FLOW F8 recheck)."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """SELECT w.id, w.ecosystem, w.normalized_name, w.status, w.first_seen_at,
                      w.last_seen_at, w.run_count, w.source_llm_count, w.last_checked_at,
                      w.registered_at, w.dismissed_at
               FROM watchlist w
               LEFT JOIN watchlist_alerts a ON a.watchlist_id = w.id
               WHERE w.status = 'watching'
                  OR (w.status = 'registered' AND a.id IS NULL)
               ORDER BY w.id ASC"""
        )
        return [WatchlistRow(*r) for r in cursor.fetchall()]


def check_split_leakage(engine: Engine, snapshot_id: int) -> list[dict[str, Any]]:
    """Check dataset snapshot for split leakage (BACKEND_SCHEMA §9.3, AC-13.1).

    Must return zero rows for a valid split.
    """
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """SELECT ecosystem, group_key, COUNT(DISTINCT split) AS n_splits
               FROM dataset_samples
               WHERE snapshot_id = ? AND role = 'A' AND split IN ('train','val','test')
               GROUP BY ecosystem, group_key
               HAVING COUNT(DISTINCT split) > 1""",
            (snapshot_id,),
        )
        return [{"ecosystem": r[0], "group_key": r[1], "n_splits": r[2]} for r in cursor.fetchall()]


def get_active_model_id(engine: Engine, model_type: str) -> int | None:
    """Query the active model_version ID for the given model_type (BACKEND_SCHEMA §9.4)."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            "SELECT id FROM model_versions WHERE model_type = ? AND is_active = 1",
            (model_type,),
        )
        row = cursor.fetchone()
        return row[0] if row else None


def get_active_fusion_config_id(engine: Engine) -> int | None:
    """Query the active fusion_config ID (BACKEND_SCHEMA §9.4)."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute("SELECT id FROM fusion_configs WHERE is_active = 1")
        row = cursor.fetchone()
        return row[0] if row else None


def lookup_pipeline_watchlist(
    engine: Engine, ecosystem: str, normalized_name: str
) -> WatchlistLookupRow | None:
    """Lookup watchlist status for pipeline check (BACKEND_SCHEMA §9.5, TRD §6.5 step 3)."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """SELECT id, status, run_count, source_llm_count, registered_at
               FROM watchlist
               WHERE ecosystem = ? AND normalized_name = ?
                 AND status IN ('watching','registered')""",
            (ecosystem, normalized_name),
        )
        row = cursor.fetchone()
        return WatchlistLookupRow(*row) if row else None


def get_maintainer_history(engine: Engine, package_id: int) -> tuple[int, list[str]]:
    """Query maintainer history for Model B features (BACKEND_SCHEMA §9.6).

    Returns (maintainer_other_package_count, list of first_release_at dates).
    """
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """SELECT DISTINCT p2.id, p2.first_release_at
               FROM package_maintainers pm
               JOIN package_maintainers pm2
                 ON pm2.maintainer_id = pm.maintainer_id AND pm2.package_id <> pm.package_id
               JOIN packages p2 ON p2.id = pm2.package_id
               WHERE pm.package_id = ?""",
            (package_id,),
        )
        rows = cursor.fetchall()
        other_package_count = len(rows)
        dates = [r[1] for r in rows if r[1] is not None]
        return other_package_count, dates


def read_registry_cache(
    engine: Engine, ecosystem: str, normalized_name: str, now_iso: str
) -> RegistryCacheRow | None:
    """Read registry cache item if not expired (BACKEND_SCHEMA §9.7)."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            """SELECT ecosystem, normalized_name, resolution, package_id,
                      http_status, fetched_at, expires_at
               FROM registry_cache
               WHERE ecosystem = ? AND normalized_name = ? AND expires_at > ?""",
            (ecosystem, normalized_name, now_iso),
        )
        row = cursor.fetchone()
        return RegistryCacheRow(*row) if row else None
