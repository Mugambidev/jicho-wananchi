"""Nightly pipeline scheduling (used by the web process or the standalone worker)."""
from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import get_settings
from .pipeline import run_pipeline

log = logging.getLogger(__name__)


def build_scheduler(scheduler_cls=BackgroundScheduler):
    settings = get_settings()
    scheduler = scheduler_cls(timezone=settings.timezone)
    scheduler.add_job(
        run_pipeline,
        CronTrigger(hour=settings.pipeline_cron_hour, minute=settings.pipeline_cron_minute,
                    timezone=settings.timezone),
        id="nightly-pipeline",
        max_instances=1, coalesce=True, misfire_grace_time=3600, replace_existing=True,
    )
    log.info("Pipeline scheduled daily at %02d:%02d %s",
             settings.pipeline_cron_hour, settings.pipeline_cron_minute, settings.timezone)
    return scheduler
