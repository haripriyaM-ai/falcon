"""Database engine factory, connection pragmas, self-check, and migration runner.

Implements BACKEND_SCHEMA §1.1 and TRD §6.6 (A2, A29, A37).
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text

from falcon.config import load_config
from falcon.domain.errors import InternalError

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def get_engine(db_path: Path | str | None = None) -> Engine:
    """Create a SQLAlchemy Engine with WAL mode, foreign keys, and busy timeout pragmas.

    Runs startup self-check verifying SQLite JSON functions are available (BACKEND_SCHEMA §1.1).
    """
    if db_path is None:
        cfg = load_config()
        db_path = cfg.db_path

    path_obj = Path(db_path)
    if str(path_obj) != ":memory:":
        path_obj.parent.mkdir(parents=True, exist_ok=True)
        url = f"sqlite:///{path_obj.resolve()}"
    else:
        url = "sqlite:///:memory:"

    engine = create_engine(url)

    @event.listens_for(engine, "connect")
    def set_sqlite_pragmas(dbapi_connection: Any, connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # WAL mode is not supported on in-memory SQLite
        if str(db_path) != ":memory:":
            cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()

    # Self-check at startup per BACKEND_SCHEMA §1.1
    with engine.connect() as conn:
        try:
            res = conn.execute(text("SELECT json_valid('{}')")).scalar()
            if res != 1:
                raise InternalError("SQLite JSON functions unavailable")
        except Exception as e:
            if isinstance(e, InternalError):
                raise
            raise InternalError(f"SQLite JSON functions unavailable: {e}") from e

    return engine


def run_migrations(engine: Engine, migrations_dir: Path | None = None) -> int:
    """Apply unapplied SQL migrations in numerical order (A29).

    Records applied migrations in the schema_version table.
    Returns the count of newly applied migrations.
    """
    mdir = migrations_dir or MIGRATIONS_DIR
    if not mdir.is_dir():
        raise InternalError(f"Migrations directory not found: {mdir}")

    # Discover and sort migration files matching NNN_*.sql
    sql_files = sorted(mdir.glob("*.sql"))
    pattern = re.compile(r"^(\d+)_")

    applied_count = 0

    with engine.connect() as conn:
        # Check if schema_version table exists
        cursor = conn.connection.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
        )
        has_schema_table = cursor.fetchone() is not None

        applied_versions: set[int] = set()
        if has_schema_table:
            cursor.execute("SELECT version FROM schema_version")
            applied_versions = {row[0] for row in cursor.fetchall()}

        for sql_file in sql_files:
            match = pattern.match(sql_file.name)
            if not match:
                continue
            version = int(match.group(1))
            if version in applied_versions:
                continue

            sql_content = sql_file.read_text(encoding="utf-8")
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

            # Execute migration script in transaction
            cursor.executescript(sql_content)
            cursor.execute(
                "INSERT INTO schema_version (version, name, applied_at) VALUES (?, ?, ?)",
                (version, sql_file.name, now_iso),
            )
            conn.connection.commit()
            applied_versions.add(version)
            applied_count += 1
            logger.info("Applied migration %s (version %d)", sql_file.name, version)

    return applied_count
