from datetime import timedelta

from app import repository as repo
from app.seed import seed_if_empty


def bill(**over):
    base = {"id": "b1", "title": "Finance Bill 2026", "status": "first-reading",
            "raw_text": "Raises the PAYE threshold to Ksh 30,000.", "sector": "economy"}
    return {**base, **over}


def test_upsert_reports_new_unchanged_updated():
    assert repo.upsert_item("bills", bill()) == "new"
    assert repo.upsert_item("bills", bill()) == "unchanged"
    assert repo.upsert_item("bills", bill(status="committee")) == "updated"
    assert repo.get_bill("b1")["status"] == "committee"


def test_status_change_keeps_summary_but_text_change_clears_it():
    repo.upsert_item("bills", bill())
    repo.save_summary("bills", "b1", {"summary_en": "EN", "summary_sw": "SW",
                                      "who_affected": "workers", "key_facts": '["a"]'}, "m")
    repo.upsert_item("bills", bill(status="passed"))
    assert repo.get_bill("b1")["summary_en"] == "EN"

    repo.upsert_item("bills", bill(status="passed", raw_text="Completely new text " * 10))
    b = repo.get_bill("b1")
    assert b["summary_en"] is None and b["key_facts"] is None and b["summary_attempts"] == 0


def test_scraped_rows_never_overwrite_curated():
    repo.upsert_item("bills", bill(origin="curated"))
    assert repo.upsert_item("bills", bill(status="withdrawn", origin="scraped")) == "unchanged"
    assert repo.get_bill("b1")["status"] == "first-reading"


def test_search_filters_and_pagination():
    for i in range(5):
        repo.upsert_item("bills", bill(id=f"b{i}", title=f"Housing Bill {i}", sector="housing",
                                       status="passed" if i % 2 else "committee"))
    repo.upsert_item("bills", bill(id="x", title="Health Bill"))

    rows, total = repo.list_bills(q="housing", limit=2)
    assert total == 5 and len(rows) == 2
    rows, total = repo.list_bills(status="passed", sector="housing")
    assert total == 2
    rows, total = repo.list_bills(q="100%_")  # LIKE wildcards are escaped
    assert total == 0


def test_items_needing_summary_respects_attempt_cap():
    repo.upsert_item("bills", bill())
    for _ in range(3):
        repo.record_summary_failure("bills", "b1", "boom")
    assert repo.items_needing_summary("bills", max_attempts=3) == []
    assert len(repo.items_needing_summary("bills", max_attempts=4)) == 1


def test_lock_is_exclusive_and_expires():
    assert repo.acquire_lock("job", timedelta(minutes=5))
    assert not repo.acquire_lock("job", timedelta(minutes=5))
    assert repo.lock_held("job")
    repo.release_lock("job")
    assert repo.acquire_lock("job", timedelta(seconds=-1))  # already expired
    assert repo.acquire_lock("job", timedelta(minutes=5))   # stale lock is reclaimed


def test_seed_loads_curated_data_once():
    loaded = seed_if_empty()
    assert loaded["bills"] > 0 and loaded["gazette"] > 0 and loaded["executive"] > 0
    assert seed_if_empty() == {}
    rows, _ = repo.list_bills()
    assert all(r["origin"] == "curated" for r in rows)


def test_last_runs_returns_latest_per_source():
    repo.log_run("national_assembly", "error", error="down")
    repo.log_run("national_assembly", "success", found=3, new=3)
    runs = repo.last_runs()
    assert runs["national_assembly"]["status"] == "success"
    assert runs["national_assembly"]["items_new"] == 3


def test_rekeyed_scraped_rows_are_replaced_not_duplicated():
    url = "https://www.president.go.ke/some-release/"
    repo.upsert_item("executive", {"id": "exec-old-title-hash", "title": "SOME RELEASE",
                                   "source_url": url, "origin": "scraped"})
    repo.upsert_item("executive", {"id": "exec-curated", "title": "Curated", "source_url": url,
                                   "origin": "curated"})
    assert repo.upsert_item("executive", {"id": "exec-slug-hash", "title": "Some Release",
                                          "source_url": url, "origin": "scraped"}) == "new"
    ids = {r["id"] for r in repo.list_executive(limit=10)}
    assert ids == {"exec-slug-hash", "exec-curated"}  # curated rows are never touched
