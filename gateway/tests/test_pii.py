import json
import logging
import time

import pytest
from conftest import chat, new_key

from app.pipeline.guardrails.pii import Redactor, find_pii, redact_text


@pytest.mark.parametrize("text,kind", [
    ("call 9876543210 now", "PHONE"),
    ("call +91 98765 43210 now", "PHONE"),
    ("call +91-9876543210", "PHONE"),
    ("call 098765-43210", "PHONE"),
    ("call 0091 9876543210", "PHONE"),
    ("call 987 654 3210", "PHONE"),
    ("mail deepak.sain+refunds@tomato.co.in pls", "EMAIL"),
    ("aadhaar 2345 6789 0123", "AADHAAR"),
    ("aadhaar 1234-5678-9012", "AADHAAR"),
    ("aadhaar 234567890123", "AADHAAR"),
    ("pan ABCDE1234F", "PAN"),
    ("pan abcde1234f", "PAN"),
    ("मेरा नंबर ९८७६५४३२१० है", "PHONE"),                 # Devanagari digits
    ("मेरा आधार २३४५ ६७८९ ०१२३ है", "AADHAAR"),
])
def test_detects(text, kind):
    spans = find_pii(text)
    assert [s[2] for s in spans] == [kind], spans


@pytest.mark.parametrize("text", [
    "order ORD12345 for ₹450 on 2026-12-23",
    "refund id 12345678, amount 1999",
    "invoice 20261223",
    "call 5876543210",                       # Indian mobiles start 6-9
    "my code is ABCDE12345",                  # not PAN shape
    "123456789012",                           # contiguous 12 digits starting with 1: not Aadhaar
])
def test_no_false_positives(text):
    assert find_pii(text) == []


def test_placeholders_are_consistent_and_numbered():
    r = Redactor()
    out = r.text("Phone 98765 43210 or +91 9876543210; alt 9123456780; mail a@b.com")
    assert out == "Phone [PHONE_1] or [PHONE_1]; alt [PHONE_2]; mail [EMAIL_1]"
    assert r.counts == {"phone": 3, "email": 1}


def test_hindi_sentence_keeps_text():
    out = redact_text("ग्राहक का ईमेल ravi@example.com और फ़ोन ९८७६५४३२१० है")
    assert out == "ग्राहक का ईमेल [EMAIL_1] और फ़ोन [PHONE_1] है"


RAW = {"9876543210", "deepak@example.com", "2345 6789 0123", "ABCDE1234F", "98765"}


def _assert_clean(blob: str):
    for v in RAW:
        assert v not in blob, f"raw PII {v!r} leaked"


def test_redacted_before_provider_all_roles(make_client, upstream):
    c = make_client()
    msgs = [
        {"role": "system", "content": "Support agent. Escalation contact deepak@example.com"},
        {"role": "user", "content": [{"type": "text", "text": "I'm 9876543210, PAN ABCDE1234F"}]},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "t1", "type": "function", "function": {
            "name": "lookup", "arguments": json.dumps({"phone": "9876543210"})}}]},
        {"role": "tool", "tool_call_id": "t1", "content": '{"aadhaar": "2345 6789 0123", "name": "Ravi"}'},
    ]
    r = c.post("/v1/chat/completions", headers=new_key(c), json={"model": "gpt-4o-mini", "messages": msgs})
    assert r.status_code == 200
    sent = upstream.calls[-1][1]
    _assert_clean(json.dumps(sent))
    assert sent["messages"][1]["content"][0]["text"] == "I'm [PHONE_1], PAN [PAN_1]"
    assert json.loads(sent["messages"][2]["tool_calls"][0]["function"]["arguments"]) == {"phone": "[PHONE_1]"}
    assert "[AADHAAR_1]" in sent["messages"][3]["content"] and "Ravi" in sent["messages"][3]["content"]
    assert r.headers["x-tomato-pii-redacted"] == "aadhaar=1,email=1,pan=1,phone=2"


def test_redacted_for_anthropic_too(make_client, upstream):
    c = make_client()
    r = chat(c, new_key(c), model="claude-haiku-4-5",
             messages=[{"role": "user", "content": "email me at deepak@example.com"}])
    assert r.status_code == 200
    sent = upstream.calls[-1][1]
    assert upstream.calls[-1][0] == "api.anthropic.com"
    _assert_clean(json.dumps(sent))


def test_traces_contain_no_pii(make_client, upstream):
    c = make_client()
    upstream.openai_replies = ["Sure, we will call 9876543210 shortly"]   # model output with PII
    chat(c, new_key(c), messages=[{"role": "user", "content": "Call me on 9876543210, Aadhaar 2345 6789 0123"}])
    time.sleep(0.05)
    ev = list(c.store.streams["tomato:traces"])[-1]
    blob = json.dumps(ev)
    _assert_clean(blob)
    assert ev["pii"] == {"aadhaar": 1, "phone": 1}
    assert ev["input_preview"] == "Call me on [PHONE_1], Aadhaar [AADHAAR_1]"
    assert "[PHONE_1]" in ev["output_preview"]


def test_streaming_trace_preview_redacted(make_client, upstream):
    c = make_client()
    r = chat(c, new_key(c), stream=True, messages=[{"role": "user", "content": "mail deepak@example.com"}])
    assert r.status_code == 200 and r.headers["x-tomato-pii-redacted"] == "email=1"
    time.sleep(0.05)
    _assert_clean(json.dumps(list(c.store.streams["tomato:traces"])[-1]))


def test_blocked_topic_checked_after_redaction(make_client, upstream):
    c = make_client()
    h = new_key(c, blocked_topics=["gambling"])
    r = chat(c, h, messages=[{"role": "user", "content": "9876543210 wants casino tips"}])
    assert r.status_code == 400 and upstream.calls == []
    time.sleep(0.05)
    _assert_clean(json.dumps(list(c.store.streams["tomato:traces"])[-1]))


def test_log_records_are_scrubbed():
    from app.telemetry.log_redaction import RedactingFilter
    rec = logging.LogRecord("x", logging.INFO, __file__, 1, "user %s sent %s", ("9876543210", "a@b.com"), None)
    RedactingFilter().filter(rec)
    assert rec.getMessage() == "user [PHONE_1] sent [EMAIL_1]"