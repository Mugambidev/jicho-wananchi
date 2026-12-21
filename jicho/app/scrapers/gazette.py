"""Kenya Gazette notices (via Kenya Law)."""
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
    extract_date,
    fetch_html,
    make_id,
)

log = logging.getLogger(__name__)

SOURCE = "kenya_gazette"
URL = "https://www.kenyalaw.org/kl/index.php?id=6035"
GAZETTE_HREF = re.compile(r"gazette|legal.?notice", re.I)


def parse_notices(soup: BeautifulSoup, base_url: str, limit: int) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=GAZETTE_HREF):
        title = clean_text(link.get_text())
        if len(title) < 10 or title.lower() in seen:
            continue
        seen.add(title.lower())
        out.append({
            "id": make_id("gazette", title),
            "title": title,
            "notice_type": "legal_notice" if "legal" in title.lower() else "gazette",
            "date_published": extract_date(title),
            "source_url": absolute_url(link["href"], base_url),
            "raw_text": None,
            "origin": "scraped",
        })
        if len(out) >= limit:
            break
    return out


def scrape() -> ScrapeStats:
    stats = ScrapeStats(SOURCE)
    try:
        items = parse_notices(fetch_html(URL), URL, get_settings().scraper_max_items_per_source)
    except ScrapeError as exc:
        stats.errors.append(str(exc))
        log.warning("Gazette source failed: %s", exc)
        return stats
    for item in items:
        stats.record(repo.upsert_item("gazette", item))
    return stats
