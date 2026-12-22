"""
Claude-powered plain-language summaries in English and Kiswahili.

- Structured outputs (JSON schema) guarantee parseable responses; Pydantic validates them.
- Items are processed concurrently; each failure is recorded and retried on later runs,
  up to SUMMARISER_MAX_ATTEMPTS, so a bad item can't burn money every night.
- With no ANTHROPIC_API_KEY the summariser is skipped and the app still serves raw text.
"""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlparse

import anthropic
from pydantic import BaseModel, Field, ValidationError

from . import repository as repo
from .config import get_settings
from .scrapers.base import ScrapeError, fetch

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5",
                   "claude-opus-5", "claude-sonnet-5-5"}

SYSTEM_PROMPT = """You write for Jicho la Wananchi (The People's Eye), a non-partisan civic \
education platform for Kenya. You turn official legislative and government text into plain \
language that any Kenyan can understand, whether a farmer in Kisumu, a student in Mombasa or \
a trader in Nairobi.

- Stay factual and neutral. Never call a measure good or bad, and never speculate on motives.
- Use short sentences and everyday words; explain any legal term you must use.
- Include the specific figures, percentages, amounts and dates the text gives.
- Use only what the text says. If something important is unclear or missing, say so \
rather than filling the gap.
- Write the Kiswahili in everyday spoken Kiswahili, not bureaucratic language. It should \
carry the same facts as the English, not a looser paraphrase."""


class BillSummary(BaseModel):
    summary_en: str = Field(description="2-3 sentences: what the bill does and why it matters to ordinary Kenyans.")
    summary_sw: str = Field(description="The same summary in plain, everyday Kiswahili.")
    who_affected: str = Field(description="Comma-separated groups directly affected, e.g. 'PAYE workers, informal traders'.")
    key_facts: list[str] = Field(description="3-5 specific factual points, each under 20 words.")


class NoticeSummary(BaseModel):
    summary_en: str = Field(description="2-3 sentences: what this means for Kenyans.")
    summary_sw: str = Field(description="The same summary in plain, everyday Kiswahili.")


KIND_CONFIG = {
    "bills": (BillSummary, "Kenya National Assembly bill"),
    "gazette": (NoticeSummary, "Kenya Gazette notice"),
    "executive": (NoticeSummary, "Government executive action / State House release"),
}
MIN_TEXT_CHARS = {"bills": 100, "gazette": 50, "executive": 50}


def _json_schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    schema["additionalProperties"] = False
    schema.pop("title", None)
    for prop in schema.get("properties", {}).values():
        prop.pop("title", None)
    return schema


@lru_cache
def _client() -> anthropic.Anthropic:
    settings = get_settings()
    return anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=4, timeout=300.0)


class SummaryFailed(Exception):
    pass


def _host(url: str | None) -> str:
    return (urlparse(url).hostname or "").lower() if url else ""


def ai_input_allowed(item: dict) -> bool:
    """False when the item's content comes from a site that opts out of AI input."""
    blocked = {h.lower() for h in get_settings().ai_input_blocked_hosts}
    origin_url = item.get("document_url") or (item.get("source_url") if item.get("origin") != "curated" else None)
    return _host(origin_url) not in blocked


def has_input(kind: str, item: dict) -> bool:
    return (len((item.get("raw_text") or "").strip()) >= MIN_TEXT_CHARS[kind]
            or (kind == "bills" and bool(item.get("document_url"))))


def _upload_pdf(url: str, client: anthropic.Anthropic) -> str:
    """
    Download an official PDF and upload it via the Files API; returns the file id.
    The Files API avoids the 32 MB inline request limit (some bills are 35 MB scans), and
    the one-hour expiry is a backstop in case the explicit delete afterwards fails.
    """
    max_bytes = int(get_settings().summariser_max_pdf_mb * 1024 * 1024)
    try:
        r = fetch(url, max_bytes=max_bytes)
    except ScrapeError as exc:
        raise SummaryFailed(f"could not download PDF: {exc}") from exc
    if not r.content.startswith(b"%PDF"):
        raise SummaryFailed(f"{url} is not a PDF")
    name = urlparse(url).path.rsplit("/", 1)[-1] or "bill.pdf"
    try:
        uploaded = client.files.upload(file=(name, r.content, "application/pdf"),
                                       expires_in_seconds=3600)
    except anthropic.APIError as exc:
        raise SummaryFailed(f"PDF upload failed: {exc}") from exc
    return uploaded.id


def _delete_file(client: anthropic.Anthropic, file_id: str) -> None:
    try:
        client.files.delete(file_id)
    except anthropic.APIError as exc:  # it expires within the hour anyway
        log.info("Could not delete uploaded file %s: %s", file_id, exc)


def summarise_item(kind: str, item: dict, client: anthropic.Anthropic | None = None) -> dict:
    """Return validated summary fields for one item, or raise SummaryFailed."""
    settings = get_settings()
    schema_model, label = KIND_CONFIG[kind]
    raw = (item.get("raw_text") or "").strip()
    if len(raw) > settings.summariser_max_input_chars:
        # Very rare for bills listings; logged rather than silently cut.
        log.warning("%s %s text is %d chars; sending first %d", kind, item["id"], len(raw),
                    settings.summariser_max_input_chars)
        raw = raw[: settings.summariser_max_input_chars]

    if not ai_input_allowed(item):
        raise SummaryFailed("source site opts out of AI input")
    client = client or _client()
    file_id: str | None = None

    if len(raw) >= MIN_TEXT_CHARS[kind]:
        content: str | list = (
            f"Summarise this {label} for ordinary Kenyans.\n\n"
            f"Title: {item.get('title', '')}\n\n"
            f"<source_text>\n{raw}\n</source_text>"
        )
    elif item.get("document_url"):
        file_id = _upload_pdf(item["document_url"], client)
        content = [
            {"type": "document", "source": {"type": "file", "file_id": file_id},
             "title": "Official bill text"},
            {"type": "text", "text": (
                f"Summarise this {label} for ordinary Kenyans, using only the attached official "
                f"document.\n\nTitle: {item.get('title', '')}")},
        ]
    else:
        raise SummaryFailed("no text or document to summarise")

    kwargs: dict = dict(
        model=settings.summariser_model,
        max_tokens=settings.summariser_max_tokens,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
        output_config={
            "effort": settings.summariser_effort,
            "format": {"type": "json_schema", "schema": _json_schema(schema_model)},
        },
    )
    if settings.summariser_use_fallbacks and settings.summariser_model in FALLBACK_MODELS:
        kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")

    try:
        response = client.beta.messages.create(**kwargs)
    except anthropic.RateLimitError as exc:
        raise SummaryFailed(f"rate limited after retries: {exc}") from exc
    except anthropic.APIStatusError as exc:
        raise SummaryFailed(f"API {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise SummaryFailed(f"connection error: {exc}") from exc
    finally:
        if file_id:
            _delete_file(client, file_id)

    if response.stop_reason == "refusal":
        category = getattr(response.stop_details, "category", None) if response.stop_details else None
        raise SummaryFailed(f"model declined (category={category})")
    if response.stop_reason == "max_tokens":
        raise SummaryFailed("response hit max_tokens")

    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        parsed = schema_model.model_validate_json(text)
    except ValidationError as exc:
        raise SummaryFailed(f"invalid JSON from model: {exc.errors()[:2]}") from exc

    fields = parsed.model_dump()
    if "key_facts" in fields:
        fields["key_facts"] = json.dumps([f.strip() for f in fields["key_facts"] if f.strip()],
                                         ensure_ascii=False)
    fields["_model"] = response.model
    return fields


@dataclass
class SummaryStats:
    attempted: int = 0
    succeeded: int = 0
    failed: int = 0
    skipped: int = 0


def run_summarisation(client: anthropic.Anthropic | None = None) -> dict[str, SummaryStats]:
    settings = get_settings()
    results = {k: SummaryStats() for k in KIND_CONFIG}
    if not settings.summariser_enabled and client is None:
        log.warning("ANTHROPIC_API_KEY not set — skipping AI summarisation")
        repo.log_run("summariser", "skipped", error="ANTHROPIC_API_KEY not set")
        return results

    jobs = []
    for kind in KIND_CONFIG:
        for item in repo.items_needing_summary(kind, settings.summariser_max_attempts):
            if not has_input(kind, item) or not ai_input_allowed(item):
                results[kind].skipped += 1
                continue
            jobs.append((kind, item))

    log.info("Summarising %d items (concurrency=%d, model=%s)",
             len(jobs), settings.summariser_concurrency, settings.summariser_model)

    with ThreadPoolExecutor(max_workers=max(1, settings.summariser_concurrency)) as pool:
        futures = {pool.submit(summarise_item, kind, item, client): (kind, item) for kind, item in jobs}
        for fut in as_completed(futures):
            kind, item = futures[fut]
            stats = results[kind]
            stats.attempted += 1
            try:
                fields = fut.result()
                model = fields.pop("_model", settings.summariser_model)
                repo.save_summary(kind, item["id"], fields, model)
                stats.succeeded += 1
            except SummaryFailed as exc:
                stats.failed += 1
                repo.record_summary_failure(kind, item["id"], str(exc))
                log.warning("Summary failed for %s %s: %s", kind, item["id"], exc)
            except Exception as exc:  # unexpected bug: record and keep going
                stats.failed += 1
                repo.record_summary_failure(kind, item["id"], f"unexpected: {exc}")
                log.exception("Unexpected summariser error for %s %s", kind, item["id"])

    total_ok = sum(s.succeeded for s in results.values())
    total_fail = sum(s.failed for s in results.values())
    repo.log_run("summariser", "success" if not total_fail else "partial",
                 found=len(jobs), new=total_ok,
                 error=f"{total_fail} failed" if total_fail else None)
    log.info("Summaries: %s", {k: vars(v) for k, v in results.items()})
    return results
