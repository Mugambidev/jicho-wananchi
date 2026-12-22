"""Shared scraping utilities: HTTP with retries, text cleanup, stable ids, classifiers."""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
import urllib.robotparser
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from ..config import get_settings

log = logging.getLogger(__name__)

RETRY_STATUSES = {429, 500, 502, 503, 504}


class ScrapeError(RuntimeError):
    pass


class PermanentScrapeError(ScrapeError):
    """A failure that retrying cannot fix (robots disallow, 4xx, empty body, too large)."""


@dataclass
class ScrapeStats:
    source: str
    found: int = 0
    new: int = 0
    updated: int = 0
    errors: list[str] = field(default_factory=list)
    skipped: str | None = None  # why the source was deliberately not scraped

    def record(self, result: str) -> None:
        self.found += 1
        if result == "new":
            self.new += 1
        elif result == "updated":
            self.updated += 1


class RobotsPolicy:
    """
    Honours each site's robots.txt: Disallow rules for our user agent and Crawl-delay.

    One instance per pipeline run caches each host's rules and remembers when we last
    hit that host, so consecutive requests are spaced by the site's requested delay.
    """

    def __init__(self, user_agent: str, default_delay: float = 1.0):
        self.user_agent = user_agent
        self.default_delay = default_delay
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._last_hit: dict[str, float] = {}
        self._lock = threading.Lock()  # the summariser fetches PDFs from several threads

    def _parser(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        parts = urlparse(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._parsers:  # benign race: worst case robots.txt is read twice
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = _client(parts.hostname or "").get(f"{origin}/robots.txt")
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                else:  # no robots.txt (or an error page): everything is allowed
                    rp.parse([])
            except httpx.HTTPError as exc:
                log.info("Could not read %s/robots.txt (%s); assuming allowed", origin, exc)
                rp.parse([])
            self._parsers[origin] = rp
        return self._parsers[origin]

    def allowed(self, url: str) -> bool:
        rp = self._parser(url)
        return rp is None or rp.can_fetch(self.user_agent, url)

    def wait(self, url: str) -> None:
        rp = self._parser(url)
        host = urlparse(url).netloc
        delay = float((rp.crawl_delay(self.user_agent) if rp else None) or self.default_delay)
        with self._lock:  # reserve the next slot for this host, then sleep outside the lock
            now = time.monotonic()
            slot = max(now, self._last_hit.get(host, now - delay) + delay)
            self._last_hit[host] = slot
        if slot > now:
            time.sleep(slot - now)


_policy: RobotsPolicy | None = None


def get_policy() -> RobotsPolicy:
    global _policy
    if _policy is None:
        _policy = RobotsPolicy(get_settings().scraper_user_agent)
    return _policy


def reset_policy() -> None:
    """Start a fresh run: re-read robots.txt files on next use."""
    global _policy
    _policy = None


def _client(host: str) -> httpx.Client:
    settings = get_settings()
    verify = host not in settings.scraper_insecure_hosts
    if not verify:
        log.warning("TLS verification disabled for %s (listed in SCRAPER_INSECURE_HOSTS)", host)
    return httpx.Client(
        headers={"User-Agent": settings.scraper_user_agent, "Accept-Language": "en-KE,en;q=0.9"},
        timeout=settings.scraper_timeout_seconds,
        follow_redirects=True,
        verify=verify,
    )


def fetch(url: str, *, retries: int = 3, backoff: float = 2.0,
          max_bytes: int | None = None) -> httpx.Response:
    """
    GET a URL politely: refuses paths robots.txt disallows, waits the site's crawl
    delay, and retries transient failures with exponential backoff.
    """
    policy = get_policy()
    if not policy.allowed(url):
        raise PermanentScrapeError(f"{url}: disallowed by robots.txt")

    host = urlparse(url).hostname or ""
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        policy.wait(url)
        try:
            with _client(host) as client:
                r = client.get(url)
            if r.status_code in RETRY_STATUSES:
                raise ScrapeError(f"HTTP {r.status_code}")
            r.raise_for_status()
            if r.status_code != 200:  # e.g. 202 bot gates with an empty body
                raise PermanentScrapeError(f"{url}: HTTP {r.status_code} (no content)")
            if max_bytes is not None and len(r.content) > max_bytes:
                raise PermanentScrapeError(f"{url}: {len(r.content)} bytes exceeds limit {max_bytes}")
            return r
        except PermanentScrapeError:
            raise
        except (httpx.TransportError, ScrapeError) as exc:
            last_exc = exc
            if attempt < retries:
                sleep_for = backoff ** attempt
                log.info("Retrying %s in %.0fs (attempt %d failed: %s)", url, sleep_for, attempt, exc)
                time.sleep(sleep_for)
        except httpx.HTTPStatusError as exc:  # 4xx: retrying won't help
            raise PermanentScrapeError(f"{url}: HTTP {exc.response.status_code}") from exc
    raise ScrapeError(f"{url}: {last_exc}") from last_exc


def fetch_html(url: str, **kwargs) -> BeautifulSoup:
    return BeautifulSoup(fetch(url, **kwargs).text, "lxml")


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
        ("executive order", "executive_order"), ("assent", "bill_assent"),
        ("signs into law", "bill_assent"), ("cabinet", "cabinet_decision"),
        ("appoint", "appointment"), ("budget", "fiscal_action"), ("treasury", "fiscal_action"),
        ("launch", "presidential_launch"), ("commission", "presidential_launch"),
        ("emergency", "emergency_declaration"), ("drought", "emergency_declaration"),
    ]:
        if needle in t:
            return kind
    return "press_release"


# ── Titles ─────────────────────────────────────────────────────────────────────

# Kept upper-case when converting an ALL-CAPS headline to title case.
_ACRONYMS = {
    "AU", "CBK", "CS", "DP", "EAC", "EU", "ICT", "IEBC", "IMF", "KDF", "KRA", "KEPHIS",
    "MP", "MPS", "NHIF", "NYS", "PS", "SEZ", "SGR", "SHA", "SHIF", "TSC", "TVET", "UAE",
    "UK", "UN", "UNEP", "US", "USA", "WHO", "AI", "COP", "CBC", "JSS", "KNEC", "NG-CDF",
}
_SMALL_WORDS = {"a", "an", "and", "as", "at", "by", "for", "in", "of", "on", "or", "the", "to", "with", "vs"}


def tidy_title(title: str) -> str:
    """Turn SHOUTING HEADLINES into Title Case; leave normally cased titles alone."""
    title = clean_text(title)
    letters = [c for c in title if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.8:
        return title
    words = []
    for i, word in enumerate(title.split(" ")):
        core = re.sub(r"[^A-Za-z0-9-]", "", word).upper()
        if core in _ACRONYMS:
            words.append(word.upper())
        elif core == "KSH":
            words.append(word.replace("KSH", "Ksh"))
        elif i > 0 and word.lower() in _SMALL_WORDS:
            words.append(word.lower())
        else:
            words.append(re.sub(r"[a-z]", lambda m: m.group(0).upper(), word.lower(), count=1))
    return " ".join(words)


def bill_key(title: str) -> str:
    """
    Normalised bill name used to match the same bill across sites, e.g.
    'THE CONSUMER PROTECTION (AMENDMENT) BILL,2026 (NATIONAL ASSEMBLY BILLS NO. 64)' and
    'The Consumer Protection (Amendment) Bill, 2026' → 'consumerprotectionamendmentbill2026'.
    """
    t = title.lower()
    t = re.sub(r"\((?:national assembly|senate) bills? no\.?\s*\d+\)", "", t)
    t = re.sub(r"^\s*the\s+", "", t)
    return re.sub(r"[^a-z0-9]", "", t)


def bill_number(title: str) -> str | None:
    m = re.search(r"\((national assembly|senate) bills? no\.?\s*(\d+)\)", title, re.I)
    return f"{m.group(1).title()} Bill No. {m.group(2)}" if m else None
