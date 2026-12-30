"""Offline replay checks. Run python -m unittest discover -s tests -p test_demo.py."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

import demo


def output(*args):
    stream = io.StringIO()
    with redirect_stdout(stream):
        demo.main(args)
    return stream.getvalue()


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
