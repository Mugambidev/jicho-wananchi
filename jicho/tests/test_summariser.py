import json
from types import SimpleNamespace

from app import repository as repo
from app import summariser


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


class FakeFiles:
    def __init__(self):
        self.uploaded, self.deleted = [], []

    def upload(self, *, file, expires_in_seconds=None):
        self.uploaded.append((file, expires_in_seconds))
        return SimpleNamespace(id=f"file_{len(self.uploaded)}")

    def delete(self, file_id):
        self.deleted.append(file_id)


class FakeClient:
    def __init__(self, responses):
        self.beta = SimpleNamespace(messages=FakeMessages(responses))
        self.files = FakeFiles()


def response(payload=None, stop_reason="end_turn"):
    text = json.dumps(payload) if payload is not None else ""
    return SimpleNamespace(
        stop_reason=stop_reason, stop_details=None, model="claude-opus-5-5",
        content=[SimpleNamespace(type="text", text=text)],
    )


BILL = {"id": "b1", "title": "Data Protection (Amendment) Bill 2026", "status": "first-reading",
        "raw_text": "Breach notification within 72 hours. " * 10}
GOOD = {"summary_en": "Companies must report data breaches within 72 hours.",
        "summary_sw": "Kampuni lazima ziripoti uvujaji wa data ndani ya saa 72.",
        "who_affected": "Companies, citizens",
        "key_facts": ["72-hour breach notification", "Ksh 5 million penalty"]}


def test_successful_summary_is_saved_with_structured_output():
    repo.upsert_item("bills", BILL)
    client = FakeClient([response(GOOD)])
    stats = summariser.run_summarisation(client=client)

    assert stats["bills"].succeeded == 1
    call = client.beta.messages.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["fallbacks"] == "default"
    saved = repo.get_bill("b1")
    assert saved["summary_sw"].startswith("Kampuni")
    assert json.loads(saved["key_facts"]) == GOOD["key_facts"]
    assert saved["summary_model"] == "claude-opus-5-5"


def test_refusal_and_bad_json_are_recorded_as_failures():
    repo.upsert_item("bills", BILL)
    repo.upsert_item("bills", {**BILL, "id": "b2", "title": "Other Bill 2026"})
    client = FakeClient([response(stop_reason="refusal"), response({"summary_en": "missing fields"})])
    stats = summariser.run_summarisation(client=client)

    assert stats["bills"].failed == 2
    for bid in ("b1", "b2"):
        b = repo.get_bill(bid)
        assert b["summary_en"] is None and b["summary_attempts"] == 1 and b["summary_error"]


def test_short_text_is_skipped_without_calling_api():
    repo.upsert_item("bills", {**BILL, "raw_text": "too short"})
    client = FakeClient([])
    stats = summariser.run_summarisation(client=client)
    assert stats["bills"].skipped == 1 and client.beta.messages.calls == []


def test_no_api_key_skips_cleanly():
    repo.upsert_item("bills", BILL)
    stats = summariser.run_summarisation()
    assert all(s.attempted == 0 for s in stats.values())
    assert repo.last_runs()["summariser"]["status"] == "skipped"


def test_json_schema_is_strict():
    schema = summariser._json_schema(summariser.BillSummary)
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"summary_en", "summary_sw", "who_affected", "key_facts"}


PDF_URL = "https://www.parliament.go.ke/sites/default/files/2026-11/BILL.pdf"


def test_bill_without_text_is_summarised_from_its_official_pdf(monkeypatch):
    import httpx
    import respx

    from app.scrapers import base
    monkeypatch.setattr(base.time, "sleep", lambda s: None)
    repo.upsert_item("bills", {"id": "p1", "title": "The Textile and Apparel Bill, 2026",
                               "status": "published", "document_url": PDF_URL,
                               "source_url": PDF_URL, "raw_text": None})
    client = FakeClient([response(GOOD)])
    with respx.mock:
        respx.get("https://www.parliament.go.ke/robots.txt").mock(return_value=httpx.Response(404))
        respx.get(PDF_URL).mock(return_value=httpx.Response(200, content=b"%PDF-1.7 scanned"))
        stats = summariser.run_summarisation(client=client)

    assert stats["bills"].succeeded == 1
    content = client.beta.messages.calls[0]["messages"][0]["content"]
    assert content[0] == {"type": "document", "source": {"type": "file", "file_id": "file_1"},
                          "title": "Official bill text"}
    assert content[1]["type"] == "text"
    (name, data, mime), expiry = client.files.uploaded[0]
    assert data.startswith(b"%PDF") and mime == "application/pdf" and expiry == 3600
    assert client.files.deleted == ["file_1"]  # cleaned up after use


def test_content_from_ai_opt_out_sites_is_never_sent():
    kl = "https://new.kenyalaw.org/akn/ke/bill/senate/2026-09-22/x/eng@2026-09-22"
    repo.upsert_item("bills", {"id": "k1", "title": "The Social Protection (Amendment) Bill, 2026",
                               "status": "published", "source_url": kl, "document_url": None,
                               "raw_text": "Some text copied from Kenya Law. " * 10})
    client = FakeClient([])
    stats = summariser.run_summarisation(client=client)
    assert stats["bills"].skipped == 1 and client.beta.messages.calls == []
    assert summariser.ai_input_allowed({"origin": "curated", "source_url": kl, "raw_text": "x"})
