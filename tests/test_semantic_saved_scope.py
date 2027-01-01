"""Copy a profile address, never edit the source."""
import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from agents.semantic_address_scope import address_scope, address_target
from agents.semantic_grounding import verified_destination
from agents.semantic_parameters import draft_address, hydrate, saved_destination
from agents.semantic_plan import Proposal
from agents.v9_plan import Request
from agents.v10_plan import Agenda
from mcp_tools import retail_store
from test_semantic_candidates import Discovery
from test_v7_controller import A, B, C, EMAIL, FOREIGN, OWNER, SESSION, YES, seed


@pytest.fixture
def data():
    snapshot = seed()
    snapshot["orders"][A]["address"] = dict(address1="21 Oak Lane", address2="", city="Denver",
                                            state="CO", zip="80202", country="USA")
    return snapshot


@pytest.fixture
def world(data):
    return SimpleNamespace(orders=data["orders"], user=data["users"][OWNER])


REQUEST = f"For order {A}, use the Boston address from my profile to replace the current Denver, CO address."


@pytest.mark.parametrize("text", [
    REQUEST,
    f"Please copy the address from my account for order {A}.",
    f"Use the Boston address from my profile to replace the Denver address for order {A}.",
])
def test_source_is_not_a_target(world, text):
    assert address_target([text], world.orders) == A
    assert address_scope("modify_user_address", "", [text], world.orders)
    assert not address_scope("modify_address", A, [text], world.orders)
    task = Proposal(action="modify_address", order=A, quote=text, address_from="profile")
    assert verified_destination(task, world.orders, world.user) == world.user["address"]
    assert not saved_destination(world, text, B)
    assert not saved_destination(world, text, "")


@pytest.mark.parametrize("text", [
    REQUEST.replace("Boston", "Miami"),
    REQUEST.replace("Denver", "Chicago"),
    REQUEST.replace("CO", "TX"),
    REQUEST.replace("use", "do not use"),
    REQUEST.replace("Boston", "Boston 99999"),
    REQUEST.replace("Boston", "Boston or Denver"),
    REQUEST.replace("Boston", "Boston Suite 21"),
    REQUEST + " Only if it won't delay delivery.",
    REQUEST + " Do not use my profile.",
    REQUEST + " I don't want to change this order or my profile.",
    REQUEST + f" Also send {B} to this address.",
    REQUEST.replace(A, FOREIGN),
    REQUEST.replace(A, C),
])
def test_unverified_reference_cannot_copy(world, text):
    for key in (A, FOREIGN, C):
        assert not saved_destination(world, text, key)


def test_profile_copy_revalidates_source_before_preview(world):
    task = Request("r1", "modify_address", A, 1)
    plan = Agenda(OWNER, evidence={"1": REQUEST}, tasks=[task], slot="address", focus=task.key)
    hydrate(plan, world, {}, REQUEST, {})
    assert draft_address(world, task, task.lines()) == world.user["address"]
    world.user["address"] = dict(world.user["address"], address1="44 New Way")
    assert not draft_address(world, task, task.lines())


def test_profile_exclusion_and_copy_only_preview_shipping(data, tmp_path, monkeypatch):
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in data.items()})
    source = tmp_path / "seed.json"
    source.write_bytes(json.dumps(data).encode())
    db = retail_store.RetailStore(tmp_path / "seed.sqlite", source, language="en",
                                 expected_seed_sha256=sha256(source.read_bytes()).hexdigest())
    client = Discovery(db)
    client.say("I have several requests about my orders.")
    client.say(EMAIL)
    client.say(f"Change the shipping address for {A}. I don't need to change my profile address.")
    assert not db.active_pending(*SESSION)
    assert {t.action for t in client.plan().active()} == {"modify_address"}
    client = Discovery(db)
    shown = client.say(REQUEST + " I don't need changes to other orders or my profile.")
    op = client.preview(shown)
    assert op["kind"] == "modify_address" and op["order_id"] == A
    assert not client.receipts()
    assert db.business_snapshot()["orders"][A]["address"] == data["orders"][A]["address"]
    client.say(YES)
    assert client.receipts() == [op["op_id"]]
    assert not db.active_pending(*SESSION) and not client.plan().active()
    after = db.business_snapshot()
    assert after["orders"][A]["address"] == data["users"][OWNER]["address"]
    assert after["users"][OWNER] == data["users"][OWNER]
