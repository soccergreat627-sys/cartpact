"""Answer post-change questions using the confirmed operation and current order."""

from __future__ import annotations
from collections import Counter
import re
from agents.core.references import ids
from agents.retail_receipt import _Account, _cents, _require, _usd
from agents.core.reads.receipts import _ERRORS


def aftercare(store, session, owner, message):
    if not re.search(
        r"\b(?:order|update|refund|status|email|when|payment|confirm|verify|delivery|shipment|tracking|timeframe|happen|processed|how long)\b",
        message,
        re.I,
    ):
        return None
    if re.search(
        r"\b(?:another|also|next order|instead|cancel|(?:to|please|can i|could i) (?:return|exchange|change)|(?:return|exchange) (?:the|my|this|these)|other items?|new request|could you change|please (?:change|modify|update))\b",
        message,
        re.I,
    ):
        return None
    try:
        if not owner or store.bound_user_id(*session) != owner or store.active_pending(*session):
            return None
        refs = set(ids(message))
        entries = [
            x
            for x in store.list_events(*session)
            if x["event_type"] in {"modify_items_executed", "exchange_executed"}
            and (not refs or refs == {x["order_id"]})
        ]
        if len(entries) != 1:
            return None
        event = entries[0]
        oid = event["order_id"]
        turn = store.current_turn(*session)
        kind = event["payload"]["kind"]
        args = event["payload"]["args"]
        _require(event["op_id"] and kind + "_executed" == event["event_type"] and args["order_id"] == oid)
        _require(store.verified_operations(*session, turn, 0, [event["op_id"]]) == Counter([kind]))
        account = _Account(store, session, owner, Counter())
        order = account.order(oid)
        lines = [f'The recorded status of {oid} is {order["status"]}.']
        if kind == "modify_items":
            _require(order["status"] == "pending (item modified)")
            need = Counter(args["new_item_ids"])
            details = []
            for i in order["items"]:
                if need[i["item_id"]] > 0:
                    need[i["item_id"]] -= 1
                    details.append(f'{i["name"]} ({", ".join(i["options"].values())})')
            _require(details and not +need)
            lines.append("The order now includes " + ", ".join(details) + ".")
            payments = order["payment_history"]
            if len(payments) == 2 and payments[0]["transaction_type"] == "payment":
                last = payments[-1]
                amount = _cents(last["amount"])
                sign = {"payment": 1, "refund": -1}[last["transaction_type"]]
                total = sum(_cents(i["price"]) for i in order["items"])
                if (
                    _cents(payments[0]["amount"]) + sign * amount == total
                    and args["payment_method_id"] == last["payment_method_id"]
                    and amount > 0
                ):
                    label = "extra payment" if sign > 0 else "refund"
                    lines.append(
                        f"The recorded price adjustment is an {label} of {_usd(amount)}."
                        if sign > 0
                        else f"The recorded price adjustment is a refund of {_usd(amount)}."
                    )
        else:
            _require(order["status"] == "exchange requested")
            lines.append(
                "The exchange process uses email instructions for sending the original items back. No new order is needed."
            )
        _require(
            account.version() == account.revision
            and store.current_turn(*session) == turn
            and not store.active_pending(*session)
        )
        lines.append("I cannot verify settlement, email delivery, or a delivery date from these records.")
        return " ".join(lines)
    except _ERRORS:
        return None
