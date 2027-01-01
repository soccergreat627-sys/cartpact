"""Reference checks for universal address scope, without network or oracle input."""

import pytest

from agents.semantic_plan import Proposal, Turn
from agents.semantic_queue import Worklist
from agents.semantic_universal import universal_destinations
from agents.transaction_queue import schedule

A, B, C, SOURCE, FOREIGN = "#W1234567", "#W7654321", "#W5555555", "#W5555566", "#W6666666"
REQUEST = "Please change the address for all my pending orders and my default address to Denver, CO."


def test_universal_preview_and_restart_require_one_approval_per_target(tmp_path, monkeypatch):
    import json
    from hashlib import sha256
    from mcp_tools import retail_store
    from test_semantic_controller import Desk
    import test_v7_controller as sample

    data = sample.seed()
    data["orders"][sample.C]["address"] = address("Denver", "CO", "33 Birch Road", "80202")
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in data.items()})
    source = tmp_path / "addresses.json"
    source.write_bytes(json.dumps(data).encode())
    db = retail_store.RetailStore(tmp_path / "addresses.sqlite", source, language="en",
                                 expected_seed_sha256=sha256(source.read_bytes()).hexdigest())
    desk = Desk(db)
    desk.turn(sample.EMAIL, dict(intent="clarify"))
    out = desk.turn(REQUEST)
    assert out.response_guard["tx_audit"]["universal_targets"] == 3
    assert {t.order for t in desk.plan().active()} == {sample.A, sample.B, ""}
    committed = []
    for _ in range(3):
        pending = desk.preview(out)
        assert "33 Birch Road" in pending["display_text"]
        assert desk.receipts() == committed
        desk = Desk(db)
        out = desk.turn(sample.YES)
        committed.append(pending["op_id"])
        assert desk.receipts() == committed
    assert not desk.plan().active() and not db.active_pending(*sample.SESSION)


def address(city, state, street, zipcode):
    return dict(city=city, state=state, address1=street, address2="", country="USA", zip=zipcode)


@pytest.fixture
def snapshot():
    home = address("Boston", "MA", "21 Oak Street", "02111")
    new = address("Denver", "CO", "33 Birch Road", "80202")
    user = dict(user_id="customer", orders=[A, B, C, SOURCE], address=home.copy())
    orders = {k: dict(order_id=k, user_id=user["user_id"], status="pending", items=[], address=home.copy())
              for k in user["orders"]}
    orders[C].update(status="delivered")
    orders[SOURCE].update(status="processed", address=new)
    orders[FOREIGN] = dict(orders[SOURCE], user_id="another", order_id=FOREIGN, status="pending")
    return orders, user


@pytest.mark.parametrize("text, profile", [
    (REQUEST, True),
    ("Update the shipping addresses for both pending orders to Denver.", False),
    ("Could you please update the address on all pending orders and my profile to Denver, CO?", True),
    ("I want to change the address for all pending orders to Denver, CO. Thanks!", False),
    (REQUEST + " But I don't want to specify which order contains the Denver, CO address.", True),
    ("I can't provide the order number. " + REQUEST, True),
])
def test_all_pending_is_one_scope_with_distinct_tickets(snapshot, text, profile):
    orders, user = snapshot
    result = universal_destinations(text, orders, user)
    assert set(result) == ({A, B, ""} if profile else {A, B})
    assert all(a == orders[SOURCE]["address"] for a in result.values())
    work = Worklist(user["user_id"])
    for target, addr in result.items():
        change = Proposal(action="modify_address" if target else "modify_user_address", order=target, quote=text)
        work.apply(Turn(tasks=[change]), orders, [text], saved_destination=addr)
    assert {t.order for t in schedule(work)} == set(result)
    assert all(not t.operation and t.state == "open" for t in work.tasks)
    result[A]["city"] = "Changed"
    assert result[B]["city"] == orders[SOURCE]["address"]["city"] == "Denver"


@pytest.mark.parametrize("text", [
    "Do not " + REQUEST,
    "If possible, " + REQUEST,
    "I might " + REQUEST,
    "Please keep the address for all pending orders unchanged.",
    REQUEST + " Except the most recent one.",
    REQUEST + " But not the account.",
    REQUEST + " Also cancel my pending orders.",
    REQUEST + " Change my payment card too.",
    REQUEST + " Use Boston instead.",
    REQUEST + " Do it only if there is no fee.",
    REQUEST + " But wait.",
    REQUEST + " I mean the order " + FOREIGN,
    REQUEST.replace("Denver", "Boston or Denver"),
    REQUEST.replace("CO", "TX"),
    REQUEST.replace("Denver", "New York"),
    REQUEST.replace("all my", "some of my"),
    REQUEST.replace("pending", "delivered"),
    REQUEST.replace("pending", "other pending"),
    REQUEST.replace("orders", "orders except the tablet"),
    REQUEST.replace("and my", "or my"),
    REQUEST.replace("Denver, CO", "my default address"),
    REQUEST.replace("Denver, CO", "Denver, 90000"),
])
def test_no_partial_expansion_on_ambiguity(snapshot, text):
    assert universal_destinations(text, *snapshot) == {}


def test_saved_city_must_resolve_to_one_distinct_address(snapshot):
    orders, user = snapshot
    orders[C]["address"] = dict(orders[SOURCE]["address"])
    assert len(universal_destinations(REQUEST, orders, user)) == 3
    orders[C]["address"]["address2"] = "Unit 4"
    assert not universal_destinations(REQUEST, orders, user)


@pytest.mark.parametrize("case", ["missing", "foreign", "bad_key", "not_in_account", "both_mismatch"])
def test_scope_requires_complete_owned_snapshot(snapshot, case):
    orders, user = snapshot
    text = REQUEST
    if case == "missing":
        del orders[A]
    elif case == "foreign":
        orders[SOURCE]["user_id"] = "unrelated"
    elif case == "bad_key":
        orders[B]["order_id"] = A
    elif case == "not_in_account":
        user["orders"].remove(B)
    else:
        orders[C]["status"] = "pending"
        text = REQUEST.replace("all my", "both")
    assert not universal_destinations(text, orders, user)
