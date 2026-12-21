"""The scrape → summarise pipeline, guarded by a cross-instance lock."""
from __future__ import annotations

import logging
import threading
import time
from datetime import timedelta

from . import repository as repo
from .config import get_settings
from .scrapers import run_all_scrapers
from .seed import seed_if_empty
from .summariser import run_summarisation

log = logging.getLogger(__name__)

LOCK_NAME = "pipeline"


def run_pipeline() -> bool:
    """Run one full pipeline. Returns False if another instance is already running it."""
    settings = get_settings()
    if not repo.acquire_lock(LOCK_NAME, timedelta(minutes=settings.pipeline_lock_ttl_minutes)):
        log.info("Pipeline already running elsewhere — skipping")
        return False
    started = time.monotonic()
    try:
        log.info("Pipeline started")
        seed_if_empty()
        run_all_scrapers()
        run_summarisation()
        log.info("Pipeline finished in %.1fs", time.monotonic() - started)
        return True
    except Exception:
        log.exception("Pipeline failed")
        repo.log_run("pipeline", "error", error="unhandled exception; see logs")
        return True
    finally:
        repo.release_lock(LOCK_NAME)


def run_pipeline_in_background() -> threading.Thread:
    t = threading.Thread(target=run_pipeline, name="pipeline", daemon=True)
    t.start()
    return t


def pipeline_running() -> bool:
    return repo.lock_held(LOCK_NAME)
