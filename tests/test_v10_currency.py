"""Use real temporary SQLite stores. No benchmark tasks, network or prediction fixtures."""

from contextlib import closing
from copy import deepcopy
from decimal import Decimal
from hashlib import sha256
import json
import sqlite3

import pytest

from evaluation.harness import v10_currency as audit
from mcp_tools import retail_store

USER = "currency_example"
MAIL = "currency@example.invalid"
SESSION = ("agent-client", "currency-study")
A, B, C = "#W5550281", "#W5550292", "#W5550303"
CARD = "credit_card_6513854"
GIFT = "gift_card_3654318"
PRODUCT = "1658495320"
RED, BLUE, GREEN = "9172031400", "9172031401", "9172031402"
ADDRESS = dict(address1="7 Trial Road", address2="", city="Salem", state="OR", zip="97301", country="USA")


def seed():
    stock = {}
    for code, color, price in [(RED, "red", 10.11), (BLUE, "blue", 11.20), (GREEN, "green", 9.95)]:
        stock[code] = dict(item_id=code, available=True, options={"color": color}, price=price)
    product = dict(name="tray", product_id=PRODUCT, variants=stock)
    methods = {
        CARD: dict(id=CARD, source="credit_card", brand="visa", last_four="3854"),
        GIFT: dict(id=GIFT, source="gift_card", balance=151.50),
    }
    user = dict(
        user_id=USER,
        email=MAIL,
        name=dict(first_name="Ava", last_name="Clay"),
        payment_methods=methods,
        orders=[A, B, C],
        address=ADDRESS,
    )
    orders = {}
    for order, size in [(A, 1), (B, 2), (C, 1)]:
        items = [
            dict(name="tray", product_id=PRODUCT, item_id=RED, price=10.11, options={"color": "red"})
            for _ in range(size)
        ]
        orders[order] = dict(
            order_id=order,
            user_id=USER,
            status="delivered" if order == C else "pending",
            items=items,
            address=ADDRESS,
            fulfillments=[],
            payment_history=[dict(transaction_type="payment", amount=10.11 * size, payment_method_id=CARD)],
        )
    return dict(users={USER: user}, orders=orders, products={PRODUCT: product})


UP = (
    "modify_pending_order_items",
    dict(order_id=A, item_ids=[RED], new_item_ids=[BLUE], payment_method_id=GIFT),
)
DOWN = (
    "modify_pending_order_items",
    dict(order_id=A, item_ids=[RED], new_item_ids=[GREEN], payment_method_id=GIFT),
)
CANCEL = ("cancel_pending_order", dict(order_id=B, reason="ordered by mistake"))
RETURN = ("return_delivered_order_items", dict(order_id=C, item_ids=[RED], payment_method_id=CARD))
CHANGE = ("modify_pending_order_address", dict(ADDRESS, order_id=A, address1="17 Trial Road"))
PAY = ("modify_pending_order_payment", dict(order_id=A, payment_method_id=GIFT))
PAIR = (
    "modify_pending_order_items",
    dict(order_id=B, item_ids=[RED, RED], new_item_ids=[BLUE, GREEN], payment_method_id=GIFT),
)


def execute(store, tool, args):
    t = store.begin_turn(*SESSION, require_classifier=True)
    if not store.bound_user_id(*SESSION):
        store.find_user_by_email(*SESSION, MAIL)
    store.write_action(*SESSION, tool, args, "Please prepare this change.", allow_execute=False)
    (op,) = store.active_pending(*SESSION)
    assert store.mark_pending_displayed(*SESSION, op["op_id"], t, True)
    store.save_turn_messages(
        *SESSION,
        t,
        [dict(role="assistant", kind="assistant", content=[dict(type="text", text=op["display_text"])])],
    )
    confirm = store.begin_turn(*SESSION, require_classifier=True)
    store.record_confirmation_decisions(
        *SESSION,
        confirm,
        [dict(op_id=op["op_id"], approved=True, category="unconditional_approve", reason="fixture")],
        "classifier",
    )
    receipt = store.write_action(*SESSION, tool, args, "Yes, please proceed.")
    assert receipt["success"] and receipt["action_status"] == "executed"


@pytest.fixture
def batch(tmp_path, monkeypatch):
    seed_path = tmp_path / "initial.json"
    db = seed()
    source = json.dumps(db, sort_keys=True).encode("ascii")
    seed_path.write_bytes(source)
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in db.items()})

    def create(name, mode, *operations, case=7):
        root = tmp_path / name
        directory = root / str(case) / "trial-1"
        directory.mkdir(parents=True)
        store = retail_store.RetailStore(
            directory / "retail.sqlite",
            seed_path,
            expected_seed_sha256=sha256(source).hexdigest(),
            amount_format=mode,
            language="en",
        )
        for call in operations:
            execute(store, *call)
        return root

    return seed_path, create


def test_pairing_and_display_integrity(batch):
    source, make = batch
    left = make("left", "cents", UP, CHANGE, CANCEL, RETURN)
    right = make("right", "tau2-float", UP, CHANGE, CANCEL, RETURN)
    before = {f: f.read_bytes() for f in left.rglob("*.sqlite")}
    result = audit.audit(
        left, compare=right, seed=source, expect="cents", compare_expect="tau2-float", count=1
    )
    a = result["first"]["summary"]
    assert a["outcomes"] == {"subcent_only": 1}
    assert a["operations"] == 4 and a["changed_postings"] == 1
    assert a["amount_rendered"] == a["amount_previews"] == 3
    assert Decimal(0) < Decimal(a["max_abs_gap"]) < Decimal("1e-8")
    assert result["paired"]["same_actions"] == [dict(case=7, trial=1)]
    assert all(path.read_bytes() == data for path, data in before.items())
    for value in [USER, MAIL, CARD, GIFT, A, B, C, SESSION[0], ADDRESS["address1"], str(source.parent)]:
        assert value not in json.dumps(result)


def test_traces_compare_execution_order_and_distinguish_empty(batch):
    source, make = batch
    left = make("a", "cents", CANCEL, DOWN)
    right = make("b", "tau2-float", DOWN, CANCEL)
    for arm, fmt in [("a", "cents"), ("b", "tau2-float")]:
        make(arm, fmt, case=4)
    report = audit.audit(left, compare=right, seed=source)
    assert report["paired"]["same_empty"] == [dict(case=4, trial=1)]
    assert report["paired"]["different_actions"] == [dict(case=7, trial=1)]
    assert not report["paired"]["same_actions"]


def test_duplicate_items_and_balance_changes_are_not_overwritten(batch):
    source, make = batch
    left = make("a", "cents", PAY, PAIR)
    right = make("b", "tau2-float", PAY, PAIR)
    result = audit.audit(left, compare=right, seed=source)
    for part in ["first", "second"]:
        assert result[part]["summary"]["amount_previews"] == 2
        assert result[part]["summary"]["amount_rendered"] == 1
    with closing(sqlite3.connect(left / "7/trial-1/retail.sqlite")) as db:
        row = json.loads(db.execute("SELECT payload FROM orders WHERE order_id=?", (B,)).fetchone()[0])
        user = json.loads(db.execute("SELECT payload FROM users").fetchone()[0])
    assert [i["item_id"] for i in row["items"]] == [BLUE, GREEN]
    assert user["payment_methods"][GIFT]["balance"] == 140.46


@pytest.mark.parametrize(
    "tamper",
    [
        "DELETE FROM confirmation_decisions",
        "UPDATE confirmation_decisions SET approved=0",
        "DELETE FROM conversation_log",
        "DELETE FROM action_operations",
        "DELETE FROM retail_events WHERE event_type='identity_bound'",
        "DELETE FROM retail_events WHERE event_type='modify_items_prepared'",
        "UPDATE orders SET status='forged'",
        "DELETE FROM retail_events WHERE event_type='modify_items_executed'",
        "UPDATE pending_actions SET preview_json='{}'",
        "UPDATE action_operations SET args_json='{}'",
        "UPDATE action_operations SET retail_user_id='wrong'",
        "UPDATE users SET payload='{}'",
        "UPDATE products SET payload='{}'",
        "UPDATE orders SET payload='{}'",
        "UPDATE meta SET value='tau2-float' WHERE key='amount_format'",
    ],
)
def test_damaged_traces_fail_closed(batch, tamper):
    source, make = batch
    root = make("a", "cents", UP)
    with closing(sqlite3.connect(root / "7/trial-1/retail.sqlite")) as db:
        db.execute(tamper)
        db.commit()
    with pytest.raises(audit.AuditError):
        audit.audit(root, seed=source)


def test_price_direction_and_amount_are_not_interchangeable():
    c = audit.Commit(
        "modify_items", USER, UP[1], dict(price_difference=1.09), "Price difference: $1.09 to refund", None
    )
    with pytest.raises(audit.AuditError):
        audit._money_check(c, c.preview)
    with pytest.raises(audit.AuditError):
        audit._money_check(c, dict(price_difference=-1.09))


def test_gate_rejects_changed_amount_or_metadata():
    seed_order = seed()["orders"][A]
    cents = deepcopy(seed_order)
    cents["payment_history"].append(dict(transaction_type="payment", amount=1.09, payment_method_id=CARD))
    changed = deepcopy(cents)
    changed["payment_history"][-1]["amount"] = 1.0901
    with pytest.raises(audit.AuditError):
        audit._same_except_posting(cents, changed, seed_order, "modify_items")
    changed["payment_history"][-1].update(amount=1.09000000000001, payment_method_id=GIFT)
    with pytest.raises(audit.AuditError):
        audit._same_except_posting(cents, changed, seed_order, "modify_items")


def test_no_unmatched_trials_mixed_formats_or_hot_wal(batch):
    source, make = batch
    left = make("a", "cents")
    right = make("b", "tau2-float", case=9)
    with pytest.raises(audit.AuditError, match="trial sets"):
        audit.audit(left, seed=source, compare=right)
    with pytest.raises(audit.AuditError, match="currency mode"):
        audit.audit(left, seed=source, expect="tau2-float")
    with pytest.raises(audit.AuditError, match="number"):
        audit.audit(left, seed=source, count=2)
    make("a", "tau2-float", case=8)
    with pytest.raises(audit.AuditError, match="Mixed"):
        audit.audit(left, seed=source)
    (left / "7/trial-1/retail.sqlite-wal").write_bytes(b"not checkpointed")
    with pytest.raises(audit.AuditError, match="checkpointed"):
        audit.audit(left, seed=source)
