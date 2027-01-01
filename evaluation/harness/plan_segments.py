"""Post-evaluation only. Group frozen paired results by intended retail writes."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from .plan_challenge import KINDS
from .plan_audit import mcnemar_exact, require


def segment(pair, tasks):
    trials = pair["trial_results"]
    require(len(trials) == pair["before"]["planned"] == pair["after"]["planned"], "Incomplete run")
    buckets = [[], [], []]
    for t in trials:
        actions = tasks[int(t["task"])]["evaluation_criteria"]["actions"] or []
        writes = [a for a in actions if a["name"] in KINDS]
        require(all(a["name"] in KINDS or not a["name"].startswith(("modify_", "cancel_", "exchange_", "return_"))
                    for a in actions), "Unclassified write action")
        buckets[min(len(writes),2)].append(t)
    report = []
    for target, block in enumerate(buckets):
        counts = Counter((r["before"]["success"], r["after"]["success"]) for r in block)
        gains, losses = counts[False, True], counts[True, False]
        row = dict(group=target, planned=len(block), gains=gains, losses=losses,
                   reference_issues=sum(r["before"]["reference_error"] or r["after"]["reference_error"]
                                        for r in block))
        if len({r["task"] for r in block}) == len(block):
            row["p"] = mcnemar_exact(gains, losses)
        for side in ("before", "after"):
            row[side] = dict(success=sum(r[side]["success"] for r in block),
                             aborted=sum(r[side]["aborted"] for r in block))
        report.append(row)
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=Path, required=True)
    p.add_argument("--tasks", type=Path, required=True)
    p.add_argument("--reports", type=Path, default=Path("reports/archive"))
    args = p.parse_args()
    raw = args.tasks.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    for group in "abc":
        f = args.reports / f"plan-{group}-paired.json"
        if not f.is_file():
            continue
        pair = json.loads(f.read_text("utf8"))
        for side, digit in (("before", 0), ("after", 1)):
            name = f"plan-{group}{digit}"
            require(pair["arms"][side] == name, "Unknown arm")
            manifest = json.loads((args.runs / name / "manifest.json").read_text("utf8"))
            require(manifest["data"]["tasks.json"] == digest, "Different dataset")
        ids = {int(t["task"]) for t in pair["trial_results"]}
        tasks = {int(t["id"]): t for t in json.loads(raw) if int(t["id"]) in ids}
        require(set(tasks) == ids, "Missing reference")
        result = dict(source=hashlib.sha256(f.read_bytes()).hexdigest(), groups=segment(pair, tasks))
        (args.reports / f"plan-{group}-segments.json").write_text(
            json.dumps(result,indent=2)+"\n", encoding="utf8")


if __name__ == "__main__":
    main()
