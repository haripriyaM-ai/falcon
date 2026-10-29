"""Watchlist promotion, dismissal, and status reporting (TRD §10, APP_FLOW F8.1, F8.3, P5-T5)."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import Engine

from falcon.storage.queries import find_watchlist_promotion_candidates
from falcon.storage.repositories import WatchlistRepository

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WatchlistCounts:
    """Summary counts of watchlist entries by status."""

    watching: int = 0
    registered: int = 0
    dismissed: int = 0
    total: int = 0


@dataclass(frozen=True)
class WatchlistAlertItem:
    """An alert entry for a watchlist package that registered."""

    alert_id: int
    watchlist_id: int
    ecosystem: str
    normalized_name: str
    registered_at: str | None
    tier: str
    category: str
    explanation: str
    created_at: str


@dataclass(frozen=True)
class ConfiguredSourceSummary:
    """Summary of a configured LLM source."""

    name: str
    kind: str
    model_id: str
    base_url: str | None
    provider: str | None


@dataclass(frozen=True)
class LastRunSummary:
    """Summary of the most recent probe run for a source/ecosystem pair."""

    source_name: str
    ecosystem: str
    status: str
    prompts_attempted: int
    prompts_succeeded: int
    started_at: str
    finished_at: str | None
    error_message: str | None = None
    model_id_used: str | None = None


@dataclass(frozen=True)
class WatchlistStatusReport:
    """Comprehensive status report for the monitoring subsystem."""

    last_runs: list[LastRunSummary]
    counts: WatchlistCounts
    alerts: list[WatchlistAlertItem]
    sources: list[ConfiguredSourceSummary] = field(default_factory=list)


def promote_to_watchlist(engine: Engine, k: int = 2) -> int:
    """Promote recurring non-resolving names to the watchlist (BACKEND_SCHEMA §9.1, APP_FLOW F8.1).

    An identifier enters watchlist (status='watching') when not_found in >= K
    distinct probe runs. Only promotes if latest observation across all runs is
    not_found, and name is not already registered or dismissed.

    Returns the count of newly created watchlist entries.
    """
    candidates = find_watchlist_promotion_candidates(engine, k=k)
    new_count = 0
    repo = WatchlistRepository(engine)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        for cand in candidates:
            eco = cand["ecosystem"]
            name = cand["normalized_name"]
            existing = repo.get_by_name(eco, name)

            if existing is None:
                cursor.execute(
                    """INSERT INTO watchlist
                       (ecosystem, normalized_name, status, first_seen_at, last_seen_at,
                        run_count, source_llm_count)
                       VALUES (?, ?, 'watching', ?, ?, ?, ?)""",
                    (
                        eco,
                        name,
                        cand["first_seen_at"],
                        cand["last_seen_at"],
                        cand["run_count"],
                        cand["source_llm_count"],
                    ),
                )
                new_count += 1
                logger.info(
                    "Promoted %s (%s) to watchlist (run_count=%d)",
                    name,
                    eco,
                    cand["run_count"],
                )
            elif existing.status == "watching":
                cursor.execute(
                    """UPDATE watchlist SET
                         last_seen_at = ?,
                         run_count = ?,
                         source_llm_count = ?
                       WHERE id = ?""",
                    (
                        cand["last_seen_at"],
                        cand["run_count"],
                        cand["source_llm_count"],
                        existing.id,
                    ),
                )
            # If status is registered or dismissed, do nothing (terminal states)
        conn.connection.commit()

    return new_count


def dismiss_watchlist_item(engine: Engine, watchlist_id: int) -> bool:
    """Dismiss a watchlist item by ID.

    Per A39 and APP_FLOW F8.3:
    Dismissal is only permitted when the item's status is 'watching'.
    Returns True if dismissed, False if not found or status was not 'watching'.
    """
    repo = WatchlistRepository(engine)
    existing = repo.get_by_id(watchlist_id)
    if existing is None or existing.status != "watching":
        return False

    repo.set_dismissed(watchlist_id)
    return True


def get_watchlist_status(engine: Engine) -> WatchlistStatusReport:
    """Gather monitoring status report (APP_FLOW F8.3)."""
    with engine.connect() as conn:
        cursor = conn.connection.cursor()

        # 1. Last runs per source and ecosystem
        cursor.execute(
            """SELECT s.name, r.ecosystem, r.status, r.prompts_attempted,
                      r.prompts_succeeded, r.started_at, r.finished_at, r.error_message,
                      r.model_id_used
               FROM probe_runs r
               JOIN llm_sources s ON s.id = r.llm_source_id
               WHERE r.id IN (
                   SELECT MAX(id) FROM probe_runs GROUP BY llm_source_id, ecosystem
               )
               ORDER BY s.name ASC, r.ecosystem ASC"""
        )
        last_runs = [
            LastRunSummary(
                source_name=row[0],
                ecosystem=row[1],
                status=row[2],
                prompts_attempted=row[3],
                prompts_succeeded=row[4],
                started_at=row[5],
                finished_at=row[6],
                error_message=row[7],
                model_id_used=row[8],
            )
            for row in cursor.fetchall()
        ]

        # 2. Configured sources
        cursor.execute(
            """SELECT name, kind, model_id, base_url, provider
               FROM llm_sources
               ORDER BY id ASC"""
        )
        sources = [
            ConfiguredSourceSummary(
                name=row[0],
                kind=row[1],
                model_id=row[2],
                base_url=row[3],
                provider=row[4],
            )
            for row in cursor.fetchall()
        ]

        # 3. Counts per status
        cursor.execute(
            """SELECT status, COUNT(*) FROM watchlist GROUP BY status"""
        )
        status_map: dict[str, int] = {r[0]: r[1] for r in cursor.fetchall()}
        watching_cnt = status_map.get("watching", 0)
        registered_cnt = status_map.get("registered", 0)
        dismissed_cnt = status_map.get("dismissed", 0)
        counts = WatchlistCounts(
            watching=watching_cnt,
            registered=registered_cnt,
            dismissed=dismissed_cnt,
            total=watching_cnt + registered_cnt + dismissed_cnt,
        )

        # 4. Alerts
        cursor.execute(
            """SELECT a.id, a.watchlist_id, w.ecosystem, w.normalized_name,
                      w.registered_at, v.tier, v.category, v.explanation, a.created_at
               FROM watchlist_alerts a
               JOIN watchlist w ON w.id = a.watchlist_id
               JOIN verdicts v ON v.id = a.verdict_id
               ORDER BY a.created_at DESC"""
        )
        alerts = [
            WatchlistAlertItem(
                alert_id=row[0],
                watchlist_id=row[1],
                ecosystem=row[2],
                normalized_name=row[3],
                registered_at=row[4],
                tier=row[5],
                category=row[6],
                explanation=row[7],
                created_at=row[8],
            )
            for row in cursor.fetchall()
        ]

    return WatchlistStatusReport(
        last_runs=last_runs, counts=counts, alerts=alerts, sources=sources
    )
