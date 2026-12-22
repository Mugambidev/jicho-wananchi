"""
Scraper tests. The HTML fixtures are trimmed copies of the real pages' markup
(checked against the live sites in December 2026), so a layout change upstream shows
up here as a clear diff rather than a silent nightly 'empty' run.
"""
import httpx
import pytest
import respx
from bs4 import BeautifulSoup

from app import repository as repo
from app.scrapers import base, gazette, national_assembly, run_all_scrapers, state_house

PARLIAMENT_HTML = """
<div class="views-row"><div class="post-title">
  <a href="/sites/default/files/2026-11/THE%20CONSUMER%20PROTECTION%20%28AMENDMENT%29%20BILL%2C2026.pdf">
    THE CONSUMER PROTECTION (AMENDMENT) BILL,2026</a></div></div>
<div class="views-row"><div class="post-title">
  <a href="/sites/default/files/2026-11/THE%20TEXTILE%20AND%20APPAREL%20BILL.pdf">
    THE TEXTILE AND APPAREL BILL, 2026 (NATIONAL ASSEMBLY BILLS NO. 62)</a></div></div>
<div class="views-row"><div class="post-title">
  <a href="/sites/default/files/2026-11/ORDER%20PAPER.pdf">ORDER PAPER FOR TUESDAY</a></div></div>
<div class="views-row"><div class="post-title">
  <a href="/parliamentary-service-act">The Parliamentary Service Act</a></div></div>
"""

KENYA_LAW_HTML = """
<table><thead><tr><th>Title</th><th></th><th>Date</th></tr></thead><tbody>
<tr class="document-row" data-document-id="704964">
  <td class="cell-title"><div class="d-flex">
    <a data-key-link="document" href="/akn/ke/bill/na/2026-11-17/the-consumer-protection-amendment-bill-2026/eng@2026-11-17">
      The Consumer Protection (Amendment) Bill, 2026</a></div></td>
  <td></td><td class="cell-date text-nowrap">17 November 2026</td></tr>
<tr class="document-row" data-document-id="700001">
  <td class="cell-title"><div class="d-flex">
    <a data-key-link="document" href="/akn/ke/bill/senate/2026-09-22/the-social-protection-amendment-bill-2026/eng@2026-09-22">
      The Social Protection (Amendment) Bill, 2026</a></div></td>
  <td></td><td class="cell-date text-nowrap">22 September 2026</td></tr>
</tbody></table>
"""

STATE_HOUSE_LIST_HTML = """
<div class="brxe-posts">
  <a href="https://www.president.go.ke/president-ruto-assents-to-income-tax-sez-and-technopolis-bills/">
    PRESIDENT RUTO ASSENTS TO INCOME TAX, SEZ AND TECHNOPOLIS BILLS</a>
  <a href="https://www.president.go.ke/category/news/">News category link that is long enough</a>
</div>
"""

STATE_HOUSE_ARTICLE_HTML = """
<html><body><main>
  <div class="brxe-post-meta post-meta"><span class="item">May 11, 2026</span></div>
  <div class="brxe-post-content">
    <p>President William Ruto has signed into law the Income Tax Bill, the Special Economic
       Zones (Amendment) Bill, and the Technopolis Bill at State House, Nairobi.</p>
    <p>Share</p>
    <p>The Technopolis Act establishes a comprehensive legal framework for technology parks.</p>
  </div>
</main></body></html>
"""

KENYA_LAW_ROBOTS = """User-agent: *
Content-Signal: ai-train=no, search=yes, ai-input=no
Allow: /
Disallow: /gazettes/
Disallow: /akn/ke/officialGazette/
Crawl-delay: 5
"""


@pytest.fixture
def no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(base.time, "sleep", sleeps.append)
    return sleeps


def mock_robots(host: str, text: str | None = None):
    url = f"https://{host}/robots.txt"
    respx.get(url).mock(return_value=httpx.Response(200, text=text) if text else httpx.Response(404))


# ── Parsing ──────────────────────────────────────────────────────────────────

def test_parse_parliament_keeps_only_bill_pdfs_and_cleans_titles():
    items = national_assembly.parse_parliament(
        BeautifulSoup(PARLIAMENT_HTML, "lxml"), national_assembly.PARLIAMENT_URL, 30)
    assert [i["title"] for i in items] == [
        "The Consumer Protection (Amendment) Bill, 2026",
        "The Textile and Apparel Bill, 2026",
    ]
    textile = items[1]
    assert textile["sponsor"] == "National Assembly Bill No. 62"
    assert textile["status"] == "published"
    assert textile["document_url"].startswith("https://www.parliament.go.ke/sites/default/files/")


def test_merge_enriches_parliament_bills_and_adds_senate_bills():
    parl = national_assembly.parse_parliament(
        BeautifulSoup(PARLIAMENT_HTML, "lxml"), national_assembly.PARLIAMENT_URL, 30)
    kl = national_assembly.parse_kenya_law(
        BeautifulSoup(KENYA_LAW_HTML, "lxml"), national_assembly.KENYA_LAW_URL, 30)
    merged = {b["title"]: b for b in national_assembly.merge(parl, kl)}
    consumer = merged["The Consumer Protection (Amendment) Bill, 2026"]
    assert consumer["date_tabled"] == "2026-11-17"
    assert consumer["document_url"].endswith(".pdf")  # PDF still from Parliament
    senate = merged["The Social Protection (Amendment) Bill, 2026"]
    assert senate["house"] == "Senate"
    assert senate["document_url"] is None and senate["raw_text"] is None  # metadata only
    assert len(merged) == 3


def test_parse_state_house_list_and_article():
    items = state_house.parse_actions(BeautifulSoup(STATE_HOUSE_LIST_HTML, "lxml"), state_house.URL, 30)
    assert len(items) == 1
    assert items[0]["title"] == "President Ruto Assents to Income Tax, SEZ and Technopolis Bills"
    assert items[0]["action_type"] == "bill_assent"
    text, date = state_house.parse_article(BeautifulSoup(STATE_HOUSE_ARTICLE_HTML, "lxml"))
    assert date == "2026-05-11"
    assert text.startswith("President William Ruto has signed") and "Share" not in text


def test_title_helpers():
    assert base.tidy_title("PRESIDENT RUTO ANNOUNCES KSH 3K STIPEND, SHA COVER") == \
        "President Ruto Announces Ksh 3K Stipend, SHA Cover"
    assert base.tidy_title("Already Normal title") == "Already Normal title"
    assert base.bill_key("THE X (AMENDMENT) BILL,2026 (SENATE BILLS NO. 4)") == \
        base.bill_key("The X (Amendment) Bill, 2026")


def test_extract_date_formats():
    assert base.extract_date("on 5th June, 2025") == "2025-06-05"
    assert base.extract_date("June 5, 2025") == "2025-06-05"
    assert base.extract_date("no date here") is None


def test_robots_rules_longest_match_wildcards_and_groups():
    rules = base.RobotsRules(
        KENYA_LAW_ROBOTS + "Sitemap: https://kenyalaw.org/sitemap.xml\n"
        "Disallow: /akn/*/provision/*\nDisallow: /*.json$\n"
        "User-agent: ClaudeBot\nDisallow: /\n")
    ua = "Mozilla/5.0 (compatible; JichoWananchi/2.0; civic-tracker)"
    assert not rules.allowed(ua, "https://new.kenyalaw.org/gazettes/2026")
    assert not rules.allowed(ua, "https://new.kenyalaw.org/akn/ke/officialGazette/2026-12-18/228")
    assert not rules.allowed(ua, "https://new.kenyalaw.org/akn/ke/provision/x")
    assert not rules.allowed(ua, "https://new.kenyalaw.org/data.json")
    assert rules.allowed(ua, "https://new.kenyalaw.org/data.json?x=1")
    assert rules.allowed(ua, "https://new.kenyalaw.org/bills/?page=2")
    assert rules.crawl_delay(ua) == 5
    assert not rules.allowed("ClaudeBot/1.0", "https://new.kenyalaw.org/bills/")
    assert base.RobotsRules("").allowed(ua, "https://x.go.ke/anything")


# ── Fetching ─────────────────────────────────────────────────────────────────

@respx.mock
def test_fetch_retries_then_succeeds(no_sleep):
    mock_robots("example.go.ke")
    route = respx.get("https://example.go.ke/").mock(side_effect=[
        httpx.Response(503), httpx.Response(200, text="<p>ok</p>"),
    ])
    soup = base.fetch_html("https://example.go.ke/")
    assert soup.p.text == "ok" and route.call_count == 2


@respx.mock
def test_fetch_honours_robots_disallow_and_crawl_delay(no_sleep):
    mock_robots("new.kenyalaw.org", KENYA_LAW_ROBOTS)
    gazette_route = respx.get("https://new.kenyalaw.org/gazettes/").mock(return_value=httpx.Response(200))
    with pytest.raises(base.PermanentScrapeError, match="robots.txt"):
        base.fetch("https://new.kenyalaw.org/gazettes/")
    assert gazette_route.call_count == 0

    respx.get("https://new.kenyalaw.org/bills/").mock(return_value=httpx.Response(200, text="a"))
    respx.get("https://new.kenyalaw.org/bills/?page=2").mock(return_value=httpx.Response(200, text="b"))
    base.fetch("https://new.kenyalaw.org/bills/")
    base.fetch("https://new.kenyalaw.org/bills/?page=2")
    assert no_sleep and no_sleep[-1] == pytest.approx(5, abs=0.5)  # Crawl-delay: 5


@respx.mock
def test_fetch_does_not_retry_permanent_failures(no_sleep):
    mock_robots("example.go.ke")
    route = respx.get("https://example.go.ke/gate").mock(return_value=httpx.Response(202, text=""))
    with pytest.raises(base.PermanentScrapeError):
        base.fetch("https://example.go.ke/gate")
    assert route.call_count == 1


@respx.mock
def test_fetch_stops_reading_past_the_size_cap(no_sleep):
    mock_robots("example.go.ke")
    # No Content-Length: the cap must be enforced while streaming.
    respx.get("https://example.go.ke/big.pdf").mock(
        return_value=httpx.Response(200, stream=httpx.ByteStream(b"%PDF" + b"x" * 5000)))
    with pytest.raises(base.PermanentScrapeError, match="exceeds limit"):
        base.fetch("https://example.go.ke/big.pdf", max_bytes=1000)
    respx.get("https://example.go.ke/declared.pdf").mock(
        return_value=httpx.Response(200, headers={"content-length": "99999999"}, content=b"%PDF"))
    with pytest.raises(base.PermanentScrapeError, match="exceeds limit"):
        base.fetch("https://example.go.ke/declared.pdf", max_bytes=1000)
    respx.get("https://example.go.ke/ok.pdf").mock(return_value=httpx.Response(200, content=b"%PDF-ok"))
    assert base.fetch("https://example.go.ke/ok.pdf", max_bytes=1000).content == b"%PDF-ok"


# ── Full run ─────────────────────────────────────────────────────────────────

@respx.mock
def test_run_all_scrapers_end_to_end(no_sleep):
    mock_robots("www.parliament.go.ke")
    mock_robots("new.kenyalaw.org", KENYA_LAW_ROBOTS)
    mock_robots("www.president.go.ke")
    respx.get(national_assembly.PARLIAMENT_URL).mock(return_value=httpx.Response(200, text=PARLIAMENT_HTML))
    respx.get(national_assembly.KENYA_LAW_URL).mock(return_value=httpx.Response(200, text=KENYA_LAW_HTML))
    respx.get(state_house.URL).mock(return_value=httpx.Response(200, text=STATE_HOUSE_LIST_HTML))
    article = respx.get(
        "https://www.president.go.ke/president-ruto-assents-to-income-tax-sez-and-technopolis-bills/"
    ).mock(return_value=httpx.Response(200, text=STATE_HOUSE_ARTICLE_HTML))

    results = {r.source: r for r in run_all_scrapers()}
    assert results["national_assembly"].new == 3
    assert results["state_house"].new == 1
    runs = repo.last_runs()
    assert runs["national_assembly"]["status"] == "success"
    assert runs["kenya_gazette"]["status"] == "skipped"  # robots.txt disallows /gazettes/
    stored = repo.list_executive(limit=10)[0]
    assert stored["date_issued"] == "2026-05-11" and stored["raw_text"]

    # Second run: nothing new or updated, and the article is not fetched again.
    results = {r.source: r for r in run_all_scrapers()}
    assert results["national_assembly"].new == 0 and results["national_assembly"].updated == 0
    assert results["state_house"].new == 0 and results["state_house"].updated == 0
    assert article.call_count == 1


@respx.mock
def test_run_all_scrapers_isolates_failures(no_sleep):
    mock_robots("www.parliament.go.ke")
    mock_robots("new.kenyalaw.org", KENYA_LAW_ROBOTS)
    respx.get(national_assembly.PARLIAMENT_URL).mock(return_value=httpx.Response(500))
    respx.get(national_assembly.KENYA_LAW_URL).mock(return_value=httpx.Response(200, text=KENYA_LAW_HTML))
    respx.get("https://www.president.go.ke/robots.txt").mock(side_effect=httpx.ConnectError("boom"))
    respx.get(state_house.URL).mock(side_effect=httpx.ConnectError("boom"))

    results = {r.source: r for r in run_all_scrapers()}
    assert results["national_assembly"].new == 2  # Kenya Law listing still worked
    assert results["national_assembly"].errors
    assert results["state_house"].errors
    assert gazette.SOURCE in results
