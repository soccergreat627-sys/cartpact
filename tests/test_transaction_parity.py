"""Synthetic unit checks. The full official reference run is a separate offline CLI."""
from copy import deepcopy
from decimal import Decimal
import json
from types import SimpleNamespace

import pytest

from evaluation.harness import transaction_parity as parity


def action(name, **kwargs):
    return SimpleNamespace(name=name, arguments=kwargs, requestor="assistant")


def payment(amount):
    return {"orders": {"private": {"payment_history": [{"amount": amount}]}}}


def test_official_replay_keeps_action_order_and_skips_failures_locally():
    calls = []

    class Environment:
        def make_tool_call(self, tool_name, requestor, **args):
            calls.append((tool_name, requestor))
            if "item_ids" in args:
                args["item_ids"].append("mutation")
            if tool_name == "cancel_pending_order":
                raise ValueError("do not emit raw customer attributes")

    actions = [action("get_user_details"), action("cancel_pending_order"),
               action("return_delivered_order_items", item_ids=["original"])]
    writes, errors = parity.official_replay(Environment(), actions)
    assert calls == [(a.name, "assistant") for a in actions]
    assert errors == [(1, "cancel_pending_order", "ValueError")]
    assert writes == [(2, "return_delivered_order_items", {"item_ids": ["original"]})]
    with pytest.raises(ValueError, match="Unclassified"):
        parity.official_replay(Environment(), [action("unclassified")])


def test_local_replay_is_sequential_handles_customer_lookup_and_resets_state():
    seed = json.dumps(dict(orders={"#W1234": dict(user_id="u", status="pending", payment_history=[])},
                           users={"u": dict(address={})}, products={}))
    address = dict(user_id="u", address1="7 Sample", city="Town", state="CA", zip="90001", country="USA")
    cancel = dict(order_id="w1234", reason="ordered by mistake")
    writes = [(0, "modify_user_address", address), (1, "cancel_pending_order", cancel),
              (2, "cancel_pending_order", cancel)]
    state, rejected = parity.local_replay(seed, writes)
    assert rejected == [(2, "cancel_pending_order")]
    assert state["orders"]["#W1234"]["status"] == "cancelled"
    assert state["users"]["u"]["address"]["address1"] == "7 Sample"
    assert parity.local_replay(seed, [])[0] == json.loads(seed)
    assert parity.local_replay(seed, [(3, "modify_user_address", {**address, "user_id": "x"})])[1]
    assert parity.local_replay(seed, [(4, "cancel_pending_order", {**cancel, "order_id": "#W7"})])[1]


@pytest.mark.parametrize("left,right", [(1.001, 1.009), (1.0, 1.01), (True, 1), (None, 0),
                                        (float("nan"), 0), ("5", 5)])
def test_cent_threshold_missing_and_invalid_values_never_count_as_roundoff(left, right):
    assert parity.money_gap(left, right) is None


def test_cent_match_preserves_strict_mismatch_and_uses_only_allowlisted_fields():
    gap = Decimal("0.00000000000000004")
    label, fields, largest = parity.difference(payment(0.1 + 0.2), payment(0.3))
    assert label == "subcent_amount_only" and fields == {"subcent_payment_amount": 1}
    assert Decimal(largest) == gap
    assert parity.difference({"unknown": 0.3}, {"unknown": 0.1 + 0.2})[0] == "structure_or_value_difference"
    assert parity.difference(payment(0.005), payment(0.004))[1] == {"payment_amount": 1}
    with pytest.raises(ValueError, match="Hash mismatch"):
        parity.difference(payment(10), payment(10))


def test_mixed_shape_and_float_is_structural_and_does_not_export_data():
    left, right = payment(0.1 + 0.2), payment(0.3)
    left["orders"]["private"]["items"] = [dict(options=dict(size="small")), dict(item_id="x")]
    right["orders"]["private"]["items"] = [dict(options=dict(size="medium"))]
    summary = parity.difference(left, right)
    assert summary[0] == "structure_or_value_difference"
    assert summary[1] == {"subcent_payment_amount": 1, "item_options": 1, "items": 1}
    for value in ("private", "small", "medium"):
        assert value not in json.dumps(summary)
    assert list(parity.differing_values({"x": None}, {}))
    assert len(list(parity.differing_values([1, 2], [2, 1]))) == 2


def test_last_variant_signature_requires_the_selected_and_final_specs_to_differ():
    a, b = dict(price=2, options=dict(size="A")), dict(price=4, options=dict(size="B"))
    items = [dict(item_id="a", product_id="p", **a), dict(item_id="b", product_id="q", **b)]
    local = dict(orders={"o": dict(items=items)}, products={"p": dict(variants={"a": a}),
                                                          "q": dict(variants={"b": b})})
    writes = [(0, "modify_pending_order_items", dict(order_id="o", new_item_ids=["a", "b"]))]
    gold = deepcopy(local)
    assert not parity.last_variant_signature(writes, gold, local)
    gold["orders"]["o"]["items"][0].update(b)
    assert parity.last_variant_signature(writes, gold, local)
    gold["orders"]["o"]["items"][0]["price"] += 1
    assert not parity.last_variant_signature(writes, gold, local)


def test_counters_exclude_reference_exceptions_and_no_write_from_primary_denominator():
    rows = []
    for task_id, bucket in enumerate(parity.BUCKETS):
        errors = [(1, "get_order_details", "ValueError")] if bucket == "reference_error" else []
        rejected = [(2, "cancel_pending_order")] if bucket == "local_rejected" else []
        writes = [] if bucket in ("no_write", "reference_error") else ["cancel_pending_order"]
        rows.append(dict(task=task_id, bucket=bucket, actions=3, expected=writes, valid=writes,
                         errors=errors, rejected=rejected, shape="strict_match", fields={}, gap="0",
                         signature=False, gold="private_digest", local="private_digest"))
    result = parity.summarize(rows)
    assert sum(item["count"] for item in result["partition"].values()) == len(rows)
    assert result["complete_reference_write_tasks"] == 4 and result["strict_match_percent"] == 25
    assert result["all_no_write"]["count"] == 2 and result["partition"]["no_write"]["count"] == 1
    assert result["local_rejections"] == 1
    assert "private_digest" not in json.dumps(result)
    assert parity.consistency(rows, deepcopy(rows))
    rows2 = deepcopy(rows)
    rows2[0]["local"] = "another_digest"
    with pytest.raises(ValueError, match="differ"):
        parity.consistency(rows, rows2)
