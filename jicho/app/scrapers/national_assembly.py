"""National Assembly bills (via Kenya Law, with parliament.go.ke as fallback)."""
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
    clean_text,
    detect_bill_status,
    detect_sector,
    extract_date,
    fetch_html,
    make_id,
)

log = logging.getLogger(__name__)

SOURCE = "national_assembly"
URLS = [
    "https://www.kenyalaw.org/kl/index.php?id=5049",
    "http://www.parliament.go.ke/the-national-assembly/house-business/bills",
]
BILL_TITLE = re.compile(r"\bbill\b|\bact\b", re.I)


def parse_bills(soup: BeautifulSoup, base_url: str, limit: int) -> list[dict]:
    """Pull bill entries out of a listing page. Pure function, easy to unit-test."""
    out: list[dict] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=True):
        title = clean_text(link.get_text())
        if len(title) < 12 or len(title) > 300 or not BILL_TITLE.search(title):
            continue
        key = title.lower()
        if key in seen:
            continue
        seen.add(key)
        # Use the enclosing row/list item as context for status and dates.
        container = link.find_parent(["tr", "li", "article", "div"]) or link.parent
        context = clean_text(container.get_text(" ")) if container else title
        out.append({
            "id": make_id("bill", title),
            "title": title,
            "status": detect_bill_status(context),
            "sponsor": None,
            "date_tabled": extract_date(context),
            "source_url": absolute_url(link["href"], base_url),
            "raw_text": context if len(context) > len(title) else None,
            "sector": detect_sector(title),
            "origin": "scraped",
        })
        if len(out) >= limit:
            break
    return out


def scrape() -> ScrapeStats:
    stats = ScrapeStats(SOURCE)
    limit = get_settings().scraper_max_items_per_source
    for url in URLS:
        try:
            items = parse_bills(fetch_html(url), url, limit)
        except ScrapeError as exc:
            stats.errors.append(str(exc))
            log.warning("Bills source failed: %s", exc)
            continue
        for item in items:
            stats.record(repo.upsert_item("bills", item))
        if items:
            break  # first source that yields data wins
    return stats
