"""
Bills before Parliament.

Sources and what we take from each:

- parliament.go.ke — the bills page lists each published bill with a link to its
  official PDF. This is the primary source; the PDF is what the AI summariser reads.
- new.kenyalaw.org/bills/ — a clean listing with publication date and house
  (National Assembly / Senate). Kenya Law's robots.txt sets `ai-input=no`, so we use
  it ONLY as metadata (date, house, link); none of its content is sent to an AI model.

Bill status is not published on either listing, so scraped bills are marked
'published' (printed and gazetted) rather than guessing a reading stage.
"""
from __future__ import annotations

import logging
import re

from bs4 import BeautifulSoup

from .. import repository as repo
from ..config import get_settings
from .base import (
    ScrapeError,
    ScrapeStats,
    absolute_url,
    bill_key,
    bill_number,
    clean_text,
    detect_sector,
    extract_date,
    fetch_html,
    make_id,
    tidy_title,
)

log = logging.getLogger(__name__)

SOURCE = "national_assembly"
PARLIAMENT_URL = "https://www.parliament.go.ke/the-national-assembly/house-business/bills"
KENYA_LAW_URL = "https://new.kenyalaw.org/bills/"

_HOUSE_FROM_AKN = {"na": "National Assembly", "senate": "Senate"}
_SMALL = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with"}


def _bill_title(raw: str) -> str:
    """'THE X (AMENDMENT) BILL,2026 (NATIONAL ASSEMBLY BILLS NO. 9)' → 'The X (Amendment) Bill, 2026'."""
    t = re.sub(r"\((?:national assembly|senate) bills? no\.?\s*\d+\)", "", raw, flags=re.I)
    t = re.sub(r",\s*(\d{4})", r", \1", clean_text(t)).strip(" ,")
    t = re.sub(r"(\w)\(", r"\1 (", t)  # 'LAWS(AMENDMENT)' → 'LAWS (AMENDMENT)'
    t = tidy_title(t)
    # Parliament sometimes types titles in sentence case ('The state corporation (amendment) bill').
    t = re.sub(r"(?<![\w'’])([a-z])(\w*)", lambda m: m.group(0) if m.group(0) in _SMALL
               else m.group(1).upper() + m.group(2), t)
    return re.sub(r"\(No\.(\d)", r"(No. \1", t)


def parse_parliament(soup: BeautifulSoup, base_url: str, limit: int) -> list[dict]:
    """Bills with an official PDF from the National Assembly bills page."""
    out: list[dict] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=True):
        href = absolute_url(link["href"], base_url)
        raw_title = clean_text(link.get_text())
        if not href.lower().endswith(".pdf") or not re.search(r"\bbill\b", raw_title, re.I):
            continue
        key = bill_key(raw_title)
        if not key or key in seen:
            continue
        seen.add(key)
        title = _bill_title(raw_title)
        out.append({
            "id": make_id("bill", key),
            "key": key,
            "title": title,
            "status": "published",
            "house": "National Assembly",
            "sponsor": bill_number(raw_title),
            "date_tabled": extract_date(raw_title),
            "source_url": href,
            "document_url": href,
            "raw_text": None,
            "sector": detect_sector(title),
            "origin": "scraped",
        })
        if len(out) >= limit:
            break
    return out


def parse_kenya_law(soup: BeautifulSoup, base_url: str, limit: int) -> list[dict]:
    """Title, date and house from the Kenya Law bills table (metadata only)."""
    out: list[dict] = []
    for row in soup.select("tr.document-row"):
        link = row.find("a", href=re.compile(r"/akn/ke/bill/"))
        if not link:
            continue
        title = clean_text(link.get_text())
        m = re.search(r"/akn/ke/bill/([a-z-]+)/(\d{4}-\d{2}-\d{2})/", link["href"])
        date_cell = row.select_one(".cell-date")
        out.append({
            "key": bill_key(title),
            "title": title,
            "house": _HOUSE_FROM_AKN.get(m.group(1), m.group(1).title()) if m else None,
            "date": (m.group(2) if m else None) or extract_date(date_cell.get_text() if date_cell else ""),
            "url": absolute_url(link["href"], base_url),
        })
        if len(out) >= limit:
            break
    return out


def merge(parliament: list[dict], kenya_law: list[dict]) -> list[dict]:
    """
    Parliament bills enriched with Kenya Law dates/house, plus bills only Kenya Law lists
    (mostly Senate bills). Kenya-Law-only bills carry no text or PDF, so the summariser
    never sends their content to an AI model.
    """
    by_key = {k["key"]: k for k in kenya_law}
    merged = []
    for bill in parliament:
        meta = by_key.pop(bill["key"], None)
        if meta:
            bill["date_tabled"] = bill["date_tabled"] or meta["date"]
            bill["house"] = meta["house"] or bill["house"]
            bill["title"] = meta["title"]  # Kenya Law's casing is cleaner
        merged.append(bill)
    for meta in by_key.values():
        merged.append({
            "id": make_id("bill", meta["key"]),
            "key": meta["key"],
            "title": meta["title"],
            "status": "published",
            "house": meta["house"],
            "sponsor": None,
            "date_tabled": meta["date"],
            "source_url": meta["url"],
            "document_url": None,
            "raw_text": None,
            "sector": detect_sector(meta["title"]),
            "origin": "scraped",
        })
    return merged


def scrape() -> ScrapeStats:
    stats = ScrapeStats(SOURCE)
    limit = get_settings().scraper_max_items_per_source

    parliament: list[dict] = []
    kenya_law: list[dict] = []
    try:
        parliament = parse_parliament(fetch_html(PARLIAMENT_URL), PARLIAMENT_URL, limit)
    except ScrapeError as exc:
        stats.errors.append(f"parliament: {exc}")
        log.warning("Parliament bills page failed: %s", exc)
    try:
        kenya_law = parse_kenya_law(fetch_html(KENYA_LAW_URL), KENYA_LAW_URL, limit)
    except ScrapeError as exc:
        stats.errors.append(f"kenya_law: {exc}")
        log.warning("Kenya Law bills listing failed: %s", exc)

    for bill in merge(parliament, kenya_law):
        bill.pop("key", None)
        stats.record(repo.upsert_item("bills", bill))
    return stats
