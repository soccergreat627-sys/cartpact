"""Synthetic fallback catalog and adversarial selection cases. No external services."""
from copy import deepcopy
from unittest import TestCase

from agents.v7_catalog_query import resolve


def product(pid, name, fields, rows):
    variants = {}
    for n, (price, available, *values) in enumerate(rows, 1):
        code = pid + str(n)
        variants[code] = dict(item_id=code, price=price, available=available,
                              options=dict(zip(fields, values, strict=True)))
    return dict(name=name, product_id=pid, variants=variants)


class Store:
    owner = "owner"

    def __init__(self):
        self.products = {}
        self.reads = []

    def bound_user_id(self, *session):
        return self.owner

    def get_product_details(self, client, thread, pid):
        self.reads.append(pid)
        return dict(success=True, product=deepcopy(self.products[pid]))


class Queries(TestCase):
    def setUp(self):
        self.store = Store()
        self.order = dict(user_id="owner", order_id="#W101", status="pending", items=[])
        self.add("70000", "Portable Screen", ["screen size", "storage", "color"], [
            ("65.00", True, "10-inch", "256GB", "black"),
            (72.31, True, "13-inch", "256GB", "black"),
            (82.19, True, "15-inch", "1TB", "silver"),
            (94.89, True, "17-inch", "512GB", "silver"),
            (125, False, "19-inch", "2TB", "black"),
            (54.90, True, "8-inch", "256GB", "black")])

    def add(self, pid, name, fields, rows):
        data = product(pid, name, fields, rows)
        self.store.products[pid] = data
        self.order["items"].append(dict(data["variants"][pid+"1"], product_id=pid, name=name))

    def choose(self, text, ids=None):
        before = deepcopy((self.order, self.store.products))
        answer = resolve(self.store, ("a", "b"), self.order, ids or ["700001"], text)
        self.assertEqual(before, (self.order, self.store.products))
        return answer

    def ask(self, text, ids=None):
        self.assertEqual(set(self.choose(text, ids)), {"question"})

    def test_max_min_and_rest(self):
        self.order["items"][0]["price"] = 61.01
        for text, code, delta in [
            ("Largest screen size, everything else unchanged", "700002", 11.30),
            ("Switch to the smallest screen and keep all the other specs the same.", "700006", -6.11),
            ("I'd like the silver model with the most storage.", "700003", 21.18),
            ("Maximum screen size in silver", "700004", 33.88),
            ("The biggest screen with 256 GB storage.", "700002", 11.30),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.choose(text), {"new_ids": [code], "delta": delta})

    def test_multiple_extrema_and_ties(self):
        self.ask("Largest screen and most storage")
        self.ask("Minimum storage")
        self.ask("I want silver")
        self.ask("Change it to 19 inches")
        self.ask("Same screen and storage, black")
        self.ask("Largest screen and smallest screen")
        self.ask("Highest resolution on the silver one")

    def test_original_must_match(self):
        for text in ("Swap my 10-inch black portable screen for the 15 inch silver 1 TB one.",
                     "I'd like silver and 1TB instead of black and 256GB.",
                     "Exchange the portable screen with 256 GB for the 1TB silver one.",
                     "I currently have a black 10-inch one. I want the silver 15-inch version.",
                     "Replace 700001 with the 15 inch silver one"):
            with self.subTest(text=text):
                self.assertEqual(self.choose(text).get("new_ids"), ["700003"])
        self.ask("Change the silver 10 inch one to 13 inches.")
        self.ask("Switch from 17 inch to 8 inch")
        self.ask("Replace 700002 with the smallest screen")

    def test_labels_materials_and_negatives(self):
        self.add("71000", "Trail Shoe", ["size", "material", "waterproof", "color"], [
            (52, True, "9", "canvas", "no", "blue"),
            (57, True, "10", "leather", "yes", "blue"),
            (55, True, "10", "leather", "no", "grey"),
            (45, True, "8", "canvas", "yes", "grey")])
        for text, code in [
            ("The waterproof leather size 10 pair in blue", "710002"),
            ("Change the trail shoe to grey leather in size 10, not waterproof.", "710003"),
            ("I'd like the smallest size in waterproof canvas", "710004"),
            ("Minimum size, waterproof and gray", "710004"),
            ("Waterproof and not waterproof in grey leather", None),
            ("Size 10 leather", None),
        ]:
            with self.subTest(text=text):
                ans = self.choose(text, ["710001"])
                self.assertEqual(ans.get("new_ids"), [code] if code else None)

    def test_coordinated_retention_and_only(self):
        for text in ("Get the largest screen, same storage and color.",
                     "Change only the screen size to 13 inches",
                     "Maximum screen but keep the storage and the color"):
            self.assertEqual(self.choose(text).get("new_ids"), ["700002"])
        self.ask("Only change the screen size to 15 inches")
        self.ask("Keep the color and storage but make it 17 inches")
        self.ask("Make it silver, screen size under 15 inches")

    def test_units_and_catalog_availability(self):
        self.add("72000", "Mixing Bowl", ["capacity", "material"], [
            (20, True, "0.75L", "glass"), (22, True, "1000ml", "glass"),
            (19, True, "1.5L", "glass"), (18, False, "2L", "glass")])
        for text, target in (("I would like the 1 litre glass mixing bowl", "720002"),
                             ("I'd like the largest capacity in glass", "720003"),
                             ("1500 ml with everything else the same", "720003")):
            self.assertEqual(self.choose(text, ["720001"]).get("new_ids"), [target])
        self.ask("2000ml glass", ["720001"])

    def test_conditional_foreign_and_unknown_qualifiers(self):
        for text in ("If you can, get me the largest screen", "Smallest or largest screen",
                     "Please change #W901 to the smallest screen", "Don't change it to the smallest screen",
                     "The biggest screen with 64 GB", "The largest screen in red", "Largest screen under $90",
                     "The most storage but only if the price is the same", "Please use 700002, most storage",
                     "Cheapest with largest screen", "Biggest screen unless it costs more"):
            with self.subTest(text=text):
                self.ask(text)

    def test_two_independent_scopes(self):
        self.order["status"] = "delivered"
        self.add("73000", "Tripod", ["height", "material"], [
            (44, True, "24 inches", "metal"), (53.02, True, "3 ft", "metal"),
            (69.33, True, "8 ft", "wood")])
        text = "Change the Portable Screen to the smallest screen and the Tripod to maximum height in metal."
        self.assertEqual(self.choose(text, ["730001", "700001"]), {"new_ids": ["730002", "700006"], "delta": -1.08})
        self.ask(text)
        self.ask("Change the Portable Screen to the smallest screen", ["730001", "700001"])

    def test_expired_session_and_catalog_errors(self):
        original = self.store.get_product_details

        def switched(*args):
            result = original(*args)
            self.store.owner = "other"
            return result

        self.store.get_product_details = switched
        self.ask("Maximum screen size")
        self.store.owner = "owner"
        self.store.get_product_details = lambda *args: {"success": False}
        self.ask("Maximum screen size")

    def test_identity_count_and_malformed_inventory(self):
        self.ask("Largest screen", ["700001", "700001"])
        self.ask("Largest screen", ["700002"])
        self.store.owner = "other"
        self.ask("Largest screen")
        self.assertEqual(self.store.reads, [])
        self.store.owner = "owner"
        p = self.store.products["70000"]
        p["variants"]["700004"]["available"] = "true"
        self.ask("Largest screen")
        p["variants"]["700004"]["available"] = True
        p["name"] = "Different product"
        self.ask("Largest screen")
