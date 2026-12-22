"""
Data access. All SQL lives here; routes and jobs never touch tables directly.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import socket
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import String, Table, and_, cast, delete, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError

from .db import (
    ITEM_TABLES,
    bills,
    executive_actions,
    gazette_notices,
    get_engine,
    job_locks,
    mp_records,
    scrape_log,
)

log = logging.getLogger(__name__)

ItemKind = Literal["bills", "gazette", "executive"]
UpsertResult = Literal["new", "updated", "unchanged"]

# Fields a scraper/seed may set; everything else (summaries, votes) is owned elsewhere.
_WRITABLE = {
    "bills": ("title", "status", "sponsor", "date_tabled", "date_passed", "source_url",
              "document_url", "house", "raw_text", "sector", "origin"),
    "gazette": ("title", "notice_type", "date_published", "source_url", "raw_text", "origin"),
    "executive": ("title", "action_type", "date_issued", "source_url", "raw_text", "origin"),
}
# Fields whose change means the AI summary is stale.
_SUMMARY_INPUTS = ("title", "raw_text", "document_url")


def _now() -> datetime:
    return datetime.now(UTC)


def content_hash(item: dict, fields: Iterable[str]) -> str:
    blob = json.dumps({f: item.get(f) for f in fields}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def _row(r) -> dict[str, Any]:
    d = dict(r._mapping)
    for k, v in d.items():
        if isinstance(v, datetime):
            d[k] = v.isoformat()
    return d


# ── Generic item upsert ────────────────────────────────────────────────────────

def _drop_rekeyed(conn, table: Table, new_id: str, values: dict) -> None:
    """
    Remove older scraped rows for the same source page stored under a previous id scheme
    (e.g. State House items were keyed by headline before they were keyed by URL slug).
    """
    if values.get("origin") != "scraped" or not values.get("source_url"):
        return
    res = conn.execute(delete(table).where(and_(
        table.c.source_url == values["source_url"], table.c.id != new_id,
        table.c.origin == "scraped")))
    if res.rowcount:
        log.info("Replaced %d re-keyed %s row(s) for %s", res.rowcount, table.name, values["source_url"])


def _existing_cols(table: Table) -> list:
    names = ("content_hash", "origin", *_SUMMARY_INPUTS)
    return [table.c[n] for n in names if n in table.c]


def upsert_item(kind: ItemKind, item: dict) -> UpsertResult:
    """
    Insert or update one bill / gazette notice / executive action.

    - Returns whether the row was new, updated or unchanged (so run stats are honest).
    - Status/metadata changes update the row without discarding the AI summary.
    - Title or text changes clear the summary so the summariser redoes it.
    - Curated rows are never overwritten by scraped rows with the same id.
    """
    table: Table = ITEM_TABLES[kind]
    fields = _WRITABLE[kind]
    values = {f: item.get(f) for f in fields if f in item}
    values.setdefault("origin", "scraped")
    new_hash = content_hash(values, fields)
    summary_hash = content_hash(values, _SUMMARY_INPUTS)

    with get_engine().begin() as conn:
        existing = conn.execute(
            select(*_existing_cols(table)).where(table.c.id == item["id"])
        ).first()

        if existing is None:
            try:
                with conn.begin_nested():  # savepoint: a failed insert must not abort the txn
                    conn.execute(insert(table).values(id=item["id"], content_hash=new_hash, **values))
                _drop_rekeyed(conn, table, item["id"], values)
                return "new"
            except IntegrityError:  # raced with another writer; treat as an update
                existing = conn.execute(
                    select(*_existing_cols(table)).where(table.c.id == item["id"])
                ).first()

        if existing.content_hash == new_hash:
            return "unchanged"
        if existing.origin == "curated" and values["origin"] != "curated":
            return "unchanged"

        changes = {**values, "content_hash": new_hash, "updated_at": _now()}
        old_summary_hash = content_hash(
            {f: existing._mapping.get(f) for f in _SUMMARY_INPUTS}, _SUMMARY_INPUTS
        )
        if old_summary_hash != summary_hash:
            changes.update(summary_en=None, summary_sw=None, summarised_at=None,
                           summary_attempts=0, summary_error=None)
            if kind == "bills":
                changes.update(who_affected=None, key_facts=None)
        conn.execute(update(table).where(table.c.id == item["id"]).values(**changes))
        return "updated"


def ids_with_text(kind: ItemKind, ids: list[str]) -> set[str]:
    """Which of these ids are already stored with body text (so we needn't re-fetch them)."""
    if not ids:
        return set()
    table = ITEM_TABLES[kind]
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(table.c.id).where(and_(table.c.id.in_(ids), table.c.raw_text.is_not(None)))
        ).all()
    return {r.id for r in rows}


def get_item(kind: ItemKind, item_id: str) -> dict | None:
    table = ITEM_TABLES[kind]
    with get_engine().connect() as conn:
        r = conn.execute(select(table).where(table.c.id == item_id)).first()
    return _row(r) if r else None


def count_items(kind: ItemKind) -> int:
    table = ITEM_TABLES[kind]
    with get_engine().connect() as conn:
        return conn.execute(select(func.count()).select_from(table)).scalar_one()


# ── Summaries ──────────────────────────────────────────────────────────────────

def items_needing_summary(kind: ItemKind, max_attempts: int, limit: int = 500) -> list[dict]:
    table = ITEM_TABLES[kind]
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(table)
            .where(and_(table.c.summary_en.is_(None), table.c.summary_attempts < max_attempts))
            .order_by(table.c.updated_at.desc())
            .limit(limit)
        ).all()
    return [_row(r) for r in rows]


def save_summary(kind: ItemKind, item_id: str, fields: dict, model: str) -> None:
    table = ITEM_TABLES[kind]
    allowed = {"summary_en", "summary_sw", "who_affected", "key_facts"}
    values = {k: v for k, v in fields.items() if k in allowed and k in table.c}
    with get_engine().begin() as conn:
        conn.execute(
            update(table).where(table.c.id == item_id).values(
                **values, summary_model=model, summarised_at=_now(), summary_error=None,
                summary_attempts=table.c.summary_attempts + 1,
            )
        )


def record_summary_failure(kind: ItemKind, item_id: str, error: str) -> None:
    table = ITEM_TABLES[kind]
    with get_engine().begin() as conn:
        conn.execute(
            update(table).where(table.c.id == item_id).values(
                summary_error=error[:2000], summary_attempts=table.c.summary_attempts + 1,
            )
        )


# ── Bills ──────────────────────────────────────────────────────────────────────

def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_bills(*, status: str | None = None, sector: str | None = None,
               q: str | None = None, limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    conds = []
    if status:
        conds.append(bills.c.status == status)
    if sector:
        conds.append(bills.c.sector == sector)
    if q:
        pattern = f"%{_escape_like(q.strip().lower())}%"
        conds.append(or_(
            func.lower(bills.c.title).like(pattern, escape="\\"),
            func.lower(bills.c.summary_en).like(pattern, escape="\\"),
            func.lower(bills.c.summary_sw).like(pattern, escape="\\"),
            func.lower(bills.c.raw_text).like(pattern, escape="\\"),
        ))
    where = and_(*conds) if conds else None

    base = select(bills)
    count_q = select(func.count()).select_from(bills)
    if where is not None:
        base = base.where(where)
        count_q = count_q.where(where)

    with get_engine().connect() as conn:
        total = conn.execute(count_q).scalar_one()
        rows = conn.execute(
            # Undated bills (published but not yet indexed with a date) sort by first-seen date.
            base.order_by(
                func.coalesce(bills.c.date_tabled,
                              func.substr(cast(bills.c.created_at, String), 1, 10)).desc(),
                bills.c.updated_at.desc())
            .limit(limit).offset(offset)
        ).all()
    return [_row(r) for r in rows], total


def get_bill(bill_id: str) -> dict | None:
    with get_engine().connect() as conn:
        r = conn.execute(select(bills).where(bills.c.id == bill_id)).first()
    return _row(r) if r else None


def count_bills_by_status() -> dict[str, int]:
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(bills.c.status, func.count().label("n")).group_by(bills.c.status)
        ).all()
    return {r.status: r.n for r in rows}


def count_bills_by_sector() -> dict[str, int]:
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(bills.c.sector, func.count().label("n")).group_by(bills.c.sector)
        ).all()
    return {(r.sector or "general"): r.n for r in rows}


# ── Gazette & executive ────────────────────────────────────────────────────────

def list_gazette(limit: int = 30, offset: int = 0) -> list[dict]:
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(gazette_notices)
            .order_by(gazette_notices.c.date_published.desc().nulls_last(),
                      gazette_notices.c.created_at.desc())
            .limit(limit).offset(offset)
        ).all()
    return [_row(r) for r in rows]


def list_executive(limit: int = 30, offset: int = 0) -> list[dict]:
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(executive_actions)
            .order_by(executive_actions.c.date_issued.desc().nulls_last(),
                      executive_actions.c.created_at.desc())
            .limit(limit).offset(offset)
        ).all()
    return [_row(r) for r in rows]


# ── MPs ────────────────────────────────────────────────────────────────────────

def list_mps(limit: int = 100, offset: int = 0) -> list[dict]:
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(mp_records).order_by(mp_records.c.name).limit(limit).offset(offset)
        ).all()
    return [_row(r) for r in rows]


# ── Scrape log ─────────────────────────────────────────────────────────────────

def log_run(source: str, status: str, *, found: int = 0, new: int = 0,
            updated: int = 0, error: str | None = None) -> None:
    with get_engine().begin() as conn:
        conn.execute(insert(scrape_log).values(
            source=source, status=status, items_found=found, items_new=new,
            items_updated=updated, error=(error or None) and error[:2000],
        ))


def last_runs() -> dict[str, dict]:
    latest = (
        select(scrape_log.c.source, func.max(scrape_log.c.id).label("max_id"))
        .group_by(scrape_log.c.source).subquery()
    )
    with get_engine().connect() as conn:
        rows = conn.execute(
            select(scrape_log).join(latest, scrape_log.c.id == latest.c.max_id)
        ).all()
    out = {}
    for r in rows:
        d = _row(r)
        out[d["source"]] = {
            "last_run": d["ran_at"], "status": d["status"],
            "items_found": d["items_found"], "items_new": d["items_new"],
            "items_updated": d["items_updated"], "error": d["error"],
        }
    return out


# ── Distributed job lock ───────────────────────────────────────────────────────

_HOLDER = f"{socket.gethostname()}:{os.getpid()}"


def acquire_lock(name: str, ttl: timedelta) -> bool:
    """Take a named lock unless another live holder has it. Safe across processes/hosts."""
    now = _now()
    with get_engine().begin() as conn:
        conn.execute(delete(job_locks).where(and_(job_locks.c.name == name,
                                                  job_locks.c.expires_at < now)))
        try:
            with conn.begin_nested():
                conn.execute(insert(job_locks).values(name=name, holder=_HOLDER, expires_at=now + ttl))
            return True
        except IntegrityError:
            return False


def release_lock(name: str) -> None:
    with get_engine().begin() as conn:
        conn.execute(delete(job_locks).where(and_(job_locks.c.name == name,
                                                  job_locks.c.holder == _HOLDER)))


def lock_held(name: str) -> bool:
    with get_engine().connect() as conn:
        r = conn.execute(select(job_locks.c.expires_at).where(job_locks.c.name == name)).first()
    if not r:
        return False
    expires = r.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    return expires > _now()
