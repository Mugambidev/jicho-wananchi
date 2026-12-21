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


class FakeClient:
    def __init__(self, responses):
        self.beta = SimpleNamespace(messages=FakeMessages(responses))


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
