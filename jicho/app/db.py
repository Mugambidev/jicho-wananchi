"""
Database schema and engine.

Uses SQLAlchemy Core so the same code runs on SQLite (single instance, zero setup)
and PostgreSQL (multiple web instances / managed database).
"""
from __future__ import annotations

import logging
from functools import lru_cache

from sqlalchemy import (
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    func,
    inspect,
    text,
)
from sqlalchemy.engine import Engine

from .config import get_settings

log = logging.getLogger(__name__)
metadata = MetaData()


def _timestamps():
    return [
        Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
        Column("updated_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    ]


def _summary_columns():
    """Fields shared by every item the AI summariser processes."""
    return [
        Column("summary_en", Text),
        Column("summary_sw", Text),
        Column("summary_model", String(64)),
        Column("summarised_at", DateTime(timezone=True)),
        Column("summary_attempts", Integer, nullable=False, server_default="0"),
        Column("summary_error", Text),
    ]


bills = Table(
    "bills", metadata,
    Column("id", String(64), primary_key=True),
    Column("title", Text, nullable=False),
    Column("status", String(32), nullable=False),
    Column("sponsor", Text),
    Column("date_tabled", String(10)),
    Column("date_passed", String(10)),
    Column("source_url", Text),
    Column("document_url", Text),  # official PDF; what the summariser reads when no raw_text
    Column("house", String(32)),
    Column("raw_text", Text),
    Column("content_hash", String(64)),
    Column("origin", String(16), nullable=False, server_default="scraped"),
    Column("sector", String(32)),
    Column("who_affected", Text),
    Column("key_facts", Text),  # JSON array of strings
    Column("vote_ayes", Integer, nullable=False, server_default="0"),
    Column("vote_nays", Integer, nullable=False, server_default="0"),
    Column("vote_absent", Integer, nullable=False, server_default="0"),
    *_summary_columns(),
    *_timestamps(),
)
Index("ix_bills_status", bills.c.status)
Index("ix_bills_sector", bills.c.sector)
Index("ix_bills_updated_at", bills.c.updated_at)

gazette_notices = Table(
    "gazette_notices", metadata,
    Column("id", String(64), primary_key=True),
    Column("title", Text, nullable=False),
    Column("notice_type", String(48)),
    Column("date_published", String(10)),
    Column("source_url", Text),
    Column("raw_text", Text),
    Column("content_hash", String(64)),
    Column("origin", String(16), nullable=False, server_default="scraped"),
    *_summary_columns(),
    *_timestamps(),
)
Index("ix_gazette_date", gazette_notices.c.date_published)

executive_actions = Table(
    "executive_actions", metadata,
    Column("id", String(64), primary_key=True),
    Column("title", Text, nullable=False),
    Column("action_type", String(48)),
    Column("date_issued", String(10)),
    Column("source_url", Text),
    Column("raw_text", Text),
    Column("content_hash", String(64)),
    Column("origin", String(16), nullable=False, server_default="scraped"),
    *_summary_columns(),
    *_timestamps(),
)
Index("ix_exec_date", executive_actions.c.date_issued)

mp_records = Table(
    "mp_records", metadata,
    Column("mp_id", String(64), primary_key=True),
    Column("name", Text, nullable=False),
    Column("constituency", Text),
    Column("party", String(64)),
    Column("role", Text),
    Column("attendance_pct", Float, nullable=False, server_default="0"),
    Column("bills_sponsored", Integer, nullable=False, server_default="0"),
    Column("motions_moved", Integer, nullable=False, server_default="0"),
    Column("questions_asked", Integer, nullable=False, server_default="0"),
    Column("votes_participated", Integer, nullable=False, server_default="0"),
    Column("votes_total", Integer, nullable=False, server_default="0"),
    *_timestamps(),
)
Index("ix_mps_name", mp_records.c.name)

scrape_log = Table(
    "scrape_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("source", String(48), nullable=False),
    Column("status", String(16), nullable=False),
    Column("items_found", Integer, nullable=False, server_default="0"),
    Column("items_new", Integer, nullable=False, server_default="0"),
    Column("items_updated", Integer, nullable=False, server_default="0"),
    Column("error", Text),
    Column("ran_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)
Index("ix_scrape_log_source_ran", scrape_log.c.source, scrape_log.c.ran_at)

# Cross-instance mutex so only one pipeline runs at a time, even with many web replicas.
job_locks = Table(
    "job_locks", metadata,
    Column("name", String(64), primary_key=True),
    Column("holder", String(128), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
)

ITEM_TABLES = {
    "bills": bills,
    "gazette": gazette_notices,
    "executive": executive_actions,
}


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    if settings.is_sqlite:
        engine = create_engine(
            settings.database_url,
            connect_args={"check_same_thread": False, "timeout": 30},
            pool_pre_ping=True,
        )

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")      # concurrent readers during writes
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()
    else:
        engine = create_engine(
            settings.database_url,
            pool_size=5, max_overflow=10, pool_pre_ping=True, pool_recycle=1800,
        )
    return engine


def init_db() -> None:
    """Create tables, then add any columns missing from databases made by older versions."""
    engine = get_engine()
    metadata.create_all(engine)
    _add_missing_columns(engine)
    log.info("Database ready (%s)", engine.dialect.name)


def _add_missing_columns(engine: Engine) -> None:
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in metadata.sorted_tables:
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                col_type = col.type.compile(dialect=engine.dialect)
                default = ""
                if col.server_default is not None and isinstance(col.server_default.arg, str):
                    default = f" DEFAULT '{col.server_default.arg}'"
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {col_type}{default}'))
                log.info("Migrated: added %s.%s", table.name, col.name)


def ping() -> bool:
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    return True
