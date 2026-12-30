"""Offline checks with invented account data for V8.2 inquiries."""
from copy import deepcopy
from unittest import TestCase

from agents.v8_inquiries import answer, supplement


class Store:
    owner = "bound"

    def bound_user_id(self, *_):
        return self.owner

    def list_all_product_types(self, *_):
        return {"success": True, "product_types": {"Headset": "p"}}

    def get_product_details(self, *_, product_id, include_unavailable):
        return dict(success=True, product=dict(name="Headset", product_id=product_id, variants={
            "new": dict(price=49.50, available=True, options=dict(color="blue")),
        }))


def item(code, name, price, **options):
    return dict(name=name, item_id=code, product_id=code[:1], price=price, options=options)


class Inquiries(TestCase):
    def setUp(self):
        self.store = Store()
        self.user = dict(user_id="bound", orders=["#W2"], payment_methods={
            "old-internal": dict(source="credit_card", brand="visa", last_four="2345"),
            "gift-internal": dict(source="gift_card", balance=38.09),
            "other-internal": dict(source="credit_card", brand="mastercard", last_four="4321"),
        })
        self.order = dict(order_id="#W2", user_id="bound", status="pending", items=[
            item("100001", "Headset", 53.09, color="black", **{"battery life": "18 hours"}),
            item("200001", "Hoodie", 45.19, color="blue", material="cotton", size="M"),
            item("200002", "Hoodie", 44.03, color="red", material="fleece", size="L"),
        ], payment_history=[dict(transaction_type="payment", amount=142.31,
                                 payment_method_id="old-internal")])
        self.orders = {"#W2": self.order}

    def ask(self, message, fn=answer):
        before = deepcopy((self.user, self.orders))
        response = fn(self.store, ("c", "s"), "bound", self.orders, self.user, message)
        self.assertEqual(before, (self.user, self.orders))
        return response

    def test_price_and_specs_named_not_just_values(self):
        reply, traces = self.ask("I have a question about the headset I bought. What was its price and battery life?")
        self.assertFalse(traces)
        self.assertIn("$53.09", reply)
        self.assertIn("battery life is 18 hours", reply)
        self.assertIn("color is black", reply)
        self.assertNotIn("Hoodie", reply)

    def test_two_purchases_and_specific_id(self):
        reply = self.ask("Which two hoodies did I order and what materials are they made of?")[0]
        self.assertIn("material is cotton", reply)
        self.assertIn("material is fleece", reply)
        self.assertIn("$45.19", reply)
        self.assertIn("$44.03", reply)
        target = self.ask("What was the price for item 200002 on order #W2?")[0]
        self.assertNotIn("cotton", target)
        self.assertIn("fleece", target)

    def test_total_is_exact_and_counts_each_purchase(self):
        self.assertIn("$142.31", self.ask("What's the total for order #W2?")[0])
        self.assertIn("paid $142.31", self.ask("How much did I pay for my most recent order?")[0])
        self.order["payment_history"].append(dict(transaction_type="refund", amount=18.09))
        self.assertIn("$124.22", self.ask("How much did I pay for order #W2?")[0])
        self.assertIn("$142.31", self.ask("What was the total cost of order #W2?")[0])

    def test_recent_requires_evidence_and_mixed_product_questions_stay_separate(self):
        self.user["orders"].append("#W9")
        self.orders["#W9"] = dict(self.order, order_id="#W9", items=[
            item("200003", "Hoodie", 32.50, color="black", material="silk")])
        self.assertIn("Which order", self.ask("How much did I pay for my most recent order?")[0])
        message = ("Keep order #W9 instead of cancelling. "
                   "I ordered two hoodies in a separate order. Which two hoodies are they in that same order?")
        self.assertIsNone(self.ask(message))
        text = self.ask(message, supplement)[0]
        self.assertIn("cotton", text)
        self.assertNotIn("silk", text)

    def test_payment_questions_survive_actions_but_do_not_authorize_them(self):
        message = ("Check the balance on my gift card and tell me which credit card I used on my recent order. "
                   "Can I use my gift card to pay for the order? If not, switch to Mastercard.")
        self.assertIsNone(self.ask(message))
        reply, traces = self.ask(message, supplement)
        for word in ("$38.09", "Visa ending in 2345", "cannot cover", "$142.31"):
            self.assertIn(word, reply)
        self.assertFalse(traces)
        self.assertNotIn("internal", reply)
        self.assertNotIn("4321", reply)

    def test_only_requested_account_facts(self):
        reply = self.ask("What is my gift card balance? Also cancel #W2.", supplement)[0]
        self.assertIn("$38.09", reply)
        self.assertNotIn("Visa", reply)
        reply = self.ask("Which card did I use for order #W2? Change my shipping address.", supplement)[0]
        self.assertIn("Visa", reply)
        self.assertNotIn("$38.09", reply)
        self.assertIsNone(self.ask("Switch my payment to another card.", supplement))
        self.assertIsNone(self.ask("Please apply my gift card balance to the order.", supplement))

    def test_do_not_infer_balance_in_payment_actions(self):
        for message in ("Check my order and apply my gift card balance.",
                        "Can I use my gift card for my next purchase?",
                        "Please tell me if I can use my gift card balance for a new order."):
            self.assertIsNone(self.ask(message, supplement))
        message = "Can I use my gift card balance to pay for order #W2? If not, switch to Visa."
        text = self.ask(message, supplement)[0]
        self.assertIn("cannot cover", text)
        self.assertNotIn("$38.09", text)
        self.assertNotIn("2345", text)

    def test_recent_product_does_not_disclose_other_orders(self):
        self.user["orders"].append("#W9")
        self.orders["#W9"] = dict(self.order, order_id="#W9", items=[
            item("200003", "Hoodie", 32.50, color="black", material="silk")])
        message = "What is the material of the hoodie in my latest order?"
        self.assertNotIn("cotton", self.ask(message)[0])
        self.orders["#W9"]["created_at"] = "2026-02-03"
        self.order["created_at"] = "2026-01-03"
        text = self.ask(message)[0]
        self.assertIn("silk", text)
        self.assertNotIn("cotton", text)
        self.assertIsNone(self.ask("What was the total for order #999?"))

    def test_stock_path_still_traces_actual_reads(self):
        text = "How many Headset options are available online?"
        reply, traces = self.ask(text)
        self.assertIn("1 in-stock", reply)
        self.assertEqual([t["tool_name"] for t in traces], ["list_all_product_types", "get_product_details"])
        mixed = text + " Please return my hoodie."
        self.assertIsNone(self.ask(mixed))
        self.assertEqual(self.ask(mixed, supplement)[0], reply)

    def test_untrusted_requests_and_no_swallowing_actions(self):
        for message in ("Exchange the headset I ordered and check its price.",
                        "Cancel order #W2 and tell me the total cost.",
                        "Please add a cheaper Headset to my order.",
                        "What was the price of the headset I ordered on #W77?",
                        "What was the price of my friend's headset?", "What is the price of my item 999999?"):
            with self.subTest(message=message):
                self.assertIsNone(self.ask(message))
        self.assertIsNone(self.ask("Tell me my sister's gift card balance. Cancel #W2.", supplement))

    def test_ownership_and_rebinding(self):
        for method in (answer, supplement):
            self.store.owner = "other"
            self.assertIsNone(self.ask("What is my gift card balance?", method))
            self.store.owner = "bound"
            self.order["user_id"] = "other"
            self.assertIsNone(self.ask("What is my gift card balance?", method))
            self.order["user_id"] = "bound"
        self.store.bound_user_id = lambda *args, it=iter(["bound", "other"]): next(it)
        self.assertIsNone(self.ask("What did my headset cost?"))
