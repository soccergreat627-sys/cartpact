"""A second order supplies an address, never a second write target."""
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from agents.retail_agenda import bind, reconcile
from agents.retail_clauses import shipping, supplement
from agents.retail_dispatch import TOOLS, _schedule
from agents.retail_plan import apply_ops
from mcp_tools import retail_store
from memory.retail_session import SessionBoard
from test_retail_agenda import X, Y, Z, goal, shop


REQUEST = f"Change shipping address for order {X} to the same as order {Z}."
OWNER = "example_customer"


@pytest.fixture(autouse=True)
def enable_v4(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", "1")


@pytest.fixture
def session():
    orders = shop()
    for n, order in enumerate(orders.values(), 1):
        order.update(user_id=OWNER, address=dict(
            address1=f"{n} Test Street", address2="Apt 2" if n == 1 else "",
            city="Dallas", state="TX", zip="75202", country="USA",
        ))
    req = SimpleNamespace(message=REQUEST, retail_user_id=OWNER, retail_pending=[], initial_pending=[])
    board = SimpleNamespace(orders=orders, owner=OWNER, work=[], audit={}, route="model")
    return req, board


def check_no_step(req, board, goals=None):
    if goals is None:
        goals = [goal("modify_address", X, req.message)]
    assert not supplement({}, {}, req.message, board.orders).get("add")
    assert shipping(req, board, goals) is None


def test_off_by_default(session, monkeypatch):
    monkeypatch.delenv("ORDERWEAVE_FLOW_V4")
    check_no_step(*session)


@pytest.mark.parametrize("message", [
    REQUEST,
    f"Please change the shipping address for order {X} to match the address of order {Z}.",
    f"I'd like to update my delivery address on {X} to be the same as the one on {Z}.",
    f"Would you please set the address of my order {X} to match that of order {Z}?",
    f"Could you please ship order {X} to the same address as my order {Z}?",
    f"Use the shipping address on order {Z} for order {X}.",
    f"Copy the address from order {Z} to {X}.",
    f"I want the shipping address on order {X} to match the one on order {Z}.",
    f"For order {X}, please change the shipping address to that of order {Z}.",
    f"Use the same address as order {Z} for order {X}.",
    f"For order {X} use the same delivery address as order {Z}.",
    REQUEST.lower().replace("#", ""),
])
def test_from_request_to_single_preview(session, message):
    req, board = session
    req.message = message
    orders = deepcopy(board.orders)
    ops = supplement({}, {}, message, board.orders)
    assert len(ops["add"]) == 1
    assert ops["add"][0]["quote"] == message
    out = apply_ops({}, ops, message, "", 1, 0)
    assert not out["rejected"]
    plan = out["plan"]
    bind(req, board, plan, {1: message})
    board.work = reconcile(plan, board, 1)
    assert [(g["order_id"], g["kind"], g["status"]) for g in plan["goals"]] == [(X, "modify_address", "open")]
    step = shipping(req, board, plan["goals"])
    expected = dict(order_id=X, **orders[Z]["address"])
    assert step == (plan["goals"][0], X, "modify_address", expected, "ready")
    _schedule(req, board, plan, [step])
    assert req.preview_steps == [(TOOLS["modify_address"], expected)]
    assert board.route == "task_previews" and not hasattr(req, "commit_steps")
    assert board.orders == orders
    assert plan["goals"][0]["status"] == "open"


def test_multiple_suggestions_use_only_explicit_target(session):
    req, board = session
    req.message = REQUEST.replace(Z, Y)
    proposals = dict(add=[dict(kind="modify_address", order_id=k, quote=req.message)
                          for k in (None, Y, X)])
    original = deepcopy(proposals)
    ops = supplement(proposals, {}, req.message, board.orders)
    assert [(g["kind"], g["order_id"]) for g in ops["add"]] == [("modify_address", X)]
    assert proposals == original
    goals = [goal("modify_address", X)]
    assert not supplement(proposals, {"goals": goals}, req.message, board.orders)["add"]
    board.orders[Y]["address"]["extra"] = "unrelated"
    step = shipping(req, board, goals)
    assert step[3]["address1"] == board.orders[Y]["address"]["address1"]
    assert "extra" not in step[3]


def test_copy_request_cannot_drop_cancel_or_link_the_source(session):
    req, board = session
    cancel = goal("cancel", X)
    unresolved = goal("modify_address", None)
    suggestions = dict(
        drop=[dict(id=cancel["id"], quote=req.message)],
        link=[dict(id=unresolved["id"], order_id=Z)],
        add=[dict(kind="modify_address", order_id=Z, quote=req.message)],
    )
    plan = {"goals": [cancel, unresolved]}
    ops = supplement(suggestions, plan, req.message, board.orders)
    assert ops == dict(add=[], drop=[], link=[])
    assert apply_ops(plan, ops, req.message, "", 2, 0)["plan"]["goals"] == [cancel, unresolved]


def test_store_prepares_one_preview_without_changing_either_order(session, tmp_path, monkeypatch):
    req, fixture = session
    user = dict(user_id=OWNER, email="example@example.com", orders=list(fixture.orders),
                address=fixture.orders[Y]["address"], payment_methods={})
    seed = dict(users={OWNER: user}, orders=fixture.orders, products={})
    path = tmp_path / "example.json"
    path.write_text(json.dumps(seed), encoding="utf-8")
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in seed.items()})
    store = retail_store.RetailStore(tmp_path / "example.db", path, sha256(path.read_bytes()).hexdigest(), "en")
    board = SessionBoard(store, ("app", "chat"), OWNER)
    store.begin_turn(*board.session)
    assert store.find_user_by_email(*board.session, user["email"])["success"]
    board.refresh()
    ops = supplement({}, {}, req.message, board.orders)
    plan = apply_ops({}, ops, req.message, "", 1, 0)["plan"]
    board.work = reconcile(plan, board, 1)
    _schedule(req, board, plan, [shipping(req, board, plan["goals"])])
    before = store.business_snapshot()
    tool, args = req.preview_steps[0]
    result = store.write_action(*board.session, tool, args, "")
    assert result["action_status"] == "pending_confirmation"
    pending = store.active_pending(*board.session)
    assert [(p["order_id"], p["kind"], p["status"]) for p in pending] == [(X, "modify_address", "prepared")]
    assert pending[0]["args"] == dict(order_id=X, **fixture.orders[Z]["address"])
    assert store.business_snapshot() == before


@pytest.mark.parametrize("message", [
    "Don't " + REQUEST, "Can I " + REQUEST, "Maybe " + REQUEST, "If it's free, " + REQUEST,
    REQUEST + " Only if it's free.", REQUEST + " Wait!", REQUEST + " Cancel that.",
    REQUEST + f" Actually, use {Y} instead.",
    REQUEST.replace(Z, f"{Y} or {Z}"), REQUEST.replace(X, f"{X} and {Y}"),
    REQUEST.replace(Z, X), REQUEST.replace(Z, "#W2223334"),
    REQUEST.replace("shipping", "default"), REQUEST.replace("shipping", "billing"),
    REQUEST.replace("as order", "as my friend's order"), REQUEST.replace("shipping", "my wife's shipping"),
    REQUEST.replace("Change", "Can you tell me how to change"),
    f"Ship order {X} to match order {Z}.", f"Use the same shipping address for {X} and {Z}.",
    f"Do orders {X} and {Z} have the same shipping address?",
])
def test_no_scope_for_non_explicit_or_mixed_request(session, message):
    req, board = session
    req.message = message
    check_no_step(req, board)


def test_no_copy_when_only_a_separate_cancellation_or_unresolved_address_is_recognized(session):
    req, board = session
    req.message = REQUEST + f" Also cancel order {X}."
    additions = supplement({}, {}, req.message, board.orders)["add"]
    assert [g["kind"] for g in additions] == ["cancel"]
    assert not shipping(req, board, [goal("modify_address", X)])
    req.message = REQUEST.replace("order " + Z, "my last order")
    assert not shipping(req, board, [goal("modify_address", X)])


@pytest.mark.parametrize("key", [X, Z])
@pytest.mark.parametrize("patch", [
    dict(status="cancelled"), dict(order_id=Y), dict(user_id="other"), dict(user_id=""),
    dict(address=None), dict(items=None), dict(items=[]),
])
def test_incomplete_or_unowned_order(session, key, patch):
    req, board = session
    board.orders[key].update(patch)
    check_no_step(req, board)


@pytest.mark.parametrize("key", [X, Z])
@pytest.mark.parametrize("field", ["address1", "address2", "state", "zip", "city", "country"])
def test_all_address_fields_required(session, key, field):
    req, board = session
    del board.orders[key]["address"][field]
    check_no_step(req, board)


def test_no_op_and_historical_target(session):
    req, board = session
    board.orders[X]["status"] = "delivered"
    check_no_step(req, board)
    board.orders[X]["status"] = "pending"
    board.orders[X]["address"] = dict(board.orders[Z]["address"])
    check_no_step(req, board)


@pytest.mark.parametrize("other", [
    goal("cancel", X), goal("cancel", Z), goal("cancel", None),
    goal("modify_address", Z), goal("modify_address", None),
    dict(goal("modify_address", X), status="done"),
    dict(goal("modify_address", X), status="awaiting_confirmation"),
])
def test_conflicting_or_completed_goals(session, other):
    req, board = session
    assert not supplement({}, {"goals": [other]}, req.message, board.orders)["add"]
    assert not shipping(req, board, [goal("modify_address", X), other])


def test_preview_requires_one_unblocked_open_goal_and_current_binding(session):
    req, board = session
    goals = [goal("modify_address", X, req.message)]
    for bad in ([], goals * 2, [goal("modify_address", Y)], [dict(goals[0], status="done")]):
        assert not shipping(req, board, bad)
    for patch in ({"retail_pending": [{}]}, {"initial_pending": [{}]},
                  {"retail_user_id": "other"}, {"retail_user_id": None}):
        assert not shipping(SimpleNamespace(**{**vars(req), **patch}), board, goals)
    board.owner = "not_bound"
    assert not shipping(req, board, goals)
    board.owner = OWNER
    board.work = [dict(order_id=X, kind="modify_address", state="blocked")]
    assert not shipping(req, board, goals)
