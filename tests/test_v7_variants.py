"""Synthetic inventory for testing the V7 read-only variant resolver."""
from copy import deepcopy
from unittest import TestCase

from agents.v7_variants import resolve


def variant(code, price, available=True, **opts):
    return dict(item_id=code, price=price, available=available, options=opts)


def product(pid, name, *rows):
    return dict(product_id=pid, name=name, variants={v["item_id"]: v for v in rows})


class Catalog:
    def __init__(self):
        self.bound = "shopper"
        self.calls = []
        self.products = {
            "p": product("p", "Rain Coat",
                         variant("1000000001", 55, color="red", size="M"),
                         variant("1000000002", 55.31, color="blue", size="M"),
                         variant("1000000003", 50.03, color="blue", size="L"),
                         variant("1000000004", 80.05, color="grey", size="L"),
                         variant("1000000005", 11, False, color="red", size="L")),
            "q": product("q", "Travel Mug",
                         variant("2000000001", 9, capacity="1L", finish="matte"),
                         variant("2000000002", 16.47, capacity="1.5L", finish="matte"),
                         variant("2000000003", 10, capacity="2L", finish="gloss")),
        }

    def bound_user_id(self, client, conversation):
        return self.bound

    def get_product_details(self, client, conversation, pid):
        self.calls.append((client, conversation, pid))
        return {"success": True, "product": self.products[pid]}


class Variants(TestCase):
    def setUp(self):
        self.store = Catalog()
        lines = []
        for p in self.store.products.values():
            old = next(iter(p["variants"].values()))
            lines.append(dict(old, product_id=p["product_id"], name=p["name"]))
        lines[0]["price"] = 53.19
        self.order = dict(order_id="#W55", status="pending", user_id="shopper", items=lines)
        self.ids = [i["item_id"] for i in lines]

    def choose(self, text, ids=None):
        before = deepcopy((self.order, self.store.products))
        answer = resolve(self.store, ("client", "chat"), self.order, ids or self.ids[:1], text)
        self.assertEqual(before, (self.order, self.store.products))
        return answer

    def ask(self, text, ids=None):
        answer = self.choose(text, ids)
        self.assertEqual({"question"}, set(answer))
        self.assertTrue(answer["question"].endswith("?"))

    def test_current_catalog_and_order_price(self):
        self.assertEqual(self.choose("Change the red rain coat to blue in the same size."),
                         {"new_ids": ["1000000002"], "delta": 2.12})
        self.assertEqual(self.store.calls, [("client", "chat", "p")])
        self.store.products["p"]["variants"]["1000000002"]["available"] = False
        self.ask("Make my coat blue, same size.")

    def test_exact_id_alone_and_with_constraints(self):
        self.assertEqual(self.choose("Replace item 1000000001 with 1000000003.")["delta"], -3.16)
        self.assertEqual(self.choose("1000000004")["delta"], 26.86)
        for message in ("1000000001", "1000000002 in red", "1000000005", "2000000002",
                        "1000000002 and 1000000003", "1000000999, size L in gray"):
            with self.subTest(message=message):
                self.ask(message)

    def test_price_ranking_after_stock_and_constraints(self):
        for text, delta in (("The cheapest alternative", -3.16),
                            ("The most expensive one", 26.86),
                            ("Highest-priced blue rain coat", 2.12),
                            ("Lowest cost in gray", 26.86)):
            with self.subTest(text=text):
                self.assertEqual(self.choose(text)["delta"], delta)
        self.store.products["p"]["variants"]["1000000004"]["price"] = 50.03
        self.ask("The cheapest one")

    def test_source_and_desired_specs(self):
        self.order["status"] = "delivered"
        for text in ("Exchange the red medium coat for blue, size L",
                     "Change the red coat to a blue one, size large"):
            self.assertEqual(self.choose(text)["delta"], -3.16)
        self.ask("Blue instead of red.")
        self.assertEqual(self.choose("Large blue instead of medium red")["delta"], -3.16)
        self.ask("Change the grey coat to blue, size L")

    def test_variants_are_not_guessed(self):
        for text in ("blue", "a different version", "not the cheapest", "cheapest or most expensive",
                     "size L in red", "the cheapest in purple", "size 11 in blue",
                     "Make it blue and grey, size L", "cheapest in 20GB", "cheapest for #W56"):
            with self.subTest(text=text):
                self.ask(text)

    def test_two_products_preserve_order_and_cents(self):
        answer = self.choose("Exchange the Travel Mug for a 1.5 liter one and the Rain Coat for blue size L.",
                             self.ids)
        self.assertEqual(answer, {"new_ids": ["1000000003", "2000000002"], "delta": 4.31})
        self.assertEqual(self.choose("Switch both to their cheapest alternatives", self.ids[::-1]),
                         {"new_ids": ["2000000003", "1000000003"], "delta": -2.16})
        self.ask("Change the Rain Coat to gray and the Travel Mug to matte", self.ids)
        self.ask("Change the Rain Coat to gray", self.ids)
        self.ask("Make both of them gray", self.ids)
        self.ask("Cheapest", self.ids[:1] * 2)

    def test_binding_and_ownership_required(self):
        self.ask("Cheapest", ["9999999999"])
        self.store.bound = None
        self.ask("Cheapest")
        self.store.bound = "other"
        self.ask("Cheapest")
        self.assertEqual(self.store.calls, [])

    def test_unknown_attribute_and_order_number(self):
        self.ask("I want the cheapest silk rain coat.")
        self.ask("Cheapest size XL")
        self.ask("No blue, cheapest please")
        self.ask("Please pick the most expensive travel mug")
        self.assertEqual(self.choose("Cheapest rain coat on order #W55")["delta"], -3.16)
        self.assertEqual(self.choose("Change my coat to gray. My email is blue@example.org.")["delta"], 26.86)

    def test_joint_rank_and_two_explicit_changes(self):
        self.assertEqual(self.choose("Swap both the Rain Coat and Travel Mug for their cheapest versions",
                                     self.ids)["new_ids"], ["1000000003", "2000000003"])
        answer = self.choose("Replace 1000000001 with 1000000002; replace 2000000001 with 2000000003",
                             self.ids[::-1])
        self.assertEqual(answer, {"new_ids": ["2000000003", "1000000002"], "delta": 3.12})
        self.ask("Swap 1000000001 for 2000000002 and 2000000001 for 1000000002", self.ids)
        self.ask("Rain Coat to blue, Travel Mug to 2L", self.ids)

    def test_repeated_attribute_labels(self):
        p = product("p", "Sun Hat",
                    variant("1000000001", 27, size="S", ventilation="high"),
                    variant("1000000002", 27, size="M", ventilation="medium"),
                    variant("1000000003", 22, size="M", ventilation="high"))
        self.store.products["p"] = p
        self.order["items"][0].update(p["variants"]["1000000001"], name=p["name"])
        self.ask("Make it medium")
        self.assertEqual(self.choose("Size M and high ventilation")["delta"], -5.0)
        self.ask("Size M and size S with high ventilation")

    def test_storage_failure_and_rebinding(self):
        def failed(*args):
            raise RuntimeError("catalog unavailable")
        read = self.store.get_product_details
        self.store.get_product_details = failed
        self.ask("Cheapest")

        def rebound(*args):
            self.store.bound = "other"
            return read(*args)
        self.store.get_product_details = rebound
        self.ask("Cheapest")

    def test_bad_catalog(self):
        row = self.store.products["p"]["variants"]["1000000004"]
        for key, value in (("price", float("nan")), ("available", 1), ("options", {}), ("item_id", "bogus")):
            original = row[key]
            row[key] = value
            self.ask("Cheapest")
            row[key] = original
