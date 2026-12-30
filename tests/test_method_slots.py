"""Payment slots use only synthetic, single-order fixtures."""
from copy import deepcopy

import pytest

from agents.retail_method_slots import method_slot


V, M, P, G = "credit_card_1", "credit_card_2", "paypal_3", "gift_card_4"
OID = "#W1234567"


def account(kind, original=V):
    status = "pending" if kind in ("modify_items", "modify_payment") else "delivered"
    order = dict(order_id=OID, user_id="one", status=status, payment_history=[
        dict(transaction_type="payment", payment_method_id=original)])
    user = dict(user_id="one", payment_methods={
        V: dict(source="credit_card", brand="visa", last_four="0017"),
        M: dict(source="credit_card", brand="mastercard", last_four="8421"),
        P: dict(source="paypal"), G: dict(source="gift_card", balance=500),
    })
    return order, user


@pytest.mark.parametrize("kind,original,text,expected", [
    ("modify_payment", V, f"I'd like to switch the payment on {OID} from my Visa to my Mastercard ending in 8421.", M),
    ("modify_payment", P, "Change payment from PayPal to Visa ending in 0017.", V),
    ("modify_payment", V, "Switch payment from my original credit card to my gift card.", G),
    ("modify_payment", P, "Change payment to my card ending with 8421.", M),
    ("modify_payment", V, "Switch from my Visa ending in 0017 to my PayPal.", P),
    ("modify_payment", V, f"Can you change the payment for {OID} to my saved Mastercard ending in 8421?", M),
    ("modify_payment", M, f"Could you please switch the payment for {OID} from Mastercard to PayPal?", P),
    ("return", G, "Please refund my original gift card.", G),
    ("return", P, "Refund my original PayPal account.", P),
    ("return", P, "Return my shoes with the refund going back to PayPal.", P),
    ("return", V, "Refund to the gift card on file.", G),
    ("return", V, "Use my original card.", V),
    ("return", V, "Use my original payment method.", V),
    ("return", M, "Please refund the Mastercard ending in 8421 that I used.", M),
    ("return", V, "Visa ending in 0017", V),
    ("exchange", V, f"Exchange the 2024 camera on {OID} with CF card storage. Charge the $1234.00 difference to my original Visa ending in 0017.", V),
    ("exchange", M, "Refund the price difference to PayPal.", P),
    ("exchange", M, "Exchange the 2024 camera for 5x zoom with CF card storage. Refund the difference to PayPal.", P),
    ("exchange", G, "Use the gift card I paid with for the extra cost.", G),
    ("exchange", M, "Can I exchange the 25ft hose for blue? Put any difference on my original Mastercard.", M),
    ("modify_items", V, "Please put the $17.25 difference on the credit card ending in 8421.", M),
    ("modify_items", G, "Credit any difference to the original gift card.", G),
    ("modify_items", G, "Change to the 30-50 lb set. Send the price difference back to PayPal.", P),
    ("modify_items", M, "Charge the difference to the same card.", M),
    ("modify_items", P, "Pay the extra cost with my original PayPal.", P),
])
def test_unique_choice(kind, original, text, expected):
    order, profile = account(kind, original)
    before = deepcopy((order, profile))
    assert method_slot(kind, text, order, profile) == expected
    assert (order, profile) == before


@pytest.mark.parametrize("kind,text", [
    ("modify_payment", "Change the payment from Mastercard to PayPal."),
    ("modify_payment", "Can I change my payment to PayPal?"),
    ("modify_payment", "Can you explain how to change the payment to PayPal?"),
    ("modify_payment", "Can you change my payment to PayPal if there is no fee?"),
    ("modify_payment", "Change payment from Visa ending in 8421 to PayPal."),
    ("modify_payment", "Change payment from my Visa to the original card."),
    ("modify_payment", "Switch payment from Visa to Visa."),
    ("modify_payment", "Use PayPal for the price difference."),
    ("modify_payment", "Change payment to PayPal for the extra cost."),
    ("modify_payment", "Change payment to PayPal for the refund."),
    ("modify_payment", "PayPal"),
    ("modify_payment", "Switch the shirt from red to blue, charge PayPal."),
    ("modify_items", "Switch the payment from Visa to PayPal."),
    ("return", "Please refund to PayPal."),
    ("return", "Refund my Mastercard ending in 8421."),
    ("return", "Please refund the difference to my gift card."),
    ("return", "Refund to a gift card I paid with."),
    ("return", "Refund to my original PayPal."),
    ("return", "Use the card I paid with unless my wife objects."),
    ("return", "Refund the item on #W9999999 to my Visa."),
    ("exchange", "Refund the difference to my original Visa ending in 8421."),
    ("exchange", "Use PayPal if possible."),
    ("exchange", "Use PayPal or my gift card."),
    ("exchange", "Use PayPal and Visa."),
    ("exchange", "Don't use PayPal."),
    ("exchange", "Charge the difference to my friend's card ending in 0017."),
    ("exchange", "Charge the difference to my credit card."),
    ("exchange", "Charge the difference to Visa ending in 00177."),
    ("exchange", "Charge the difference to Visa ending in 0017 and Mastercard ending in 8421."),
    ("exchange", "Use my spouse’s PayPal."),
    ("exchange", "I paid with my Visa."),
    ("exchange", "Please exchange the coat. I paid with my credit card."),
    ("exchange", "Can I use PayPal? Please use my Visa."),
    ("exchange", "Can I use PayPal?"),
    ("exchange", "Use paypal_3."),
    ("exchange", "Upgrade the 2024 camera to 128GB SD card storage."),
    ("cancel", "Refund to Visa."),
])
def test_no_guessing(kind, text):
    assert method_slot(kind, text, *account(kind)) is None


def test_explicit_original_distinguishes_saved_methods():
    order, user = account("exchange", G)
    user["payment_methods"]["gift_card_5"] = dict(source="gift_card", balance=200)
    assert method_slot("exchange", "Use a gift card for the difference.", order, user) is None
    assert method_slot("exchange", "Use the gift card I paid with for the difference.", order, user) == G
    order, user = account("exchange", V)
    user["payment_methods"]["credit_card_3"] = dict(source="credit_card", brand="visa", last_four="0017")
    assert method_slot("exchange", "Charge the Visa ending in 0017.", order, user) is None
    assert method_slot("exchange", "Charge my original Visa ending in 0017.", order, user) == V


def test_bad_or_stale_account_data_is_not_a_choice():
    order, user = account("return")
    for invalid in (dict(user_id="other"), dict(status="pending"), dict(payment_history=[]),
                    dict(payment_history=order["payment_history"] * 2), dict(payment_history=[{}])):
        assert method_slot("return", "Use my original Visa.", {**order, **invalid}, user) is None
    del user["payment_methods"][V]
    assert method_slot("return", "Use my original Visa.", order, user) is None


@pytest.fixture
def switched(monkeypatch):
    for flag in ("TASKS_V3", "FLOW_V4", "COMPOSE_V5", "STATE_V6", "SEQUENCE_V62", "EXPLICIT_V63"):
        monkeypatch.setenv("ORDERWEAVE_" + flag, "1")
    order, user = account("modify_items")
    user["orders"] = [OID]
    order["items"] = [dict(price=0.1), dict(price=0.2)]
    order["payment_history"] = [
        dict(transaction_type=kind, payment_method_id=key, amount=0.3)
        for kind, key in [("payment", V), ("payment", M), ("refund", V)]
    ]
    return order, user


_EXPLICIT = "Use my Mastercard ending in 8421 for the difference."


@pytest.mark.parametrize("text", [
    _EXPLICIT,
    "Please put the price difference on my credit card ending with 8421.",
    f"For {OID}, please change the coat to size L. " + _EXPLICIT,
    "Charge any difference to my Mastercard ending in 8421.",
    "Card ending in 8421",
    "Please refund the difference to my Mastercard ending in 8421.",
])
def test_switched_payment_recognizes_an_explicit_difference_card(switched, text):
    before = deepcopy(switched)
    assert method_slot("modify_items", text, *switched) == M
    assert switched == before


@pytest.mark.parametrize("flag", ["EXPLICIT_V63", "SEQUENCE_V62", "STATE_V6", "COMPOSE_V5", "FLOW_V4"])
def test_switched_payment_needs_each_gate(switched, monkeypatch, flag):
    monkeypatch.delenv("ORDERWEAVE_" + flag)
    assert method_slot("modify_items", _EXPLICIT, *switched) is None


@pytest.mark.parametrize("text", [
    "Use my original payment method.", "Use my original Mastercard ending in 8421.",
    "Use the same card ending in 8421.", "Use the current Mastercard ending in 8421.",
    "Use Mastercard.", "Use my gift card.", "Use PayPal.", "I used my Mastercard ending in 8421.",
    "Can I use my Mastercard ending in 8421?", "Use the card ending in 8421 if possible.",
    "Use a Visa ending in 8421.", "Use my Mastercard ending in 8421 or PayPal.",
    "Use my Mastercard ending in 8421 for the whole order.",
    "Charge the same card. " + _EXPLICIT, "Use my card ending in 0017. " + _EXPLICIT,
    "Switch the payment to my Mastercard ending in 8421.",
    "For #W7654321, change the size. " + _EXPLICIT,
])
def test_switched_payment_requires_one_unconditional_explicit_choice(switched, text):
    assert method_slot("modify_items", text, *switched) is None


@pytest.mark.parametrize("index,patch", [
    (0, dict(amount=0.31)), (1, dict(amount=0.29)), (2, dict(amount=0.301)),
    (2, dict(amount=-0.3)), (2, dict(amount=None)), (2, dict(amount=True)),
    (1, dict(amount=float("nan"))), (1, dict(amount=float("inf"))),
    (1, dict(payment_method_id=V)), (1, dict(payment_method_id="unknown")),
    (2, dict(payment_method_id=M)), (2, dict(transaction_type="payment")),
    (1, dict(transaction_type="refund")), (1, dict(order_id="#W9999999")), (2, dict(user_id="other")),
])
def test_switched_payment_requires_exact_reversal(switched, index, patch):
    order, user = switched
    order["payment_history"][index].update(patch)
    assert method_slot("modify_items", _EXPLICIT, order, user) is None


def test_switched_payment_rejects_stale_records_and_other_writes(switched):
    order, user = switched
    rows = order["payment_history"]
    for changed in [dict(payment_history=rows[:-1]), dict(payment_history=rows + [rows[1]]),
                    dict(payment_history=[rows[0], rows[2], rows[1]]), dict(user_id=None),
                    dict(status=None), dict(order_id=None), dict(items=[dict(price=0.29)])]:
        assert method_slot("modify_items", _EXPLICIT, dict(order, **changed), user) is None
    assert method_slot("modify_items", _EXPLICIT, order, dict(user, orders=[])) is None
    for kind in ("return", "exchange", "modify_payment"):
        status = "pending" if kind == "modify_payment" else "delivered"
        assert method_slot(kind, _EXPLICIT, dict(order, status=status), user) is None
    user["payment_methods"][M]["user_id"] = "other"
    assert method_slot("modify_items", _EXPLICIT, order, user) is None
    del user["payment_methods"][M]["user_id"]
    user["payment_methods"]["credit_card_3"] = dict(user["payment_methods"][M])
    assert method_slot("modify_items", _EXPLICIT, order, user) is None
