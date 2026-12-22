"""
Kenya Gazette notices.

Kenya Law (new.kenyalaw.org) hosts the Gazette, but its robots.txt disallows automated
access to /gazettes/ and to gazette documents, and sets `ai-input=no`. We honour that:
the scraper checks robots.txt first and, when the source is off-limits, records the run
as 'skipped' (not an error) so the dashboard keeps showing the curated notices.

GAZETTE_SOURCE_URL can point at another listing that permits scraping; links on it to
gazette/legal-notice pages are collected as notices.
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
    clean_text,
    extract_date,
    fetch_html,
    get_policy,
    make_id,
)

log = logging.getLogger(__name__)

SOURCE = "kenya_gazette"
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
    settings = get_settings()
    url = settings.gazette_source_url
    if not url:
        stats.skipped = "no gazette source configured"
        return stats
    if not get_policy().allowed(url):
        stats.skipped = f"{url} disallows automated access (robots.txt); showing curated notices"
        log.info("Gazette: %s", stats.skipped)
        return stats
    try:
        items = parse_notices(fetch_html(url), url, settings.scraper_max_items_per_source)
    except ScrapeError as exc:
        stats.errors.append(str(exc))
        log.warning("Gazette source failed: %s", exc)
        return stats
    for item in items:
        stats.record(repo.upsert_item("gazette", item))
    return stats
