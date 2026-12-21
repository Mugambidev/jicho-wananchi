"""Shared scraping utilities: HTTP with retries, text cleanup, stable ids, classifiers."""
from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from ..config import get_settings

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class ScrapeError(RuntimeError):
    pass


@dataclass
class ScrapeStats:
    source: str
    found: int = 0
    new: int = 0
    updated: int = 0
    errors: list[str] = field(default_factory=list)

    def record(self, result: str) -> None:
        self.found += 1
        if result == "new":
            self.new += 1
        elif result == "updated":
            self.updated += 1


def fetch_html(url: str, *, retries: int = 3, backoff: float = 2.0) -> BeautifulSoup:
    """GET a page and parse it. Retries transient failures with exponential backoff."""
    settings = get_settings()
    host = urlparse(url).hostname or ""
    verify = host not in settings.scraper_insecure_hosts
    if not verify:
        log.warning("TLS verification disabled for %s (listed in SCRAPER_INSECURE_HOSTS)", host)

    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            with httpx.Client(
                headers={"User-Agent": settings.scraper_user_agent,
                         "Accept-Language": "en-KE,en;q=0.9"},
                timeout=settings.scraper_timeout_seconds,
                follow_redirects=True,
                verify=verify,
            ) as client:
                r = client.get(url)
            if r.status_code in RETRY_STATUSES:
                raise ScrapeError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return BeautifulSoup(r.text, "lxml")
        except (httpx.TransportError, ScrapeError) as exc:
            last_exc = exc
            if attempt < retries:
                sleep_for = backoff ** attempt
                log.info("Retrying %s in %.0fs (attempt %d failed: %s)", url, sleep_for, attempt, exc)
                time.sleep(sleep_for)
        except httpx.HTTPStatusError as exc:  # 4xx: retrying won't help
            raise ScrapeError(f"{url}: HTTP {exc.response.status_code}") from exc
    raise ScrapeError(f"{url}: {last_exc}") from last_exc


def absolute_url(href: str | None, base: str) -> str:
    return urljoin(base, href) if href else base


def make_id(prefix: str, text: str) -> str:
    """Stable id from normalised text, namespaced so different sources never collide."""
    norm = re.sub(r"\s+", " ", text.lower()).strip()
    return f"{prefix}-{hashlib.sha256(norm.encode()).hexdigest()[:16]}"


def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


_DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(January|February|March|April|May|June|July|"
                r"August|September|October|November|December)[,]?\s+(\d{4})\b", re.I), "dmy"),
    (re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|"
                r"November|December)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", re.I), "mdy"),
]
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}


def extract_date(text: str) -> str | None:
    """Find the first date in free text and return it as YYYY-MM-DD, or None."""
    for pattern, kind in _DATE_PATTERNS:
        m = pattern.search(text or "")
        if not m:
            continue
        try:
            if kind == "ymd":
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            elif kind == "dmy":
                d, mo, y = int(m.group(1)), _MONTHS[m.group(2).lower()], int(m.group(3))
            else:
                mo, d, y = _MONTHS[m.group(1).lower()], int(m.group(2)), int(m.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31 and 1990 <= y <= 2100:
                return f"{y:04d}-{mo:02d}-{d:02d}"
        except (KeyError, ValueError):
            continue
    return None


_SECTOR_KEYWORDS = [
    ("economy", ["finance", "tax", "revenue", "budget", "levy", "appropriation", "treasury"]),
    ("health", ["health", "medical", "hospital", "nhif", "sha ", "social health"]),
    ("housing", ["housing", "shelter", "land", "property"]),
    ("business", ["business", "company", "companies", "trade", "commerce", "insolvency"]),
    ("digital", ["data", "digital", "ict", "technology", "cyber", "computer"]),
    ("agriculture", ["agricultur", "farm", "crop", "food", "livestock", "seed", "fertili"]),
    ("education", ["education", "school", "university", "tvet", "teacher"]),
    ("security", ["security", "police", "defence", "military", "prison"]),
]


def detect_sector(title: str) -> str:
    t = f" {title.lower()} "
    for sector, words in _SECTOR_KEYWORDS:
        if any(w in t for w in words):
            return sector
    return "general"


def detect_bill_status(text: str) -> str:
    if re.search(r"\b(assented|enacted|passed)\b", text, re.I):
        return "passed"
    if re.search(r"\b(withdrawn|lapsed)\b", text, re.I):
        return "withdrawn"
    if re.search(r"\b(third reading|3rd reading)\b", text, re.I):
        return "third-reading"
    if re.search(r"\b(second reading|2nd reading)\b", text, re.I):
        return "second-reading"
    if re.search(r"\bcommittee\b", text, re.I):
        return "committee"
    return "first-reading"


def detect_action_type(title: str) -> str:
    t = title.lower()
    for needle, kind in [
        ("executive order", "executive_order"), ("cabinet", "cabinet_decision"),
        ("appoint", "appointment"), ("budget", "fiscal_action"), ("treasury", "fiscal_action"),
        ("launch", "presidential_launch"), ("commission", "presidential_launch"),
        ("emergency", "emergency_declaration"), ("drought", "emergency_declaration"),
    ]:
        if needle in t:
            return kind
    return "press_release"
