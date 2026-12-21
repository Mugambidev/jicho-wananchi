"""State House press releases → executive actions."""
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
    detect_action_type,
    extract_date,
    fetch_html,
    make_id,
)

log = logging.getLogger(__name__)

SOURCE = "state_house"
URL = "https://www.president.go.ke/news/"
# Article links look like https://www.president.go.ke/<slug>/ ; skip nav/category/tag pages.
ARTICLE_HREF = re.compile(r"president\.go\.ke/(?!category/|tag/|page/|news/?$|wp-)[a-z0-9-]{12,}/?$", re.I)


def parse_actions(soup: BeautifulSoup, base_url: str, limit: int) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=True):
        href = absolute_url(link["href"], base_url)
        if not ARTICLE_HREF.search(href):
            continue
        title = clean_text(link.get_text())
        if len(title) < 20 or title.lower() in seen:
            continue
        seen.add(title.lower())
        container = link.find_parent(["article", "li", "div"]) or link.parent
        context = clean_text(container.get_text(" ")) if container else title
        out.append({
            "id": make_id("exec", title),
            "title": title,
            "action_type": detect_action_type(title),
            "date_issued": extract_date(context),
            "source_url": href,
            "raw_text": context if len(context) > len(title) else None,
            "origin": "scraped",
        })
        if len(out) >= limit:
            break
    return out


def scrape() -> ScrapeStats:
    stats = ScrapeStats(SOURCE)
    try:
        items = parse_actions(fetch_html(URL), URL, get_settings().scraper_max_items_per_source)
    except ScrapeError as exc:
        stats.errors.append(str(exc))
        log.warning("State House source failed: %s", exc)
        return stats
    for item in items:
        stats.record(repo.upsert_item("executive", item))
    return stats
