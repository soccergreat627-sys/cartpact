"""Only bind an exact read-back to the immediately preceding preview."""

import pytest

from agents.retail_execution_scope import select_commits


@pytest.fixture(autouse=True)
def flow_v4(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_FLOW_V4", "1")


ADDRESS = "1 Main Street, Apt 2A, Dallas, TX, 75202, USA"
MESSAGE = f"Yes, please proceed with the address change to {ADDRESS}."


def preview(account=False):
    name = "ACCOUNT" if account else "ORDER"
    details = "" if account else "Order: #W1234500 (status: pending)\n"
    display = (
        f"{name} ADDRESS CHANGE DETAILS (PENDING CONFIRMATION)\n"
        "Operation ID: OP-test\n"
        f"{details}"
        "Current address: 5 River Place, Boston, MA, 10101, USA\n"
        f"New address: {ADDRESS}\n"
        "This proposed action has not been carried out. Reply with an explicit confirmation, "
        'such as "Yes, please proceed", to carry out exactly these details.'
    )
    args = dict(address1="1 Main Street", address2="Apt 2A", city="Dallas",
                state="TX", zip="75202", country="USA")
    if not account:
        args["order_id"] = "#W1234500"
    row = dict(kind="modify_user_address" if account else "modify_address",
               op_id="OP-test", order_id=args.get("order_id", ""), status="displayed",
               displayed_turn=5, display_text=display, args=args)
    previous = ("Please review...\n\n" + display + "\n\nStill open from your earlier requests:\n"
                "- Order item change for order #W1234500: not prepared yet\n"
                "Let me know if you would like to continue with them.")
    decision = dict(op_id="OP-test", turn=6, approved=1,
                    source="classifier", category="unconditional_approve")
    return previous, [row], [decision]


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("ORDERWEAVE_FLOW_V4")
    assert select_commits(MESSAGE, *preview()) == []


@pytest.mark.parametrize("account,qualifier", [(False, "shipping"), (True, "default")])
def test_read_back_after_full_display(account, qualifier):
    context = preview(account)
    assert select_commits(MESSAGE, *context) == ["OP-test"]
    assert select_commits(f"I approve the {qualifier} address update to {ADDRESS}", *context) == ["OP-test"]
    assert context == preview(account)


@pytest.mark.parametrize("message", [
    MESSAGE.replace("75202", "75203"), MESSAGE.replace("Apt 2A, ", ""),
    MESSAGE.replace("address change", "default address change"),
    MESSAGE + " If it's free.", MESSAGE + " Please also cancel the order.",
    MESSAGE + " Wait, don't do that.", MESSAGE.replace("proceed", "do not proceed"),
    MESSAGE[:-1] + "?",
])
def test_modified_or_mixed_message(message):
    assert select_commits(message, *preview()) == []


@pytest.mark.parametrize("changes", [
    {"turn": 7}, {"source": None}, {"approved": False}, {"category": "conditional"},
])
def test_must_have_prior_classifier_authority(changes):
    previous, rows, decisions = preview()
    decisions[0].update(changes)
    assert select_commits(MESSAGE, previous, rows, decisions) == []


@pytest.mark.parametrize("changes", [
    {"args": None}, {"args": {"order_id": "#W1234500"}}, {"superseded_by": "OP-next"},
    {"consumed_at": "yesterday"}, {"display_text": ""}, {"displayed_turn": 4},
])
def test_invalid_pending(changes):
    previous, rows, decisions = preview()
    rows[0].update(changes)
    assert select_commits(MESSAGE, previous, rows, decisions) == []


def test_full_unique_preview_and_unchanged_arguments_required():
    previous, rows, decisions = preview()
    for changed in (previous.replace("75202", "75203"), "Operation ID: OP-test",
                    previous + "\nOperation ID: OP-another", previous * 2):
        assert select_commits(MESSAGE, changed, rows, decisions) == []
    assert select_commits(MESSAGE, previous, rows + [dict(rows[0], op_id="OP-next")],
                          decisions + [dict(decisions[0], op_id="OP-next")]) == []
    rows[0]["args"]["city"] = "Houston"
    assert select_commits(MESSAGE, previous, rows, decisions) == []


def detail_preview(kind):
    _, rows, decisions = preview()
    suffix = rows[0]["display_text"].splitlines()[-1]
    args = {"order_id": "#W1234500"}
    if kind == "cancel":
        args["reason"] = "ordered by mistake"
        display = (
            "ORDER CANCELLATION DETAILS (PENDING CONFIRMATION)\n"
            "Operation ID: OP-test\n"
            "Order: #W1234500 (status: pending)\n"
            "Items in this entire order: Lamp\n"
            "Reason: ordered by mistake\n"
            "Refund amount: $100.00 to the original payment methods\n"
        )
    else:
        args.update(item_ids=["1234567890"], new_item_ids=["2234567890"],
                    payment_method_id="paypal_1234")
        display = (
            "EXCHANGE REQUEST DETAILS (PENDING CONFIRMATION)\n"
            "Operation ID: OP-test\n"
            "Order: #W1234500 (status: delivered)\n"
            "Items:\n"
            "- Lamp (item_id: 1234567890, color: blue), price $100.00\n"
            "New items:\n"
            "- Lamp (item_id: 2234567890, color: red), price $270.68\n"
            "Price difference: $170.68 to pay\n"
            "Payment method for the difference: PayPal (paypal_1234)\n"
        )
    rows[0].update(kind=kind, display_text=display + suffix, args=args)
    return display + suffix, rows, decisions


EXCHANGE = "Confirm the exchange, item ID 1234567890, $170.68 by PayPal"
CANCEL = "I'd like to confirm cancellation of #W1234500 by mistake. Yes, please proceed."


@pytest.mark.parametrize("kind,message", [
    ("cancel", CANCEL), ("exchange", EXCHANGE),
    ("exchange", EXCHANGE.replace("exchange", "exchange for order #W1234500")
     .replace("1234567890", "1234567890 for new item ID 2234567890")),
])
def test_explicit_confirmation(kind, message, monkeypatch):
    previous, rows, decisions = detail_preview(kind)
    assert select_commits(message, previous, rows, decisions) == ["OP-test"]
    assert select_commits(message, previous, rows, [dict(decisions[0], approved=False)]) == []
    assert select_commits(message, previous, rows, [dict(decisions[0], turn=7)]) == []
    monkeypatch.delenv("ORDERWEAVE_FLOW_V4")
    assert select_commits(message, previous, rows, decisions) == []


@pytest.mark.parametrize("message", [
    CANCEL.replace("#W1234500", "#W1234501"), CANCEL.replace("by mistake", "no longer needed"),
    CANCEL.replace("cancellation", "exchange"), CANCEL + " Unless the refund takes too long.",
])
def test_cancellation_requires_order_and_reason(message):
    assert select_commits(message, *detail_preview("cancel")) == []


@pytest.mark.parametrize("message", [
    EXCHANGE.replace("1234567890", "2234567890"), EXCHANGE.replace("item ID", "new item ID"),
    EXCHANGE.replace("exchange", "return"), EXCHANGE.replace("PayPal", "my card"),
    EXCHANGE.replace("exchange", "exchange for order #W1234501"),
    EXCHANGE.replace("170.68", "170.69"), EXCHANGE.replace("$", "refund $"),
    EXCHANGE + " and cancel #W1234500", EXCHANGE + " if there is no fee",
])
def test_wrong_order_action_amount_method_or_direction(message):
    assert select_commits(message, *detail_preview("exchange")) == []


@pytest.mark.parametrize("old,new", [
    ("to pay", "to refund"), ("paypal_1234", "paypal_1235"),
    ("$270.68", "$271.68"), ("2234567890", "2234567891"),
    ("#W1234500", "#W1234501"), ("1234567890", "1234567891"),
])
def test_mismatched_preview(old, new):
    previous, rows, decisions = detail_preview("exchange")
    rows[0]["display_text"] = previous.replace(old, new)
    assert select_commits(EXCHANGE, rows[0]["display_text"], rows, decisions) == []
