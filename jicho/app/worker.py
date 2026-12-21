"""
Standalone scheduler process for scaled deployments:

    python -m app.worker           # run forever, firing the nightly pipeline
    python -m app.worker --once    # run the pipeline once and exit (cron / CI)

Run web instances with RUN_SCHEDULER=false when this worker is deployed.
"""
from __future__ import annotations

import argparse
import logging

from apscheduler.schedulers.blocking import BlockingScheduler

from .config import get_settings
from .db import init_db
from .logging_setup import configure_logging
from .pipeline import run_pipeline
from .scheduler import build_scheduler


def main() -> None:
    parser = argparse.ArgumentParser(description="Jicho la Wananchi pipeline worker")
    parser.add_argument("--once", action="store_true", help="run the pipeline once and exit")
    args = parser.parse_args()

    settings = get_settings()
    configure_logging(settings.log_level, settings.log_json)
    init_db()

    if args.once:
        run_pipeline()
        return
    scheduler = build_scheduler(BlockingScheduler)
    logging.getLogger(__name__).info("Worker started")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        pass


if __name__ == "__main__":
    main()
