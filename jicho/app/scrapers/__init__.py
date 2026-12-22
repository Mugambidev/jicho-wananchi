"""Run every scraper. Each one is isolated: one source failing never stops the others."""
from __future__ import annotations

import logging

from .. import repository as repo
from . import gazette, national_assembly, state_house
from .base import ScrapeStats, reset_policy

log = logging.getLogger(__name__)

SCRAPERS = [national_assembly, gazette, state_house]


def run_all_scrapers() -> list[ScrapeStats]:
    results = []
    reset_policy()  # re-read robots.txt each run
    for module in SCRAPERS:
        try:
            stats = module.scrape()
        except Exception as exc:  # defensive: a bug in one scraper must not kill the run
            log.exception("Scraper %s crashed", module.SOURCE)
            stats = ScrapeStats(module.SOURCE, errors=[f"crash: {exc}"])
        if stats.skipped:
            status = "skipped"
        else:
            status = "success" if stats.found else ("error" if stats.errors else "empty")
        repo.log_run(stats.source, status, found=stats.found, new=stats.new,
                     updated=stats.updated, error=stats.skipped or "; ".join(stats.errors) or None)
        log.info("Scraper %s: %s (found=%d new=%d updated=%d)",
                 stats.source, status, stats.found, stats.new, stats.updated)
        results.append(stats)
    return results
