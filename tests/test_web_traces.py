"""Check the published replay evidence using the standard library, including in Pages CI."""
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NODES = {"intake", "worklist", "grounding", "preview", "consent", "commit", "handoff"}
STATES = {"idle", "passed", "active", "blocked", "locked"}


class WorkbenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scenes = json.loads((ROOT / "docs/traces.json").read_text("utf8"))["scenarios"]
        cls.cases = {scene["id"]: scene["turns"] for scene in cls.scenes}

    def assert_localized(self, record, fields):
        translations = record["i18n"]
        self.assertEqual(set(translations), {"en", "zh"})
        for language, values in translations.items():
            for field in fields.split():
                self.assertIsInstance(values[field], type(record[field]))
                if isinstance(values[field], str):
                    self.assertTrue(values[field].strip())
            if language == "en":
                self.assertNotRegex(json.dumps(values, ensure_ascii=False), r"[\u3400-\u9fff]")

    def test_graph_contract_and_sources(self):
        self.assertEqual(len(self.scenes), 4)
        self.assertEqual(set(self.cases), {"dependency", "mixed", "revision", "multi"})
        for scene in self.scenes:
            self.assert_localized(scene, "title badge summary")
            module, test = scene["source"].split("::")
            self.assertIn(f"def {test}(", (ROOT / module).read_text("utf8"))
            self.assertIn(scene["start_turn"], range(1, len(scene["turns"]) + 1))
            for index, turn in enumerate(scene["turns"], 1):
                self.assert_localized(turn, "user_summary assistant_summary route_label")
                self.assertEqual(turn["turn_index"], index)
                self.assertEqual(turn["audit"]["turn"], index)
                self.assertEqual(turn["audit"]["path"], "semantic")
                self.assertTrue(turn["user_message"] and turn["assistant_message"])
                nodes = {n["id"]: n for n in turn["nodes"]}
                self.assertEqual(len(turn["nodes"]), 7)
                self.assertEqual(set(nodes), NODES)
                self.assertIn(turn["focus_node"], nodes)
                for node in nodes.values():
                    self.assert_localized(node, "badge_text short_text summary input decision output")
                    self.assertIn(node["status"], STATES)
                    self.assertTrue(node["badge_text"] and node["summary"] and node["short_text"])
                    for key in ("input", "decision", "output"):
                        self.assertIsInstance(node[key], dict)
                for edge in turn["active_edges"]:
                    start, end = edge.split("->")
                    for name in (start, end):
                        self.assertNotIn(nodes[name]["status"], {"locked", "idle"})

    def test_receipts_match_the_prior_preview_and_current_events(self):
        for turns in self.cases.values():
            previous = {}
            for turn in turns:
                ledger = {p["op_id"]: p for p in turn["ledger"]}
                self.assertEqual(len(ledger), len(turn["ledger"]))
                self.assertTrue(previous.keys() <= ledger.keys())
                for op, row in previous.items():
                    if row["status"] != "displayed":
                        self.assertEqual(ledger[op], row)
                fresh = [r for op, r in ledger.items() if r["receipt"]
                         and not previous.get(op, {}).get("receipt")]
                self.assertEqual(turn["db_writes_count"], len(fresh))
                self.assertEqual(turn["unauthorized_count"], 0)
                self.assertEqual(bool(fresh), bool(turn["db_diff"]))
                self.assertEqual(bool(fresh), "consent->commit" in turn["active_edges"])
                for receipt in fresh:
                    op = receipt["op_id"]
                    self.assertEqual(receipt["status"], "consumed")
                    self.assertEqual(previous[op]["status"], "displayed")
                    self.assertEqual(previous[op]["args"], receipt["args"])
                    self.assertEqual(receipt["displayed_turn"], turn["turn_index"] - 1)
                    self.assertIn({"op_id": op, "event_type": receipt["receipt"],
                                   "event_id": receipt["receipt_event_id"]}, turn["events"])
                    self.assertEqual({change["order_id"] for change in turn["db_diff"]}, {receipt["order_id"]})
                previous = ledger

    def test_scheduling_and_one_commit_per_confirmation(self):
        first, second, last = self.cases["dependency"]
        self.assertEqual(first["audit"]["tasks"][0]["state"], "blocked")
        self.assertEqual(first["ledger"][0]["action"], "modify_address")
        self.assertEqual(second["ledger"][1]["action"], "modify_items")
        self.assertNotIn("preview->consent", second["active_edges"])
        self.assertEqual([len([p for p in t["ledger"] if p["receipt"]])
                          for t in (first, second, last)], [0, 1, 2])
        multi = self.cases["multi"]
        self.assertEqual([t["db_writes_count"] for t in multi], [0, 0, 1, 1, 1])
        self.assertEqual(len({p["order_id"] for p in multi[-1]["ledger"]}), 3)

    def test_old_operations_cannot_authorize_new_previews(self):
        for key in ("mixed", "revision"):
            first, changed = self.cases[key]
            self.assertFalse(first["db_diff"] or changed["db_diff"])
            old, new = changed["ledger"]
            self.assertEqual(first["ledger"][0]["op_id"], old["op_id"])
            self.assertNotEqual(old["op_id"], new["op_id"])
            self.assertEqual((old["status"], new["status"]), ("cancelled", "displayed"))
            nodes = {n["id"]: n for n in changed["nodes"]}
            self.assertEqual(nodes["consent"]["status"], "blocked")
            self.assertEqual(nodes["commit"]["status"], "locked")
            self.assertIn("consent->handoff", changed["active_edges"])
            self.assertNotIn("preview->consent", changed["active_edges"])
