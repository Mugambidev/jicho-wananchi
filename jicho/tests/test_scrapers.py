import httpx
import respx
from bs4 import BeautifulSoup

from app import repository as repo
from app.scrapers import base, gazette, national_assembly, run_all_scrapers, state_house

BILLS_HTML = """
<table>
  <tr><td><a href="/kl/bills/finance-2026.pdf">The Finance Bill, 2026</a></td>
      <td>Second Reading — 12 March 2026</td></tr>
  <tr><td><a href="https://example.org/x">Contact us</a></td></tr>
  <tr><td><a href="/kl/bills/health.pdf">Health (Amendment) Bill 2025</a></td>
      <td>Assented 2025-11-15</td></tr>
  <tr><td><a href="/kl/bills/finance-2026.pdf">The Finance Bill, 2026</a></td></tr>
</table>
"""

STATE_HOUSE_HTML = """
<div><article>
  <a href="https://www.president.go.ke/president-ruto-commissions-new-water-dam-in-kitui/">
    President Ruto commissions new water dam in Kitui</a> <span>March 3, 2026</span>
</article>
<a href="https://www.president.go.ke/category/news/">News category link that is long enough</a>
</div>
"""


def test_parse_bills_extracts_status_date_and_absolute_urls():
    soup = BeautifulSoup(BILLS_HTML, "lxml")
    items = national_assembly.parse_bills(soup, "https://www.kenyalaw.org/kl/index.php", 30)
    assert [i["title"] for i in items] == ["The Finance Bill, 2026", "Health (Amendment) Bill 2025"]
    finance, health = items
    assert finance["status"] == "second-reading"
    assert finance["date_tabled"] == "2026-03-12"
    assert finance["source_url"] == "https://www.kenyalaw.org/kl/bills/finance-2026.pdf"
    assert finance["sector"] == "economy"
    assert health["status"] == "passed" and health["sector"] == "health"


def test_parse_state_house_skips_category_pages():
    soup = BeautifulSoup(STATE_HOUSE_HTML, "lxml")
    items = state_house.parse_actions(soup, state_house.URL, 30)
    assert len(items) == 1
    assert items[0]["action_type"] == "presidential_launch"
    assert items[0]["date_issued"] == "2026-03-03"


def test_extract_date_formats():
    assert base.extract_date("on 5th June, 2025") == "2025-06-05"
    assert base.extract_date("June 5, 2025") == "2025-06-05"
    assert base.extract_date("no date here") is None


@respx.mock
def test_fetch_retries_then_succeeds(monkeypatch):
    monkeypatch.setattr(base.time, "sleep", lambda s: None)
    route = respx.get("https://example.go.ke/").mock(side_effect=[
        httpx.Response(503), httpx.Response(200, text="<p>ok</p>"),
    ])
    soup = base.fetch_html("https://example.go.ke/")
    assert soup.p.text == "ok" and route.call_count == 2


@respx.mock
def test_run_all_scrapers_isolates_failures(monkeypatch):
    monkeypatch.setattr(base.time, "sleep", lambda s: None)
    for url in national_assembly.URLS:
        respx.get(url).mock(return_value=httpx.Response(200, text=BILLS_HTML))
    respx.get(gazette.URL).mock(return_value=httpx.Response(500))
    respx.get(state_house.URL).mock(side_effect=httpx.ConnectError("boom"))

    results = {r.source: r for r in run_all_scrapers()}
    assert results["national_assembly"].new == 2
    assert results["kenya_gazette"].errors and results["state_house"].errors
    runs = repo.last_runs()
    assert runs["national_assembly"]["status"] == "success"
    assert runs["kenya_gazette"]["status"] == "error"

    # Second run with identical pages: nothing new, nothing updated.
    results = {r.source: r for r in run_all_scrapers()}
    assert results["national_assembly"].new == 0 and results["national_assembly"].updated == 0
