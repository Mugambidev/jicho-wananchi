"""
Curated seed data (data/seed/*.json).

Loaded into an empty table so the dashboard has content before the first
successful scrape. Rows are marked origin='curated' so the UI can label them and
scrapers never overwrite them. Edit the JSON files to correct or add entries.
"""
from __future__ import annotations

import json
import logging

from . import repository as repo
from .config import DATA_DIR

log = logging.getLogger(__name__)

SEED_FILES = {"bills": "bills.json", "gazette": "gazette.json", "executive": "executive.json"}


def load_seed(kind: str) -> list[dict]:
    path = DATA_DIR / "seed" / SEED_FILES[kind]
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def seed_if_empty() -> dict[str, int]:
    """Insert curated rows into any table that is still empty. Idempotent."""
    loaded = {}
    for kind in SEED_FILES:
        if repo.count_items(kind) > 0:
            continue
        items = load_seed(kind)
        for item in items:
            repo.upsert_item(kind, {**item, "origin": "curated"})
        loaded[kind] = len(items)
        if items:
            log.info("Seeded %d curated %s rows", len(items), kind)
    return loaded
