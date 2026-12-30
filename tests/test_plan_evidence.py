"""Offline checks of the V4 planner contract and downstream validation."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from agents.retail_plan import apply_ops, empty_plan, extract
from agents.retail_plan_evidence import customer_clauses, resolve_evidence


@pytest.fixture(autouse=True)
def v4(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", "1")


def run_planner(message, ops, previous="", language="en"):
    sent = {}

    async def create(**kwargs):
        sent.update(json.loads(kwargs["messages"][0]["content"]))
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=json.dumps(ops))])

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    delta = asyncio.run(extract(client, "offline", empty_plan(), previous, message, language=language))
    return sent, apply_ops(empty_plan(), delta, message, previous, 1, 0)


def test_numbered_customer_evidence_only_and_business_status():
    a = "Return the $12.35 cable from #W1234567."
    b = "Please cancel #W2345678, ordered by mistake!"
    message = f"   {a}\r\n  {b}  "
    ops = {"add": [dict(kind="cancel", order_id="#W2345678", clause_id=2, status="done", approved=True),
                   dict(kind="return", order_id="#W1234567", clause_id=1)]}
    sent, out = run_planner(message, ops, previous="Cancel #W9999999.")
    assert sent["customer_clauses"] == [{"clause_id": 1, "text": a}, {"clause_id": 2, "text": b}]
    assert [g["quote"] for g in out["plan"]["goals"]] == [b, a]
    assert all(g["status"] == "open" and "approved" not in g for g in out["plan"]["goals"])


@pytest.mark.parametrize("index", [True, False, None, -1, 0, 2, 1.0, "1", {}, []])
def test_invalid_index_cannot_fall_back_to_a_quote(index):
    msg = "Cancel my order."
    _, out = run_planner(msg, dict(add=[dict(kind="cancel", clause_id=index, quote=msg)]))
    assert not out["accepted"] and out["rejected"][0]["reason"] == "quote_not_in_message"


@pytest.mark.parametrize("message", [
    "Yes, please.", "My email is contact@example.com.", "What happens if I cancel my order?",
    "I don’t want to cancel.", "Maybe cancel it.", "Cancel it. Wait, I changed my mind.",
    "What is your cancellation policy?", "Will I get a refund when I cancel?",
    "Cancel this order. Only if I get a full refund.", "Cancel my order " + "x" * 240,
])
def test_unrelated_uncertain_or_overlong_evidence_cannot_create_a_request(message):
    _, out = run_planner(message, dict(add=[dict(kind="cancel", clause_id=1)]), "Cancel this order.")
    assert not out["accepted"]


def test_no_staff_quote_wrong_clause_order_or_hallucinated_order():
    _, staff_only = run_planner("Cancel the order.", dict(add=[
        dict(kind="cancel", clause_id=1, order_id="#W1234567")
    ]), previous="Cancel order #W1234567?")
    assert not staff_only["accepted"]
    msg = "Cancel #W1234567. Return the chair from #W3456789."
    _, out = run_planner(msg, dict(add=[
        dict(kind="cancel", clause_id=1, order_id="#W3456789"),
        dict(kind="cancel", clause_id=2),
        dict(kind="cancel", clause_id=1, quote="Cancel my table order."),
        dict(kind="return", quote="Return your computer."),
        dict(kind="cancel", quote="Cancel #W1234567", order_id="#W123456"),
    ]), previous="Return your computer. Cancel my table order.")
    assert not out["accepted"]
    assert out["rejected"][-1]["reason"] == "order_not_in_dialogue"


def test_drop_requires_direct_evidence_and_links_are_unchanged():
    op = {"drop": [{"id": "R1", "clause_id": 1}], "link": [{"id": "R2", "order_id": "#W1234567"}]}
    assert not resolve_evidence(op, ["Okay."])["drop"][0]["quote"]
    resolved = resolve_evidence(op, customer_clauses("Never mind the return. My other order is #W1234567."))
    assert resolved["drop"][0]["quote"] == "Never mind the return."
    assert resolved["link"] == op["link"]
    assert "quote" not in op["drop"][0]


@pytest.mark.parametrize("flag,language", [("0", "en"), ("1", "zh"), ("false", "en"), ("1", "en")])
def test_legacy_quote_path_and_feature_gate(monkeypatch, flag, language):
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", flag)
    msg = "Please return the chair."
    sent, out = run_planner(msg, dict(add=[dict(kind="return", quote="return the chair")]), language=language)
    assert out["plan"]["goals"][0]["quote"] == "return the chair"
    assert ("customer_clauses" in sent) == (flag == "1" and language == "en")
