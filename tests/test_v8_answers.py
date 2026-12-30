"""Bound account and price inquiries with fictional, isolated data."""
from copy import deepcopy
from unittest import TestCase

from agents.v8_answers import answer, stock_answer


class Store:
    owner = "a"

    def __init__(self):
        self.calls = []
        self.inventory = {
            "a": dict(available=False, price=1, options={"fabric": "linen"}),
            "b": dict(available=True, price=29.03, options={"fabric": "cotton", "size": "M"}),
            "c": dict(available=True, price="35.99", options={"fabric": "wool", "size": "L"})}

    def bound_user_id(self, *session):
        return self.owner

    def list_all_product_types(self, *session):
        self.calls.append("list_all_product_types")
        return dict(success=True, product_types={"T-Shirt": "p", "Sneakers": "q"})

    def get_product_details(self, *session, product_id, include_unavailable):
        self.calls.append("get_product_details")
        return dict(success=True, product=dict(product_id=product_id, name="T-Shirt", variants=self.inventory))


class Answers(TestCase):
    def setUp(self):
        self.store = Store()
        self.user = dict(user_id="a", email="alex@example.invalid", address={"zip": "01234"},
                         name=dict(first_name="Alex", last_name="Pine"), orders=["#W2"],
                         payment_methods={"gc-internal": dict(source="gift_card", balance=41.3),
                                          "credit-internal": dict(source="credit_card", brand="visa", last_four="0104")})
        self.orders = {"#W2": dict(user_id="a", order_id="#W2", status="pending",
                                   payment_history=[dict(transaction_type="payment", payment_method_id="credit-internal")])}

    def ask(self, question):
        before = deepcopy((self.orders, self.user, self.store.inventory))
        result = answer(self.store, ("c", "s"), "a", self.orders, self.user, question)
        self.assertEqual(before, (self.orders, self.user, self.store.inventory))
        return result

    def test_account_questions_from_intake(self):
        self.orders["#W2"]["payment_history"].append(dict(transaction_type="payment", payment_method_id="gc-internal"))
        text, traces = self.ask("Hello, I'm Alex Pine. How much is left on my gift card? Also, which credit card "
                                "did I use for a recent order? My name is Alex Pine. My email address is [email].")
        self.assertIn("$41.30", text)
        self.assertIn("Visa ending in 0104", text)
        self.assertNotIn("internal", text)
        self.assertFalse(traces)
        self.assertFalse(self.store.calls)

    def test_multiple_orders_require_real_chronology(self):
        self.orders["#W9"] = dict(self.orders["#W2"], order_id="#W9")
        self.user["orders"].append("#W9")
        question = "Gift card balance and which card I used for my last order?"
        response = self.ask(question)[0]
        self.assertIn("$41.30", response)
        self.assertIn("Which order", response)
        self.assertNotIn("0104", response)
        self.orders["#W2"]["created_at"] = "2024-08-02T00:00:00Z"
        self.orders["#W9"]["created_at"] = "2024-03-20T12:00:00Z"
        self.assertIn("#W2", self.ask(question)[0])
        self.assertIn("#W9", self.ask("Which card did I use for order #W9?")[0])

    def test_even_if_no_option_is_in_budget(self):
        text, traces = self.ask("I'm looking for information about the cheapest T-shirt. "
                                "What options are priced under $29.03? I'm Alex Pine and my ZIP code is 01234. "
                                "I'm not sure about my email address right now.")
        self.assertIn("No in-stock", text)
        self.assertIn("$29.03", text)
        self.assertIn("cotton", text)
        self.assertIn("size M", text)
        self.assertNotIn("linen", text)
        self.assertEqual(self.store.calls, [t["tool_name"] for t in traces])
        self.assertEqual(traces[-1]["input"], dict(product_id="p", include_unavailable=True))
        self.assertEqual(traces[-1]["result"]["product"]["variants"], self.store.inventory)
        self.assertTrue(all(t["success"] and t["result_success"] and t["agent_type"] == "retail" for t in traces))

    def test_inclusive_cap_and_stock(self):
        text = self.ask("What T-Shirt options cost at most $29.03?")[0]
        self.assertIn("cotton", text)
        self.assertNotIn("wool", text)
        self.assertNotIn("No in-stock", text)
        self.store.inventory["c"]["price"] = 29.03
        text = self.ask("What's the cheapest T-Shirt?")[0]
        self.assertIn("wool", text)
        self.assertIn("cotton", text)
        for item in self.store.inventory.values():
            item["available"] = False
        self.assertIn("in stock", self.ask("Which T-Shirts cost less than $30?")[0])

    def test_balance_without_implicit_card_disclosure(self):
        text = self.ask("How much is on my gift card?")[0]
        self.assertNotIn("0104", text)
        self.assertIn("$41.30", text)
        self.user["payment_methods"]["another"] = dict(source="gift_card", balance=60)
        self.assertIn("Which one", self.ask("My gift card balance?")[0])
        self.assertIn("pending", self.ask("What is the status of order #W2?")[0])

    def test_rejects_ambiguous_or_action_requests(self):
        for s in ("Change order #W2 to my gift card and tell me the balance.",
                  "What is the balance of my friend's gift card?", "Gift card balance for someone else?",
                  "What is the balance of my gift card? My email is other@example.invalid.",
                  "Which card did I use on #W3?", "Which credit card numbers are saved?",
                  "Cheapest pink T-shirt?", "How much is the cheapest T-shirt or Sneakers?",
                  "Cheapest T-shirt below $30 or $60?", "Please buy the cheapest T-Shirt.",
                  "What is my gift card balance and how do I return the shirt?"):
            with self.subTest(text=s):
                self.assertIsNone(self.ask(s))

    def test_price_and_balance_together(self):
        for message in ("What's my gift card balance and what's the cheapest T-shirt under $40?",
                        "Which T-shirts are priced under $40? Also, what's my gift card balance?",
                        "My gift card balance and which card did I use for #W2? Cheapest T-shirt?"):
            with self.subTest(message=message):
                text, traces = self.ask(message)
                self.assertIn("$41.30", text)
                self.assertIn("$29.03", text)
                self.assertEqual(len(traces), 2)
        self.assertIsNone(self.ask("What's my gift card balance and what's the cheapest pink T-shirt?"))
        self.assertIsNone(self.ask("Apply my gift card balance to the cheapest T-shirt."))

    def test_list_available_choices_alongside_minimum(self):
        text = self.ask("Cheapest T-shirt? What options do you have under $40?")[0]
        self.assertIn("$29.03", text)
        self.assertIn("$35.99", text)
        self.assertNotIn("linen", text)

    def stock_fixture(self):
        self.store.inventory = {
            "one": dict(available=True, price=7, options={"color": "green", "size": "L", "fabric": "cotton"}),
            "two": dict(available=True, price=8, options={"color": "green", "size": "L", "fabric": "wool"}),
            "three": dict(available=False, price=9, options={"color": "navy", "size": "S", "fabric": "cotton"}),
            "four": dict(available=True, price=12, options={"color": "navy", "size": "M", "fabric": "wool"}),
        }

    def test_combination_stock_counts_distinguish_unavailable_variants(self):
        self.stock_fixture()
        for message in ("How many of each T-shirt option (green L and navy S) are available?",
                        "Is there availability for a green large T-shirt and a navy small T-shirt?",
                        "Are both the green size L T-shirt and the navy size S T-shirt available online?"):
            with self.subTest(message=message):
                response, traces = self.ask(message)
                self.assertIn("3 in-stock variants", response)
                self.assertIn("2 variants match color green, size L", response)
                self.assertIn("No in-stock variant matches color navy, size S", response)
                self.assertEqual(len(traces), 2)
        self.assertIsNone(self.ask("Are green and navy medium T-shirts available?"))
        self.assertIsNone(self.ask("Are there green and ultramarine T-shirts available?"))

    def test_stock_with_order_context(self):
        self.stock_fixture()
        self.orders["#W2"]["items"] = [{"product_id": "p"}]
        self.orders["#W9"] = dict(self.orders["#W2"], order_id="#W9")
        self.user["orders"].append("#W9")
        message = "I'd like help with the T-Shirts from order #W2 and #W9. How many options are available online?"
        self.assertIn("3 in-stock variants", self.ask(message)[0])
        self.orders["#W9"]["items"] = [{"product_id": "q"}]
        self.assertIsNone(self.ask(message))
        self.assertIsNone(self.ask("How many T-shirt options are available from order #W200?"))

    def test_standalone_inventory_clause_does_not_swallow_an_action(self):
        self.stock_fixture()
        prefix = "I'm calling to check how many T-shirt options are currently available online."
        for extra in ("I need to return my sneakers.", "Also exchange my T-shirt for a different size."):
            msg = prefix + " " + extra
            self.assertIsNone(self.ask(msg))
            result = stock_answer(self.store, ("c", "s"), "a", self.orders, self.user, msg)
            self.assertIn("3 in-stock variants", result[0])
            self.assertEqual(len(result[1]), 2)
        self.assertIsNone(stock_answer(self.store, ("c", "s"), "a", self.orders, self.user,
                                       "Exchange my shirt for any available T-shirt."))
        self.store.owner = "not-a"
        self.assertIsNone(stock_answer(self.store, ("c", "s"), "a", self.orders, self.user, prefix))

    def test_security_checks(self):
        self.store.owner = "other"
        self.assertIsNone(self.ask("What is my gift card balance?"))
        self.store.owner = "a"
        self.orders["#W2"]["user_id"] = "other"
        self.assertIsNone(self.ask("What is my gift card balance?"))
        self.assertFalse(self.store.calls)

    def test_rebinding_while_reading(self):
        read = self.store.get_product_details

        def changed(*args, **kwargs):
            self.store.owner = None
            return read(*args, **kwargs)

        self.store.get_product_details = changed
        self.assertIsNone(self.ask("What is the cheapest T-shirt?"))
