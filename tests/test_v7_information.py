"""Isolated authenticated factual answer tests, using invented inventory."""
from copy import deepcopy
from unittest import TestCase

from agents.v7_information import answer


class Catalog:
    bound = "customer"

    def __init__(self):
        self.calls = []
        self.rows = {
            "a": dict(price=3.25, options={"size": "small"}, available=True),
            "b": dict(price=6, options={"size": "large"}, available=True),
            "c": dict(price=1, options={"size": "medium"}, available=False),
        }

    def bound_user_id(self, *session):
        return self.bound

    def list_all_product_types(self, *session):
        self.calls.append("list_all_product_types")
        return dict(success=True, product_types={"Travel Mug": "p", "Raincoat": "q"})

    def get_product_details(self, *session, product_id, include_unavailable):
        self.calls.append("get_product_details")
        return dict(success=True, product=dict(name="Travel Mug", product_id=product_id, variants=self.rows))


class Information(TestCase):
    def setUp(self):
        self.store = Catalog()
        addr = dict(address1="9 Plain Road", address2="", city="Albany", state="NY", zip="12201", country="USA")
        self.user = dict(user_id="customer", orders=["#W123"], address=addr)
        self.orders = {"#W123": dict(user_id="customer", order_id="#W123", status="processed",
                                    address=dict(addr, address1="3 Main Street", address2="Unit A"),
                                    items=[dict(name="Travel Mug", product_id="p")],
                                    fulfillments=[dict(tracking_id=["ABC-123", "Z09"])])}

    def ask(self, message):
        before = deepcopy((self.orders, self.user))
        result = answer(self.store, ("c", "s"), "customer", self.orders, self.user, message)
        self.assertEqual(before, (self.orders, self.user))
        return result

    def test_catalog_and_traces(self):
        reply, traces = self.ask("How many Travel Mug variants are available and what are the lowest and highest prices?")
        for value in ("2 in-stock", "$3.25", "$6.00", "small", "large"):
            self.assertIn(value, reply)
        self.assertNotIn("medium", reply)
        self.assertEqual(self.store.calls, [t["tool_name"] for t in traces])
        self.assertEqual(traces[-1]["result"]["product"]["variants"], self.store.rows)
        self.assertEqual(traces[-1]["input"]["product_id"], "p")
        self.assertTrue(all(t["success"] and t["result_success"] and t["agent_type"] == "retail" for t in traces))

    def test_order_scoped_and_price_tie(self):
        self.store.rows["b"]["price"] = 3.25
        reply, traces = self.ask("What is the cheapest Travel Mug on order #W123?")
        self.assertIn("large", reply)
        self.assertIn("small", reply)
        self.assertEqual(len(traces), 1)

    def test_no_stock(self):
        for row in self.store.rows.values():
            row["available"] = False
        self.assertIn("0 in-stock", self.ask("How many Travel Mug variants are available?")[0])

    def test_shipping(self):
        reply, traces = self.ask("What is the status and tracking number for #W123?")
        self.assertFalse(traces)
        for value in ("processed", "ABC-123", "Z09"):
            self.assertIn(value, reply)
        self.assertIn("9 Plain Road", self.ask("What's my default address?")[0])
        self.assertIn("Unit A", self.ask("Where is order #W123 shipping to?")[0])
        self.assertFalse(self.store.calls)

    def test_decline_mixed_or_unknown_requests(self):
        for text in ("Change my default address", "Tracking for #W124", "Status of #W123 and #W777?",
                     "Can you modify order #W123 and tell me its status?", "My billing address?",
                     "Cheapest gold Travel Mug?", "Cheapest Travel Mug or Raincoat?", "Are you there?"):
            with self.subTest(message=text):
                self.assertIsNone(self.ask(text))

    def test_ambiguous_shipping_or_other_person(self):
        self.assertIsNone(self.ask("What's Alice's default address?"))
        self.orders["#W123"]["fulfillments"] = []
        self.assertIsNone(self.ask("What is the tracking number for #W123?"))
        self.orders["#W124"] = dict(self.orders["#W123"], order_id="#W124")
        self.user["orders"].append("#W124")
        self.assertIsNone(self.ask("What is my order status?"))
        self.assertIn("processed", self.ask("What is the status for #W124?")[0])

    def test_ownership(self):
        self.store.bound = "different"
        self.assertIsNone(self.ask("What is the cheapest travel mug?"))
        self.store.bound = "customer"
        self.orders["#W123"]["user_id"] = "different"
        self.assertIsNone(self.ask("What's my default address?"))
        self.assertFalse(self.store.calls)
