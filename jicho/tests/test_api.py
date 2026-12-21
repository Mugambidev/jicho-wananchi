from app import repository as repo


def test_dashboard_and_static_assets(client):
    r = client.get("/")
    assert r.status_code == 200 and "Jicho la Wananchi" in r.text
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/app.css").status_code == 200


def test_startup_seeds_curated_content(client):
    d = client.get("/api/bills").json()
    assert d["total"] > 0 and d["count"] == len(d["bills"])
    assert "content_hash" not in d["bills"][0]          # internals hidden
    assert isinstance(d["bills"][0]["key_facts_list"], list)


def test_stats_shape_and_cache_headers(client):
    r = client.get("/api/stats")
    d = r.json()
    assert r.headers["cache-control"].startswith("public")
    assert d["days_to_election"] >= 0
    assert d["bills"]["total"] == sum(v for k, v in d["bills"].items() if k != "total")


def test_bill_filters_validation_and_404(client):
    assert client.get("/api/bills", params={"status": "passed"}).status_code == 200
    assert client.get("/api/bills", params={"status": "nonsense"}).status_code == 422
    assert client.get("/api/bills", params={"limit": 1000}).status_code == 422
    assert client.get("/api/bills/does-not-exist").status_code == 404
    first = client.get("/api/bills", params={"limit": 1}).json()["bills"][0]
    assert client.get(f"/api/bills/{first['id']}").json()["title"] == first["title"]


def test_legacy_key_facts_format_is_parsed(client):
    repo.upsert_item("bills", {"id": "legacy", "title": "Legacy Bill", "status": "passed"})
    repo.save_summary("bills", "legacy", {"summary_en": "x", "key_facts": '[{"fact": "old style"}]'}, "m")
    assert client.get("/api/bills/legacy").json()["key_facts_list"] == ["old style"]


def test_gazette_executive_projections_scorecard(client):
    assert client.get("/api/gazette").json()["count"] > 0
    assert client.get("/api/executive").json()["count"] > 0
    assert client.get("/api/projections/2030").json()["rows"]
    assert client.get("/api/projections/1999").status_code == 400
    sc = client.get("/api/scorecard").json()
    assert sc["leaders"] and "days_to_election" in sc


def test_health_and_ready(client):
    assert client.get("/api/health").json()["status"] == "ok"
    assert client.get("/api/ready").json()["status"] == "ready"


def test_admin_requires_secret_in_header(client, monkeypatch):
    started = []
    monkeypatch.setattr("app.main.run_pipeline_in_background", lambda: started.append(1))

    assert client.post("/api/admin/run-pipeline").status_code == 401
    assert client.post("/api/admin/run-pipeline?secret=s3cret-for-tests").status_code == 401
    assert client.post("/api/admin/run-pipeline",
                       headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = client.post("/api/admin/run-pipeline",
                    headers={"Authorization": "Bearer s3cret-for-tests"})
    assert r.status_code == 202 and started == [1]
    assert client.get("/api/admin/status",
                      headers={"X-Admin-Secret": "s3cret-for-tests"}).json()["counts"]["bills"] > 0


def test_admin_conflict_when_pipeline_running(client, monkeypatch):
    from datetime import timedelta
    monkeypatch.setattr("app.main.run_pipeline_in_background", lambda: None)
    repo.acquire_lock("pipeline", timedelta(minutes=5))
    r = client.post("/api/admin/run-pipeline", headers={"Authorization": "Bearer s3cret-for-tests"})
    assert r.status_code == 409


def test_admin_disabled_without_secret(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "admin_secret", "")
    assert client.post("/api/admin/run-pipeline",
                       headers={"Authorization": "Bearer anything"}).status_code == 503


def test_request_id_propagates(client):
    r = client.get("/api/health", headers={"X-Request-ID": "abc123"})
    assert r.headers["x-request-id"] == "abc123"
