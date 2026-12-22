"""
State House press releases → executive actions.

The news listing gives headlines and links; each new article page is then fetched once
for its body text and publication date (articles already stored with text are skipped,
so a nightly run only fetches what is new). Requests respect robots.txt and crawl delay.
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
    detect_action_type,
    extract_date,
    fetch_html,
    make_id,
    tidy_title,
)

log = logging.getLogger(__name__)

SOURCE = "state_house"
URL = "https://www.president.go.ke/news/"
# Article links look like https://www.president.go.ke/<slug>/ ; skip nav/category/tag pages.
ARTICLE_HREF = re.compile(r"president\.go\.ke/(?!category/|tag/|page/|news/?$|wp-)[a-z0-9-]{12,}/?$", re.I)
MIN_PARAGRAPH_CHARS = 40


def parse_actions(soup: BeautifulSoup, base_url: str, limit: int) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for link in soup.find_all("a", href=True):
        href = absolute_url(link["href"], base_url)
        if not ARTICLE_HREF.search(href):
            continue
        raw_title = clean_text(link.get_text())
        if len(raw_title) < 20 or href in seen:
            continue
        seen.add(href)
        title = tidy_title(raw_title)
        container = link.find_parent(["article", "li"]) or link.parent
        context = clean_text(container.get_text(" ")) if container else ""
        out.append({
            # Keyed on the URL slug, which is stable even if the headline is re-cased.
            "id": make_id("exec", href.rstrip("/").rsplit("/", 1)[-1]),
            "title": title,
            "action_type": detect_action_type(title),
            "date_issued": extract_date(context),
            "source_url": href,
            "raw_text": None,
            "origin": "scraped",
        })
        if len(out) >= limit:
            break
    return out


def parse_article(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    """Body text and publication date from an article page."""
    body = soup.select_one(".brxe-post-content, .entry-content, article") or soup.find("main") or soup
    paragraphs = [clean_text(p.get_text(" ")) for p in body.find_all("p")]
    text = "\n\n".join(p for p in paragraphs if len(p) >= MIN_PARAGRAPH_CHARS) or None

    date = None
    meta = soup.find("meta", attrs={"property": "article:published_time"})
    if meta and meta.get("content"):
        date = meta["content"][:10]
    if not date:
        meta_el = soup.select_one(".post-meta, .brxe-post-meta, time")
        date = extract_date(meta_el.get("datetime") or meta_el.get_text(" ")) if meta_el else None
    return text, date


def scrape() -> ScrapeStats:
    stats = ScrapeStats(SOURCE)
    try:
        items = parse_actions(fetch_html(URL), URL, get_settings().scraper_max_items_per_source)
    except ScrapeError as exc:
        stats.errors.append(str(exc))
        log.warning("State House source failed: %s", exc)
        return stats

    have_text = repo.ids_with_text("executive", [i["id"] for i in items])
    for item in items:
        if item["id"] in have_text:
            # Already stored with text: keep it (re-upserting without text would wipe it).
            stored = repo.get_item("executive", item["id"]) or {}
            item["raw_text"] = stored.get("raw_text")
            item["date_issued"] = stored.get("date_issued") or item["date_issued"]
        else:
            try:
                text, date = parse_article(fetch_html(item["source_url"]))
                item["raw_text"] = text
                item["date_issued"] = date or item["date_issued"]
            except ScrapeError as exc:
                log.info("Could not fetch article %s: %s", item["source_url"], exc)
        stats.record(repo.upsert_item("executive", item))
    return stats
