"""Retrospective probe of one change to reminders, with an exposure-selected control."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from . import plan_audit
from .flow_compare import trace
from .flow_diagnosis import ledger
from .plan_challenge import read, KINDS

require = plan_audit.require


def observed(folder):
    turns = [json.loads(s) for s in (folder/"events.jsonl").read_text("utf-8-sig").splitlines()]
    pending = [t for t in turns if any(p["status"] in ("prepared", "displayed") for p in t["pending_after"])]
    notes = [t for t in pending if t["response_guard"].get("plan_reminder")]
    mixed = sum("Let me know if you would like to continue with them." in t["assistant_message"]
                for t in notes)
    return turns, dict(turns=len(turns), pending=len(pending), reminders=len(notes), mixed=mixed)


def compare(runs, data, reports):
    original, patched = ("focus62", "scope62")
    source, dest = (plan_audit._manifest(runs, n) for n in (original, patched))
    diff = {k for k in set(source) | set(dest) if source.get(k) != dest.get(k)}
    require(diff == {"source", "tasks"}, "Incomparable run settings")
    files = {k for k in set(source["source"]) | set(dest["source"])
             if source["source"].get(k) != dest["source"].get(k)}
    require(files == {"agents/retail_plan.py", "agents/retail_agent.py"}, "Unexpected implementation change")
    require(sha256((data/"tasks.json").read_bytes()).hexdigest() == source["data"]["tasks.json"], "Wrong tasks")
    tasks = {int(t["id"]):[a for a in t["evaluation_criteria"]["actions"] or [] if a["name"] in KINDS]
             for t in read(data/"tasks.json")}
    require(len(source["tasks"]) == 44 and set(source["tasks"]) == {i for i, a in tasks.items() if len(a) >= 2},
            "Missing multi-write controls")
    controls = {i:observed(runs/original/str(i)/"trial-1")[1] for i in source["tasks"]}
    chosen = [i for i, row in controls.items() if row["mixed"] >= 5]
    require(chosen == dest["tasks"] == read(runs/"scope-design.json")["ids"], "Selection changed")
    result = dict(cohort="At least five prompts to continue with separate tasks while approval was pending",
                  on_seen_tasks=True, source_files=sorted(files), all_controls=len(controls),
                  affected=sum(bool(v["mixed"]) for v in controls.values()),
                  mixed=sum(v["mixed"] for v in controls.values()), planned=len(chosen))
    rows = {i:dict(task=i) for i in chosen}
    trials = []
    for side, name, manifest in (("before", original, source), ("after", patched, dest)):
        audit = read(reports/f"plan-state-{name}-outcomes.json")["batches"][name]
        aggregate, by_id, _ = plan_audit.analyze(runs, name, manifest, audit)
        sample = {key:value for key,value in by_id.items() if key[0] in rows}
        require(set(sample) == {(i, 1) for i in chosen}, "Incomplete sample")
        trials.append(sample)
        totals = Counter()
        for (i, _), verdict in sample.items():
            folder = runs/name/str(i)/"trial-1"
            turns, metrics = observed(folder)
            detail = trace(turns, ledger(folder/"retail.sqlite", turns), tasks[i])
            metrics.update(success=verdict["success"], aborted=verdict["aborted"],
                           matched=detail["matched"], written=detail["written"])
            rows[i][side] = metrics
            totals.update(metrics)
        result[side] = dict(totals)
        if side == "after":
            result["authorization"] = aggregate["authorization"]
            result["usage"] = aggregate["usage"]
    result["cases"] = list(rows.values())
    result["paired"] = plan_audit.paired(*trials)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("runs", "data", "reports"):
        parser.add_argument("--"+key, type=Path, required=True)
    opts = parser.parse_args()
    output = compare(opts.runs.resolve(), opts.data.resolve(), opts.reports.resolve())
    (opts.reports/"plan-state-scope62.json").write_text(json.dumps(output, indent=2)+"\n", "utf8", newline="\n")
