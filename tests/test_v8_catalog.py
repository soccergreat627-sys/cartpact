"""Synthetic order snapshots exercise inventory and decision boundaries without network I/O."""
from copy import deepcopy
import json
import sqlite3
from unittest import TestCase

from agents.v8_catalog import describe, menu, query, query_many
from memory.retail_session import SessionBoard


class Catalog:
    def __init__(self):
        self.owner = "customer"
        self.products = {}
        self.reads = []

    def bound_user_id(self, *session):
        return self.owner

    def get_product_details(self, client, conversation, pid):
        self.reads.append(pid)
        return {"success": True, "product": self.products[pid]}


class CatalogTests(TestCase):
    def setUp(self):
        self.store = Catalog()
        self.order = dict(user_id="customer", order_id="#W123", status="delivered", items=[])
        self.board = SessionBoard(self.store, ("agent", "conversation"), "customer", {"#W123": self.order})
        self.add("p", "Thermos", ["color", "capacity", "material"], 22.14, [
            ("31.10", True, "blue", "500ml", "glass"),
            ("23.18", True, "red", "500ml", "glass"),
            ("15.05", True, "blue", "750ml", "steel"),
            ("15.05", True, "green", "1L", "glass"),
            ("22.14", True, "green", "500ml", "glass"),
            ("10.00", False, "white", "2L", "steel"),
            ("12.00", True, "blue", "500ml", "glass")])
        self.add("q", "Sun Hat", ["color", "size", "ventilation"], 8.07, [
            (8.07, True, "black", "M", "medium"),
            (6.03, True, "black", "L", "high"),
            (6.13, True, "black", "S", "low")])

    def add(self, pid, name, fields, paid, rows):
        variants = {}
        for i, (price, available, *opts) in enumerate(rows):
            code = pid + str(i)
            variants[code] = dict(item_id=code, price=price, available=available,
                                  options=dict(zip(fields, opts, strict=True)))
        self.store.products[pid] = dict(product_id=pid, name=name, variants=variants)
        self.order["items"].append(dict(item_id=pid+"0", product_id=pid, name=name, price=paid,
                                       options=deepcopy(variants[pid+"0"]["options"])))

    def search(self, constraints, item="p0", limit=4):
        result = query(self.board, "#W123", item, constraints, limit=limit)
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        return result

    def test_inventory_is_detached_and_uses_actual_order_price(self):
        before = deepcopy((self.order, self.store.products))
        rows = menu(self.board, "#W123", "p0")
        self.assertEqual([x["id"] for x in rows], ["p2", "p3", "p4", "p1"])
        self.assertEqual([x["delta"] for x in rows], [-7.09, -7.09, 0.0, 1.04])
        self.assertTrue(all(type(x["price"]) is float and type(x["delta"]) is float for x in rows))
        rows[0]["options"]["color"] = "purple"
        self.assertEqual(before, (self.order, self.store.products))
        self.assertEqual(self.store.reads, ["p"])
        self.order["status"] = "pending"
        self.store.products["p"]["variants"]["p3"]["available"] = False
        self.assertEqual(len(menu(self.board, "#W123", "p0")), 3)

    def test_auth_status_and_scope(self):
        for oid, item in (("#W999", "p0"), ("#W123", "foreign")):
            self.assertEqual(menu(self.board, oid, item), [])
        self.store.owner = "stranger"
        self.assertEqual(menu(self.board, "#W123", "p0"), [])
        self.store.owner = "customer"
        self.order["user_id"] = "stranger"
        self.assertEqual(menu(self.board, "#W123", "p0"), [])
        self.order["user_id"] = "customer"
        self.order["status"] = "cancelled"
        self.assertEqual(self.search({})["status"], "invalid")
        self.assertFalse(self.store.reads)

    def test_rebound_or_read_failure(self):
        read = self.store.get_product_details

        def rebind(*args):
            self.store.owner = "stranger"
            return read(*args)

        def fail(*args):
            raise sqlite3.OperationalError("Read error")

        self.store.get_product_details = rebind
        self.assertEqual(menu(self.board, "#W123", "p0"), [])
        self.store.owner = "customer"
        self.store.get_product_details = fail
        self.assertEqual(self.search({"rank": {"price": "min"}})["status"], "invalid")

    def test_price_ties_survive_display_truncation(self):
        result = self.search({"rank": {"price": "min"}}, limit=1)
        self.assertEqual((result["count"], result["status"]), (2, "ambiguous"))
        self.assertIn("1 of 2", describe(result))
        self.assertIn("$7.09 refund", describe(result))
        result = self.search({"direction": {"price": "higher"}})
        self.assertEqual(result["choices"][0]["id"], "p1")
        self.assertIn("$1.04 extra", describe(result))
        self.assertIn("no price change", describe(self.search({"direction": {"delta": "same"}})))

    def test_price_bounds(self):
        for constraints, n in [
            ({"min_delta": -7.09, "max_delta": 0}, 3),
            ({"max_price": "15.05"}, 2),
            ({"lt_price": "15.05"}, 0),
            ({"gt_delta": "-7.09", "max_price": 22.14}, 1),
            ({"min_price": 17, "max_price": 16}, 0),
        ]:
            with self.subTest(constraints=constraints):
                self.assertEqual(self.search(constraints)["count"], n)

    def test_extrema_direction_keep_and_numeric_equivalence(self):
        self.assertEqual(self.search({"match": {"capacity": "1000 ml"}})["choices"][0]["id"], "p3")
        self.assertEqual(self.search({"rank": {"capacity": "max"}, "keep": ["material"]})["choices"][0]["id"], "p3")
        self.assertEqual(self.search({"direction": {"size": "higher", "ventilation": "higher"}}, "q0")
                         ["choices"][0]["id"], "q1")
        self.assertEqual(self.search({"match": {"size": "small"}}, "q0")["choices"][0]["id"], "q2")
        result = self.search({"match": {"color": "green"}, "keep_rest": True})
        self.assertEqual(result["choices"][0]["id"], "p4")
        self.assertEqual(self.search({"rank": {"capacity": "max", "price": "max"}})["status"], "no_match")

    def test_unmet_preferences_and_conflicts_are_not_selected(self):
        r = self.search({"match": {"material": "steel"}, "prefer": {"color": "white"}})
        self.assertEqual((r["status"], r["count"]), ("preference_unmet", 1))
        self.assertTrue(r["question"])
        self.assertEqual(self.search({"prefer": {"color": "red"}})["status"], "unique")
        self.assertEqual(self.search({"keep_rest": True})["status"], "same")
        self.assertEqual(self.search({"id": "p0"})["status"], "same")
        self.assertEqual(self.search({"id": "p5"})["status"], "no_match")
        self.assertEqual(self.search({"keep": ["color"], "match": {"color": "red"}})["status"], "no_match")
        r = self.search({"match": {"color": "white"}, "max_price": 17})
        self.assertEqual(r["choices"], [])
        self.assertIn("green", r["question"])
        self.assertNotIn("red", r["question"])
        self.assertEqual(self.search({}, "q0", limit=1)["status"], "ambiguous")

    def test_similar_resolution_labels_are_different_products_in_the_menu(self):
        self.add("r", "Webcam", ["resolution", "color"], 4, [
            (4, True, "2K", "black"), (3.75, True, "1080p", "black"), (7, True, "4K", "black")])
        self.assertEqual(len(menu(self.board, "#W123", "r0")), 2)
        self.assertEqual(self.search({"match": {"resolution": "1080p"}}, "r0")["choices"][0]["id"], "r1")
        self.assertEqual(self.search({"direction": {"resolution": "higher"}}, "r0")["choices"][0]["id"], "r2")

    def test_bad_inputs(self):
        for c in ({"unsupported": 1}, {"rank": {"color": "min"}}, {"match": {"other": "red"}},
                  {"min_delta": "nan"}, {"max_delta": "0.001"}, {"rank": {"price": "random"}},
                  {"direction": {"price": "cheap"}}, {"keep": "color"}):
            self.assertEqual(self.search(c)["status"], "invalid")
        self.store.products["p"]["product_id"] = "q"
        self.assertEqual(menu(self.board, "#W123", "p0"), [])

    def test_stock(self):
        for row in self.store.products["p"]["variants"].values():
            row["available"] = False
        self.assertEqual(self.search({"match": {"material": "steel"}})["status"], "unavailable")

    def test_batch_counts_order_and_exact_sum(self):
        reqs = [dict(item_id="q0", constraints=dict(id="q1")), dict(item_id="p0", constraints=dict(id="p1"))]
        result = query_many(self.board, "#W123", reqs)
        self.assertEqual((result["status"], result["delta"]), ("unique", -1.0))
        self.assertEqual([x["item_id"] for x in result["results"]], ["q0", "p0"])
        reqs[1]["constraints"] = {}
        self.assertIsNone(query_many(self.board, "#W123", reqs)["delta"])
        double = [reqs[0]] * 2
        self.assertEqual(query_many(self.board, "#W123", double)["status"], "invalid")
        self.order["items"].append(deepcopy(self.order["items"][1]))
        self.assertEqual(query_many(self.board, "#W123", double)["delta"], -4.08)
