"""The sandbox transport format must not change a business decision or display amount."""
import hashlib
import json

import pytest

from mcp_tools.retail_domain import apply_write, DomainError
from mcp_tools.retail_store import RetailStore, RetailStoreError
from test_e3_3b1_no_progress import _write_synthetic_seed


def test_harness_requires_explicit_mode_independent_of_live_service(monkeypatch):
    from evaluation.harness.session import eval_amount_format
    monkeypatch.setenv("RETAIL_AMOUNT_FORMAT", "tau2-float")
    monkeypatch.delenv("ORDERWEAVE_EVAL_AMOUNT_FORMAT", raising=False)
    assert eval_amount_format() == "cents"
    monkeypatch.setenv("ORDERWEAVE_EVAL_AMOUNT_FORMAT", "tau2-float")
    assert eval_amount_format() == "tau2-float"
    monkeypatch.setenv("ORDERWEAVE_EVAL_AMOUNT_FORMAT", "unknown")
    with pytest.raises(ValueError):
        eval_amount_format()


def item_change(old=60.1, new=60.45, balance=20.0, mode="cents"):
    order = dict(status="pending", items=[dict(item_id="o", product_id="p", price=old)],
                 payment_history=[dict(payment_method_id="gift_card_1", amount=old, transaction_type="payment")])
    user = dict(payment_methods={"gift_card_1": dict(source="gift_card", balance=balance)})
    products = {"p": dict(variants={"n": dict(available=True, price=new, options=dict(size="s"))})}
    args = dict(item_ids=["o"], new_item_ids=["n"], payment_method_id="gift_card_1")
    return apply_write("modify_items", args, order, user, products, amount_format=mode)


@pytest.mark.parametrize("old,new", [(60.1, 60.45), (60.45, 60.1), (60.1, 60.1), (60.0, 60.5)])
def test_encoding_changes_only_native_payment_record(old, new):
    standard, account, display = item_change(old, new)
    alternate, other, shown = item_change(old, new, mode="tau2-float")
    assert shown == display == {"price_difference": round(new-old, 2)}
    assert account == other
    raw = alternate["payment_history"][-1].pop("amount")
    cents = standard["payment_history"][-1].pop("amount")
    assert raw == abs(new-old) and cents == round(raw, 2)
    assert alternate == standard


def test_same_credit_limit_and_reject_material_drift():
    for mode in ("cents", "tau2-float"):
        with pytest.raises(DomainError, match="balance"):
            item_change(balance=0.34, mode=mode)
        _, account, _ = item_change(balance=0.35, mode=mode)
        assert account["payment_methods"]["gift_card_1"]["balance"] == 0.0
    with pytest.raises(DomainError, match="settled amount"):
        item_change(new=60.454, mode="tau2-float")
    with pytest.raises(DomainError, match="Unsupported"):
        item_change(mode="ignored")


def test_database_mode_cannot_be_changed_after_open(tmp_path):
    seed, _ = _write_synthetic_seed(tmp_path)
    digest = hashlib.sha256(seed.read_bytes()).hexdigest()
    path = tmp_path/"native.db"
    db = RetailStore(path, seed, digest, amount_format="tau2-float")
    snapshot = db.business_snapshot()
    with pytest.raises(RetailStoreError, match="separate database"):
        RetailStore(path, seed, digest)
    assert RetailStore(path, seed, digest, amount_format="tau2-float").business_snapshot() == snapshot
    cents = tmp_path/"local.db"
    old = RetailStore(cents, seed, digest)
    with old._tx() as conn:
        conn.execute("DELETE FROM meta WHERE key='amount_format'")
    assert RetailStore(cents, seed, digest).amount_format == "cents"
    with pytest.raises(RetailStoreError):
        RetailStore(cents, seed, digest, amount_format="tau2-float")


def test_customer_preview_uses_cents_even_for_sandbox(tmp_path):
    seed, _ = _write_synthetic_seed(tmp_path)
    db = json.loads(seed.read_text("utf8"))
    variant = dict(available=True, options={"color": "blue"}, price=120.35, item_id="1728023345")
    db["products"]["1001"]["variants"][variant["item_id"]] = variant
    seed.write_bytes(json.dumps(db).encode("utf8"))
    scope = ("user", "thread")
    for mode in ("cents", "tau2-float"):
        store = RetailStore(tmp_path/(mode+".db"), seed, hashlib.sha256(seed.read_bytes()).hexdigest(),
                            language="en", amount_format=mode)
        assert store.find_user_by_email(*scope, "sofia.ito@example.com")["success"]
        before = store.business_snapshot()
        turn = store.begin_turn(*scope)
        args = dict(order_id="#W1514731", item_ids=["1657832319"], new_item_ids=[variant["item_id"]],
                    payment_method_id="paypal_6882355")
        tool = "modify_pending_order_items"
        assert store.write_action(*scope, tool, args, "Change the headphones.")["success"]
        row, = store.active_pending(*scope)
        # amount_cents is reserved for refund_amount. Item edits use a signed price_difference.
        assert json.loads(row["preview_json"])["price_difference"] == 0.35
        assert "$0.35 to pay" in row["display_text"]
        assert store.business_snapshot() == before
        assert store.mark_pending_displayed(*scope, row["op_id"], turn, True)
        store.begin_turn(*scope)
        assert store.write_action(*scope, tool, args, "Yes, please proceed.")["success"]
        order = store.business_snapshot()["orders"][args["order_id"]]
        value = order["payment_history"][-1]["amount"]
        assert value == (0.35 if mode == "cents" else 120.35 - 120.0)


def test_sandbox_delta_through_mcp(tmp_path):
    """Use the public seed, a temporary DB and the actual stdio process. No LLM."""
    import asyncio
    from pathlib import Path
    from types import SimpleNamespace as NS
    from agents.retail_tools import retail_tools
    from evaluation.harness.variant_audit import default_seed
    from mcp_tools.retail_client import RetailMCPClient
    seed = default_seed()
    if not seed.is_file():
        pytest.skip("Local public Retail seed required")
    path = tmp_path/"sandbox.db"
    store = RetailStore(path, seed, language="en", amount_format="tau2-float")
    snapshot = store.business_snapshot()
    scope = ("mcp-client", "sandbox")
    def choices():
        for oid, order in snapshot["orders"].items():
            if order["status"] != "pending" or len(order["items"]) != 1:
                continue
            user = snapshot["users"][order["user_id"]]
            payment = order["payment_history"][0]["payment_method_id"]
            if not user.get("email") or user["payment_methods"][payment]["source"] == "gift_card":
                continue
            item, = order["items"]
            for key, variant in snapshot["products"][item["product_id"]]["variants"].items():
                diff = variant["price"] - item["price"]
                if variant["available"] and key != item["item_id"] and diff != round(diff, 2):
                    yield user["email"], oid, item["item_id"], key, payment, abs(diff)
    email, oid, old, new, method, expected = next(choices())
    assert store.find_user_by_email(*scope, email)["success"]
    args = dict(order_id=oid, item_ids=[old], new_item_ids=[new], payment_method_id=method)
    client = RetailMCPClient(db_path=path, seed_path=seed, language="en", amount_format="tau2-float",
                             expected_specs=retail_tools(store, None, language="en"),
                             project_root=Path(__file__).resolve().parents[1],
                             stderr_log_path=tmp_path/"mcp.log")

    async def scenario():
        await client.start()
        try:
            for i, msg in enumerate(("Change the item on my order.", "Yes, please proceed.")):
                turn = store.begin_turn(*scope)
                req = NS(user_id=scope[0], conv_id=scope[1], turn=turn, message=msg, request_id=f"trial-{turn}")
                assert (await client.call_tool("modify_pending_order_items", req, args))["success"]
                if i == 0:
                    row, = store.active_pending(*scope)
                    assert store.business_snapshot() == snapshot
                    assert store.mark_pending_displayed(*scope, row["op_id"], turn, True)
        finally:
            await client.close()
    asyncio.run(scenario())
    order = store.business_snapshot()["orders"][oid]
    assert order["payment_history"][-1]["amount"] == expected
    assert not store.active_pending(*scope)
