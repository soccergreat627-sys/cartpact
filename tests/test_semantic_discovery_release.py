"""Scope is an item-list decision. It cannot authorize a transaction."""
from hashlib import sha256
import json

import pytest

from agents.semantic_candidates import restore, reviewed_basket
from agents.v8_semantics import World
from mcp_tools import retail_store
from test_semantic_candidates import Discovery, customer
from test_v7_controller import A, B, EMAIL, OWNER, SESSION, YES, seed, shop


@pytest.fixture
def reviewing(tmp_path, monkeypatch):
    data = seed()
    item = dict(data["orders"][A]["items"][0], item_id="2000000001", name="Beach Towel")
    data["orders"][A]["items"].append(item)
    data["orders"][A]["payment_history"][0]["amount"] = 40.0
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in data.items()})
    source = tmp_path / "review.json"
    source.write_bytes(json.dumps(data).encode())
    db = retail_store.RetailStore(tmp_path / "review.sqlite", source, language="en",
                                 expected_seed_sha256=sha256(source.read_bytes()).hexdigest())
    desk = Discovery(db)
    desk.say("I have a couple of requests about orders.")
    desk.say(EMAIL)
    out = desk.say(f"First, I have a couple of changes to make on order {A}. "
                   f"Change the Travel Mug on {A} to blue using my original payment method.")
    assert out.response_guard["tx_audit"]["slot"] == "review", out.response
    return desk, World(data["orders"], data["users"][OWNER])


def review(desk, text):
    return {"goals": [], "item_review": {"key": desk.plan().focus, "items": ["A1"], "quote": text}}


def test_list_review_survives_restart_without_implying_order_consent(reviewing):
    desk, _ = reviewing
    text = "Everything on that list looks right. I don't want to add or remove anything."
    other = Discovery(desk.store)
    out = other.say(text, review(desk, text))
    assert out.response_guard["tx_audit"]["reviewed"]
    assert not other.receipts()
    assert other.plan().slot == "preflight", out.response
    pending = other.preview(other.say("Keep this address."))
    assert pending["kind"] == "modify_items" and not other.receipts()
    other.say(YES)
    assert other.receipts() == [pending["op_id"]]


def test_unresolved_review_offers_a_short_list_only_reply(reviewing):
    desk, _ = reviewing
    out = desk.say("I am not sure if this is enough.")
    assert out.response_guard["tx_audit"]["review_requested"]
    assert "only checks the list" in out.response
    assert not desk.store.active_pending(*SESSION) and not desk.receipts()


@pytest.mark.parametrize("patch", [
    {"key": "different"}, {"quote": "invented"}, {"items": ["A2"]},
    {"items": ["A1", "A1"]}, {"items": ["B1"]}, {"items": [None]},
    {"items": ["A1"], "approved": True},
])
def test_review_must_bind_full_scope_to_current_turn(reviewing, patch):
    desk, world = reviewing
    text = "Looks good to me, the whole list is there."
    result = review(desk, text)
    result["item_review"].update(patch)
    assert not reviewed_basket(restore(desk.plan()), world, result, text)


@pytest.mark.parametrize("text", [
    f"I meant the other order {B}.", "Please add the Beach Towel.", "I decline.",
])
def test_contradictory_basket_review_does_not_select_items(reviewing, text):
    desk, world = reviewing
    assert not reviewed_basket(restore(desk.plan()), world, review(desk, text), text)


def test_clear_cancellation_can_preview_while_another_order_needs_an_address(customer):
    result = customer.say(f"Change the shipping address on {A}. Cancel {B} because it was ordered by mistake.")
    assert customer.preview(result)["order_id"] == B
    assert result.response_guard["tx_audit"]["partial_preview"]
    assert A in result.response and "address" in result.response.lower()
    assert not customer.receipts()
    followup = customer.say(YES)
    assert len(customer.receipts()) == 1
    assert followup.response_guard["tx_audit"]["slot"] == "address"
    assert not customer.store.active_pending(*SESSION)
