"""Offline replay checks. Run python -m unittest discover -s tests -p test_demo.py."""

import io
import json
import unittest
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout

import demo


def output(*args):
    stream = io.StringIO()
    with redirect_stdout(stream):
        demo.main(args)
    return stream.getvalue()


class ConsoleReplayTests(unittest.TestCase):
    def test_public_demo_has_only_builtin_replays_and_no_live_api(self):
        root = Path(__file__).resolve().parents[1]
        assets = root / "docs/console/assets"
        main, = assets.glob("index-*.js")
        entry = (assets.parent / "index.html").read_text(encoding="utf8")
        self.assertIn("./assets/" + main.name, entry)
        script = main.read_text(encoding="utf8")
        self.assertNotIn("/api/web/", script)
        samples = sorted((root / "web/replays").glob("*.jsonl"))
        self.assertEqual(len(samples), 6)
        self.assertEqual(len(list(assets.glob("*.js"))), len(samples) + 1)
        for sample in samples:
            chunk, = assets.glob(sample.stem + "-*.js")
            self.assertIn(chunk.name, script)

    def test_v10_cancellation_waits_for_user_before_writing(self):
        sample = Path(__file__).resolve().parents[1] / "web/replays/00-v10-cancel.jsonl"
        events = [json.loads(line) for line in sample.read_text(encoding="utf8").splitlines()]
        turns = [e for e in events if e["type"] == "turn_end"]
        self.assertEqual([e["response_guard"]["v7"]["path"] for e in turns], ["v10", "v10"])
        first, second = [e["changes"] for e in events if e["type"] == "db"]
        self.assertFalse(any(c["group"] == "business" for c in first))
        self.assertTrue(any(c["table"] == "pending_actions" for c in first))
        order, = [c for c in second if c["table"] == "orders" and c["key"] == "#W8770097"]
        self.assertIn({"path": "status", "before": "pending", "after": "cancelled"}, order["fields"])


class ReplayTests(unittest.TestCase):
    def test_default_case_distinguishes_previews_from_commits(self):
        result = output()
        self.assertIn("Recorded replay", result)
        self.assertIn("No live evaluation", result)
        self.assertIn("Task 30", result)
        self.assertRegex(result, r"strict passes\s+27/114\s+28/114")
        self.assertRegex(result, r"strict passes\s+3/44\s+7/44")
        self.assertRegex(result, r"matched reference writes\s+33/116\s+60/116")
        self.assertRegex(result, r"unmatched commits\s+16\s+10")
        self.assertIn("Preview cancel C", result)
        for turn, action in [(5, "cancel C"), (9, "return B"), (12, "return A")]:
            self.assertRegex(result, rf"(?m)^ *{turn} .*COMMIT {action}\b")
        self.assertRegex(result, r"FAIL \(database mismatch\)\s+PASS")

    def test_native_and_iteration_have_distinct_scores(self):
        for name, version, matched in [("native", "V10.2", 54), ("iteration", "V10.1", 57)]:
            with self.subTest(pair=name):
                result = output("--pair", name, "--task", "10")
                self.assertIn("tau2-float", result)
                self.assertIn(version, result)
                self.assertIn(f"{matched}/116", result)
                self.assertIn("Task 10 | Reference writes: 0", result)
                self.assertNotIn("0/0", result)

    def test_commit_and_next_preview_share_a_turn(self):
        lines = demo.describe(["preview", "", 1, [["cancel", "B"]], [["cancel", "A"]]])
        self.assertRegex(" ".join(lines), r"COMMIT cancel A.*Preview cancel B")

    def test_invalid_task_reports_range(self):
        with redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as caught:
            demo.main(["--task", "114"])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("between 0 and 113", errors.getvalue())


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.pair = json.loads((demo.REPORTS / "plan-v10-cents.json").read_text(encoding="utf-8"))
        self.traces = json.loads((demo.REPORTS / "plan-v10-traces.json").read_text(encoding="utf-8"))

    def test_missing_turn_in_another_task_fails_verification(self):
        self.traces["0"]["full94"].pop()
        with self.assertRaisesRegex(ValueError, "Trace count mismatch"):
            demo.verify(self.pair, self.traces)

    def test_missing_commit_fails_even_if_turn_count_matches(self):
        self.traces["30"]["full102"][4][4].clear()
        with self.assertRaisesRegex(ValueError, "Trace count mismatch"):
            demo.verify(self.pair, self.traces)

    def test_summary_must_match_individual_cases(self):
        self.pair["groups"]["multi"]["summary"]["full102"]["matched"] += 1
        with self.assertRaisesRegex(ValueError, "Audit mismatch"):
            demo.verify(self.pair, self.traces)


if __name__ == "__main__":
    unittest.main()
