import os

import pytest

# Set TEST_DATABASE_URL (e.g. postgresql://user:pass@localhost/jicho_test) to run the
# whole suite against Postgres. Default is a throwaway SQLite file per test.
TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """Every test gets an empty database and fresh cached settings/engine."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL or f"sqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("RUN_SCHEDULER", "false")
    monkeypatch.setenv("ADMIN_SECRET", "s3cret-for-tests")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")

    from app import config, db, main, summariser
    from app.scrapers import base
    base.reset_policy()
    config.get_settings.cache_clear()
    db.get_engine.cache_clear()
    summariser._client.cache_clear()
    main._load_json.cache_clear()
    if TEST_DATABASE_URL:
        db.metadata.drop_all(db.get_engine())
    db.init_db()
    yield
    db.get_engine().dispose()
    db.get_engine.cache_clear()
    config.get_settings.cache_clear()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from app.main import app
    with TestClient(app) as c:
        yield c
