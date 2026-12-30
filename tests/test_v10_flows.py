"""Exercise the V10 route through RetailService, including SQLite and confirmation."""

import asyncio
import copy

import pytest

from agents.v8_semantics import World
from agents.v8_settlement import _describe
from agents.v9_plan import Request
from agents.v10_destination import resolve
from agents.v10_plan import Agenda, compile_turn, clear_reason
from test_v7_controller import A, B, C, APPROVE, FOREIGN, SESSION, OWNER, YES, shop, seed
from test_v8_controller import SemanticShop


class Storefront(SemanticShop):
    def turn(self, text, *, goals=(), category="ambiguous", picks=None):
        self.category = category
        self.proposals = {"goals": goals}
        self.picks = picks or {}
        reply = asyncio.run(self.service.handle_turn(text, *SESSION))
        assert reply.success and reply.response_guard["v7"]["path"] == "v10", reply.response
        return reply

    def plan(self):
        return Agenda.restore(self.store.request_plan(*SESSION)[0], OWNER)


@pytest.fixture
def desk(shop, monkeypatch):
    for key in ["V8", "V9", "V10"]:
        monkeypatch.setenv("ORDERWEAVE_" + key, "1")
    return Storefront(shop.store)


@pytest.fixture
def account():
    s = seed()
    u = s["users"][OWNER]
    w = World({k: copy.deepcopy(s["orders"][k]) for k in u["orders"]}, u)
    w.orders[B]["address"].update(address1="7 Wren Street", city="New York", state="NY", zip="10001")
    w.orders[B]["items"][0].update(name="Fountain Pen", product_id="9010000000", item_id="1900000000")
    return w


def schedule(w, line, goals=()):
    p = Agenda(OWNER, evidence={"1": line})
    compile_turn(p, w, {"goals": list(goals)}, line)
    return p


@pytest.mark.parametrize(
    "second", ["No, please do not proceed.", "Do not change the delivery address.", "Please hold off."]
)
def test_no_inferred_permission(desk, second):
    before = desk.store.business_snapshot()
    desk.preview(desk.start(f"Change the shipping address on {A} to 15 Cedar Street, Denver, CO, 80202."))
    desk.turn(second, category="explicit_reject")
    desk.unchanged(before)


def test_restated_approved_destination_reaches_store(desk):
    addr = "15 Cedar Street, Denver, CO, 80202"
    first = desk.preview(desk.start(f"Change the shipping address on {A} to {addr}."))
    desk = Storefront(desk.store)
    raw = f"Yes, please proceed with the address change for order {A} to my new address: {addr}."
    desk.turn(raw, category=APPROVE)
    assert desk.receipts() == [first["op_id"]]
    assert desk.plan().tasks[0].state == "done"
    assert any(m["content"] == raw for m in desk.store.visible_history(*SESSION, full=True))
    desk.turn(YES, category=APPROVE)
    assert desk.receipts() == [first["op_id"]]


@pytest.mark.parametrize("category", ["ambiguous", None, "explicit_reject"])
def test_repeat_is_not_approval(desk, category):
    addr = "15 Cedar Street, Denver, CO, 80202"
    desk.preview(desk.start(f"Change the shipping address on {A} to {addr}."))
    desk.turn(
        f"Yes, please proceed with the address change for order {A} to my new address: {addr}.",
        category=category,
    )
    assert not desk.receipts()


def test_change_in_address_is_not_approval(desk):
    desk.preview(desk.start(f"Change the shipping address on {A} to 15 Cedar Street, Denver, CO, 80202."))
    desk.turn(
        f"Yes, please proceed with the address change for order {A} to my new address: 51 Cedar Street, Denver, CO, 80202.",
        category=APPROVE,
    )
    assert not desk.receipts()


def test_intake_then_two_writes_across_restart(desk):
    response = desk.start("I have a couple of things to sort out with my orders.")
    assert all(k in response.response for k in (A, B, C)) and FOREIGN not in response.response
    assert not desk.receipts()
    first = desk.preview(
        desk.turn(f"Cancel {A} by mistake. Please cancel {B} because it is no longer needed.")
    )
    desk = Storefront(desk.store)
    second = desk.preview(desk.turn(YES, category=APPROVE))
    assert {first["order_id"], second["order_id"]} == {A, B}
    assert desk.receipts() == [first["op_id"]]
    desk.turn(YES, category=APPROVE)
    assert desk.receipts() == [first["op_id"], second["op_id"]]


def test_earlier_only_targets_stay_scoped(account):
    p = schedule(
        account, "Please cancel all the pending orders I mentioned. The ones for the fountain pen."
    )
    assert [(t.action, t.order) for t in p.active()] == [("cancel", B)]


def test_mentioned_without_grounding_is_not_every_order(account):
    p = schedule(account, "Please cancel all the pending orders I mentioned.")
    assert not p.active()


def test_count_and_list(account):
    item = account.orders[C]["items"][0]
    account.orders[C]["items"] += [
        copy.deepcopy(item),
        dict(item, name="Notebook", product_id="2750000000", item_id="2750000001"),
    ]
    p = schedule(account, f"Please return both travel mugs from order {C}.")
    assert p.active()[0].items == [item["item_id"]] * 2


def test_order_qualified_copy(account):
    p = schedule(account, f"Please change the address on {A} to be the same as order {B}.")
    (t,) = p.active()
    assert t.order == A and resolve(account, t, t.lines()) == account.orders[B]["address"]


def test_scoped_location_and_variant(account):
    p = schedule(
        account,
        f"Please change the travel mug on {A} to blue. And I need to change the shipping address for that same order to my New York address.",
    )
    assert {(t.action, t.order) for t in p.active()} == {("modify_items", A), ("modify_address", A)}
    addr = next(t for t in p.active() if t.action == "modify_address")
    assert resolve(account, addr, addr.lines()) == account.orders[B]["address"]


@pytest.mark.parametrize(
    "line",
    [
        "Change the address to my New York address.",
        "Ship to New York, NY 10001.",
        "Please update the shipping address to match order " + B + ".",
    ],
)
def test_unique_source(account, line):
    r = Request("s", "modify_address", A, 1)
    assert resolve(account, r, [line]) == account.orders[B]["address"]


@pytest.mark.parametrize(
    "line",
    [
        "Change the address to my New York address.",
        "The old address was in New York.",
        "Use my location in New York or Boston.",
        "Do not change the address to New York.",
        "Use the address from order " + FOREIGN + ".",
        "Change the address to my New York location 10014.",
    ],
)
def test_no_ambiguous_copy(account, line):
    account.orders[C]["address"] = dict(account.orders[B]["address"], address2="Unit 8")
    r = Request("s", "modify_address", A, 1)
    assert resolve(account, r, [line]) is None


@pytest.mark.parametrize(
    "text,why",
    [
        ("It's no longer needed. I won't need the bag, tent, or stove anymore.", "no longer needed"),
        ("No longer needed or ordered by mistake?", ""),
        ("I no longer have a need for these items.", "no longer needed"),
        ("If it is no longer needed, I might cancel.", ""),
    ],
)
def test_reason(text, why):
    assert (clear_reason(text) or "") == why


def test_checked_totals():
    text = _describe([1843, -1012], itemized=True)
    assert "$8.31" in text and "$18.43" in text and "$10.12" in text and "unverified" in text
