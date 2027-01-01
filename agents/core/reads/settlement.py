"""Read-only estimates for multiple confirmed exchanges or pending item changes.

Exchange orders keep the original items and the signed difference, while a
pending order replaces its lines and appends one payment or refund. Reconcile
these distinct representations before aggregating. No settlement is inferred.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal

from agents.retail_receipt import _Account, _cents, _require, _usd
from agents.core.reads.receipts import _ERRORS


_KINDS = {"exchange_executed": "exchange", "modify_items_executed": "modify_items"}
_MIXED = {"return_requested", "cancel_executed", "modify_payment_executed"}


def _signed(value):
    number = Decimal(str(value))
    cents = _cents(abs(number))
    return -cents if number < 0 else cents


def _items_delta(account, order, args, exchange, products):
    """Pair duplicate item ids in purchase order. Do not match sorted arrays positionally."""
    old, new = args["item_ids"], args["new_item_ids"]
    _require(isinstance(old, list) and isinstance(new, list) and 0 < len(old) == len(new) <= 20)
    rows = order["items"]
    _require(rows and all(i.get("quantity", 1) == 1 for i in rows))
    by_id = {}
    for row in rows:
        item = row["item_id"]
        record = row["product_id"], _cents(row["price"]), row["options"]
        _require(by_id.setdefault(item, record) == record)
    selected = old if exchange else new
    _require(not (Counter(selected) - Counter(i["item_id"] for i in rows)))
    delta = 0
    for source, target in zip(old, new, strict=True):
        _require(source and target and source != target)
        product, recorded, options = by_id[source if exchange else target]
        if product not in products:
            reply = account.store.get_product_details(*account.session, product)
            _require(reply["success"] is True and reply["product"]["product_id"] == product)
            products[product] = reply["product"]["variants"]
        variants = products[product]
        before, after = variants[source], variants[target]
        _require(before["item_id"] == source and after["item_id"] == target)
        if exchange:
            # The paid price comes from the order, not today's catalogue.
            _require(before["options"] == options)
            delta += _cents(after["price"]) - recorded
        else:
            _require(after["options"] == options and recorded == _cents(after["price"]))
            delta += recorded - _cents(before["price"])
    return delta, sum(_cents(row["price"]) for row in rows)


def _amount(account, event, products):
    oid = event["order_id"]
    kind = _KINDS[event["event_type"]]
    payload = event["payload"]
    args = payload["args"]
    _require(payload["kind"] == kind and payload["confirmation_scope"] and args["order_id"] == oid)
    order = account.order(oid)
    history = order["payment_history"]
    _require(history[0]["transaction_type"] == "payment" and history[0]["payment_method_id"])
    paid = _cents(history[0]["amount"])
    method = args["payment_method_id"]
    _require(method)
    exchange = kind == "exchange"
    delta, total = _items_delta(account, order, args, exchange, products)
    if exchange:
        _require(order["status"] == "exchange requested" and len(history) == 1 and total == paid)
        _require(
            Counter(order["exchange_items"]) == Counter(args["item_ids"])
            and Counter(order["exchange_new_items"]) == Counter(args["new_item_ids"])
            and order["exchange_payment_method_id"] == method
        )
        _require(_signed(order["exchange_price_difference"]) == delta)
    else:
        _require(order["status"] == "pending (item modified)" and len(history) == 2)
        adjustment = history[-1]
        direction = {"payment": 1, "refund": -1}[adjustment["transaction_type"]]
        _require(
            adjustment["payment_method_id"] == method
            and paid + delta == total
            and direction * _cents(adjustment["amount"]) == delta
        )
    return delta


def _confirmed(events, entry, turn):
    """Check that the committed arguments correspond to a previously displayed operation."""
    kind = _KINDS[entry["event_type"]]
    related = [e for e in events if e["op_id"] == entry["op_id"]]
    (prepared,) = [e for e in related if e["event_type"] == kind + "_prepared"]
    (displayed,) = [e for e in related if e["event_type"] == kind + "_displayed"]
    _require(prepared["event_id"] < displayed["event_id"] < entry["event_id"])
    _require(prepared["order_id"] == displayed["order_id"] == entry["order_id"])
    _require(prepared["payload"]["args"] == entry["payload"]["args"])
    _require(
        0 < displayed["payload"]["turn"] < turn
        and not any(e["event_type"].endswith("_cancelled") for e in related)
    )


def _describe(amounts, *, itemized=False):
    extra = sum(max(value, 0) for value in amounts)
    refunds = sum(max(-value, 0) for value in amounts)
    net = extra - refunds
    if net > 0:
        label = f"net additional payment of {_usd(net)}"
    elif net < 0:
        label = f"net refund of {_usd(-net)}"
    else:
        label = "net difference of $0.00"
    text = f"Estimated price differences for the {len(amounts)} orders changed in this chat: "
    if itemized:
        text += " ".join(
            f"Change {i}: {_usd(abs(value))} {'to pay' if value > 0 else 'refund' if value < 0 else 'difference'}."
            for i, value in enumerate(amounts, 1)
        )
        if net > 0:
            text += f" The estimated total to pay today after refunds is {_usd(net)}."
        elif net < 0:
            text += f" The estimated total refund after charges is {_usd(-net)}."
        else:
            text += " The net price difference is $0.00."
        return text + " Payments and refunds may be processed separately. Actual settlement is unverified."
    if extra and refunds:
        text += f"{_usd(extra)} to pay and {_usd(refunds)} to refund, a {label}. "
        text += "Payments and refunds may be processed separately. "
    else:
        text += label + ". "
    return text + "Actual payment and refund settlement are unverified."


def summary(store, session, owner, *, itemized=False) -> str | None:
    """Supplement a controlled receipt for two or more distinct, reconciled orders."""
    try:
        if not owner or store.bound_user_id(*session) != owner or store.active_pending(*session):
            return None
        turn = store.current_turn(*session)
        events = store.list_events(*session)
        if any(e["event_type"] in _MIXED for e in events):
            return None
        entries = [e for e in events if e["event_type"] in _KINDS]
        if not 2 <= len(entries) <= 24:
            return None
        ops = {e["op_id"] for e in entries}
        _require(all(ops) and len(ops) == len(entries) == len({e["order_id"] for e in entries}))
        expected = Counter(_KINDS[e["event_type"]] for e in entries)
        _require(store.verified_operations(*session, turn, 0, list(ops)) == expected)
        account = _Account(store, session, owner, Counter())
        products, amounts = {}, []
        for event in entries:
            _confirmed(events, event, turn)
            amounts.append(_amount(account, event, products))
        _require(
            store.current_turn(*session) == turn
            and not store.active_pending(*session)
            and account.version() == account.revision
        )
        return _describe(amounts, itemized=itemized)
    except _ERRORS:
        return None
