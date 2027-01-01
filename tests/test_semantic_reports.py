"""Check the published comparison from per-case counts, without contacting a provider."""
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports" / "archive" / "semantic"


class Evidence(unittest.TestCase):
    def test_fixed_customers(self):
        deck = json.loads((ROOT / "evaluation/fixtures/v10_holdout/deck.json").read_text("utf8"))
        ids = [c["id"] for c in deck["cases"]]
        for name in ("route1", "route2", "route3", "route4", "empty4"):
            data = json.loads((REPORTS / (name + ".json")).read_text("utf8"))
            self.assertEqual(data["case_ids"], ids)
            self.assertEqual(data["arms"]["v10"]["application"], data["arms"]["semantic"]["application"])
            successes = {}
            total = 0
            for arm, report in data["arms"].items():
                rows, summary = report["cases"], report["summary"]
                self.assertEqual([r["id"] for r in rows], ids)
                self.assertEqual([r["planned"] for r in rows], [r["planned"] for r in deck["cases"]])
                successes[arm] = {r["id"] for r in rows if r["status"] == "success"}
                self.assertEqual(summary["passed"], len(successes[arm]))
                for count, value in [("verified", "verified_operations"), ("steps", "steps"),
                                     ("clarifications", "clarifications"), ("planned", "target_operations")]:
                    self.assertEqual(summary[value], sum(r[count] for r in rows))
                if name != "empty4":
                    meta = data["evidence"][arm]["manifest"]
                    self.assertEqual(meta["path"], arm)
                    self.assertEqual(meta["model"], "glm-4-flashx-250414")
                    self.assertEqual(meta["application"], report["application"])
                    self.assertEqual(data["usage"][arm]["ok"], sum(sum(r["model_calls"].values()) for r in rows))
                    total += data["evidence"][arm]["total_usage"]["ok"]
            self.assertEqual(total, data["model_requests_online"])
            self.assertEqual(set(data["paired"]["loss_ids"]), successes["v10"] - successes["semantic"])
            self.assertEqual(set(data["paired"]["gain_ids"]), successes["semantic"] - successes["v10"])

    def test_open_dialogue(self):
        for tag in ("cpsem3", "cpsem4"):
            data = json.loads((REPORTS / (tag + ".json")).read_text("utf8"))
            self.assertEqual(data["arms"], ["full102", tag])
            cases = data["cases"]
            ids = [c["task"] for c in cases]
            self.assertEqual(len(set(ids)), 20)
            self.assertEqual(ids, data["evidence"]["ids"])
            self.assertEqual(sum(c["refs"] for c in cases), 51)
            for arm in data["arms"]:
                summary = data["summary"][arm]
                self.assertEqual(summary["planned"], 20)
                for k in ("turns", "success", "matched", "written"):
                    self.assertEqual(summary[k], sum(c[arm][k] for c in cases))
            self.assertEqual(data["evidence"]["semantic_turns_verified"], data["summary"][tag]["turns"])
            replay = data["evidence"]["semantic_consent"]
            self.assertEqual(replay["verified_writes"], data["summary"][tag]["written"])
            self.assertEqual(replay["approved"], data["summary"][tag]["approvals"])


if __name__ == "__main__":
    unittest.main()
