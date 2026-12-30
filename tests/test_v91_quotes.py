"""Offline quotes must never change a goal, submit anything, or cross account scope."""

from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents.v91_quotes import offer, options_or_conflict


ORDER = "#W1010101"
OWNER = "owner"


class Store:
    owner = OWNER

    def __init__(self):
        self.products = {}

    def bound_user_id(self, *session):
        return self.owner

    def get_product_details(self, user, session, pid):
        return {"success": True, "product": self.products[pid]}

    def line(self, pid, name, old, variants):
        stock = {}
        for code, price, color, *available in (old, *variants):
            stock[code] = dict(
                item_id=code,
                price=price,
                options=dict(color=color),
                available=available[0] if available else True,
            )
        self.products[pid] = dict(name=name, product_id=pid, variants=stock)
        return dict(item_id=old[0], price=old[1], name=name, product_id=pid, options=dict(color=old[2]))


def task(action, items, variants=None, state="open"):
    return NS(action=action, items=items, order=ORDER, state=state, variants=variants or {})


@pytest.fixture
def ctx():
    store = Store()
    cup = store.line(
        "cups",
        "Travel Mug",
        ("cup", 20.10, "black"),
        [
            ("white", 8, "white"),
            ("red", 15.08, "red"),
            ("gold", 25.32, "gold"),
            ("blue", 5, "blue", False),
        ],
    )
    lamp = store.line(
        "lights",
        "Desk Lamp",
        ("lamp", 70.12, "black"),
        [("green", 79.97, "green"), ("navy", 62.11, "navy"), ("grey", 70.12, "grey")],
    )
    order = dict(order_id=ORDER, user_id=OWNER, status="delivered", items=[cup, lamp])
    board = NS(owner=OWNER, orders={ORDER: order}, session=("u", "s"), store=store)
    world = NS(user={"user_id": OWNER}, orders=deepcopy(board.orders))
    t = task("exchange", ["lamp", "cup"], dict(cup="red", lamp="green"))
    return board, world, t


def test_selected_lines_follow_task_order_and_show_net_amount(ctx):
    board, world, t = ctx
    before = deepcopy((t, world, board.orders, board.store.products))
    text = offer(board, world, t, [])
    assert text.index("Desk Lamp") < text.index("Travel Mug")
    assert "$70.12" in text and "pay $9.85 extra" in text
    assert "$20.10" in text and "save $5.02" in text
    assert "$90.22" in text and "$95.05" in text and "pay $4.83 extra" in text
    assert (t, world, board.orders, board.store.products) == before


def test_duplicate_sku_must_keep_occurrence_positions(ctx):
    board, world, t = ctx
    for source in (board, world):
        source.orders[ORDER]["items"].append(deepcopy(source.orders[ORDER]["items"][0]))
    t.items = ["cup", "cup"]
    t.variants = {"cup@0": "white", "cup@1": "gold"}
    text = offer(board, world, t, [])
    assert text.index("$8.00") < text.index("$25.32")
    assert "$40.20" in text and "$33.32" in text and "save $6.88" in text
    t.variants = {"cup": "red"}
    assert offer(board, world, t, []) == ""


@pytest.mark.parametrize(
    "case",
    [
        "binding",
        "user",
        "wrong_order",
        "status",
        "stale",
        "done",
        "too_many",
        "foreign_sku",
        "same",
        "stock_changed",
        "stock_invalid",
        "price",
        "unknown",
        "wrong_order_in_message",
    ],
)
def test_stale_scope_or_invalid_selection_returns_no_quote(ctx, case):
    b, w, t = ctx
    lines = ["Show all available prices."]
    if case == "binding":
        b.store.owner = "other"
    if case == "user":
        w.user["user_id"] = "other"
    if case == "wrong_order":
        t.order = "#W2020202"
    if case == "status":
        t.action = "modify_items"
    if case == "stale":
        w.orders[ORDER]["items"][0]["price"] = 99
    if case == "done":
        t.state = "done"
    if case == "too_many":
        t.items.append("lamp")
    if case == "foreign_sku":
        t.variants["lamp"] = "red"
    if case == "same":
        t.variants["cup"] = "cup"
    if case == "stock_changed":
        b.store.products["cups"]["variants"]["red"]["available"] = False
    if case == "stock_invalid":
        b.store.products["cups"]["variants"]["red"]["available"] = 1
    if case == "price":
        b.store.products["cups"]["variants"]["red"]["price"] = float("nan")
    if case == "unknown":
        t.variants["cup"] = "missing"
    if case == "wrong_order_in_message":
        lines = ["Show prices for order #W2020202."]
    assert offer(b, w, t, lines) == ""


def test_owner_change_while_reading_product_is_detected(ctx):
    b, w, t = ctx
    read = b.store.get_product_details

    def change(*args):
        b.store.owner = "other"
        return read(*args)

    b.store.get_product_details = change
    assert offer(b, w, t, []) == ""


def test_pending_modification_and_even_exchange(ctx):
    b, w, _ = ctx
    for source in b, w:
        source.orders[ORDER]["status"] = "pending"
    t = task("modify_items", ["lamp"], dict(lamp="grey"))
    text = offer(b, w, t, [])
    assert "Item change" in text and "no price difference" in text


def test_list_prices_handles_all_stock_and_rechecks_only_selected_product(ctx):
    b, w, _ = ctx
    t = task("exchange", ["cup"])
    assert offer(b, w, t, ["Please exchange the cup."]) == ""
    text = offer(b, w, t, ["Please show all available prices."])
    assert text.index("$8.00") < text.index("$15.08") < text.index("$25.32")
    assert "$5.00" not in text and "Lamp" not in text and "Total" not in text
    assert not t.variants


def test_selected_and_compare_low_high(ctx):
    b, w, _ = ctx
    t = task("exchange", ["cup"], dict(cup="red"))
    text = offer(b, w, t, ["Compare with the cheapest and most expensive versions."])
    assert "Selected" in text and "$8.00" in text and "$25.32" in text
    assert "$15.08" in text and "save $5.02" in text


def test_constraints_before_extrema_and_unavailable_filter(ctx):
    b, w, _ = ctx
    t = task("exchange", ["cup"])
    text = offer(b, w, t, ["How much would the cheapest red mug cost?"])
    assert "$15.08" in text and "$8.00" not in text
    assert not offer(b, w, t, ["How much would the cheapest blue mug cost?"])
    assert not offer(b, w, t, ["Cheapest red one under $10, please."])


def test_per_item_extrema_and_budget(ctx):
    b, w, t = ctx
    t.variants = {}
    lines = ["The cheapest mug and the most expensive lamp."]
    quote = offer(b, w, t, lines)
    assert "$8.00" in quote and "$79.97" in quote and "save $2.25" in quote
    assert offer(b, w, t, lines + ["My total budget is $87.96."]) == ""
    assert offer(b, w, t, lines + ["My total budget is $87.97."]) == quote


def test_estimated_refund_only_for_explicit_question(ctx):
    b, w, _ = ctx
    t = task("return", ["cup", "lamp"])
    assert offer(b, w, t, ["Refund to my original card."]) == ""
    text = offer(b, w, t, ["How much money back?"])
    assert "estimated refund of $90.22" in text and ORDER in text


def conflict():
    a = task("return", ["lamp"], state="blocked")
    b = task("exchange", ["cup"], state="blocked")
    tasks = [a, b]
    return NS(
        owner=OWNER,
        tasks=tasks,
        active=lambda: tasks,
        evidence={"1": "How much can I save with the cheapest red mug?"},
    )


def test_conflict_compares_filtered_prices_without_making_decision(ctx):
    b, w, _ = ctx
    plan = conflict()
    before = deepcopy(plan.tasks)
    text = options_or_conflict(b, w, plan)
    assert "estimated refund of $70.12" in text and "save $5.02" in text
    assert "$8.00" not in text and "separate estimates" in text
    assert plan.tasks == before


@pytest.mark.parametrize(
    "case", ["wrong_owner", "other_order", "not_blocked", "no_question", "unavailable", "ambiguous"]
)
def test_conflict_omits_unverified_or_inapplicable_comparisons(ctx, case):
    b, w, _ = ctx
    plan = conflict()
    if case == "wrong_owner":
        plan.owner = "other"
    if case == "other_order":
        plan.tasks[0].order = "#W2020202"
    if case == "not_blocked":
        plan.tasks[0].state = "open"
    if case == "no_question":
        plan.evidence = {"1": "I want to return the lamp and exchange the mug."}
    if case == "unavailable":
        plan.evidence = {"1": "Cheapest blue mug?"}
    if case == "ambiguous":
        plan.tasks.append(deepcopy(plan.tasks[0]))
    assert options_or_conflict(b, w, plan) == ""


def test_unknown_color_is_never_dropped_to_quote_a_different_one(ctx):
    b, w, _ = ctx
    assert not offer(b, w, task("exchange", ["cup"]), ["What is the cheapest purple mug?"])


def test_latest_question_for_other_product_is_not_a_quote_for_active_selection(ctx):
    b, w, _ = ctx
    t = task("exchange", ["cup"], dict(cup="white"))
    assert not offer(b, w, t, ["I want a mug.", "What is the price of the lamp?"])


def test_all_prices_followup_preserves_non_price_constraints(ctx):
    b, w, _ = ctx
    t = task("exchange", ["cup"], dict(cup="white"))
    lines = ["Cheapest one under $20.", "Now list all available prices."]
    text = offer(b, w, t, lines)
    assert "$8.00" in text and "$15.08" in text and "$25.32" not in text


def test_conflict_with_separate_non_overlapping_items_of_one_order(ctx):
    b, w, t = ctx
    for order in (b.orders[ORDER], w.orders[ORDER]):
        order["items"].append(dict(name="Beach Towel", item_id="towel", price=43))
    t.state = "blocked"
    t.variants = {}
    t.lines = lambda: ["Exchange the travel mug and the desk lamp for their cheapest versions."]
    r = task("return", ["towel"], state="blocked")
    r.lines = lambda: ["I want to return the beach towel."]
    plan = NS(owner=OWNER, active=lambda: [t, r], evidence={"1": "How much would I save?"})
    text = options_or_conflict(b, w, plan)
    assert "estimated refund of $43.00" in text and "save $20.11" in text
    assert "$70.11" in text and "$90.22" in text


def test_reject_invalid_selection_even_if_key_present(ctx):
    b, w, t = ctx
    t.variants["lamp"] = None
    assert not offer(b, w, t, [])


def test_equal_price_extrema_do_not_make_arbitrary_selection(ctx):
    b, w, _ = ctx
    t = task("exchange", ["cup"])
    b.store.products["cups"]["variants"]["gold"]["price"] = 8
    text = offer(b, w, t, ["Cheapest mug?"])
    assert "white" in text and "gold" in text and "Selected" not in text
    assert "save $12.10" in text and not t.variants


def test_unselected_combined_price_range_only_if_endpoints_meet_cap(ctx):
    b, w, t = ctx
    t.variants = {}
    text = offer(b, w, t, ["What is the combined price range for these items?"])
    assert "Combined price range $70.11 to $105.29" in text
    assert not offer(b, w, t, ["List all options. My total budget is $90.00."])
    assert not t.variants


def test_conflict_uses_latest_price_question_without_mutating_scoped_lines(ctx):
    b, w, _ = ctx
    p = conflict()
    source = ["I want to exchange my mug."]
    p.tasks[1].lines = lambda: source
    result = options_or_conflict(b, w, p)
    assert "save $5.02" in result and "$8.00" not in result
    assert source == ["I want to exchange my mug."]
