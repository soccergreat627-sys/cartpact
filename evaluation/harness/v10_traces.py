"""Compact public turn traces for the local viewer. Only allowlisted counters and tags."""

from __future__ import annotations
from pathlib import Path
import argparse
import json
from evaluation.harness.v10_report import FILES, REPORTS, read

ROUTES = "await clarify close collect conflict followup handoff identity identity_retry information intake pause preview receipt status withdraw busy unconfirmed unavailable choice".split()
SLOTS = "address conflict different items options payment preflight reason review scope identity order".split()
ACTIONS = "cancel exchange modify_address modify_payment modify_user_address modify_items return".split()
WRITES = {("return_requested" if k == "return" else k + "_executed"): k for k in ACTIONS}


def compact(rows, aliases):
    output = []
    seen = set()
    for i, row in enumerate(rows, 1):
        if row["turn"] != i:
            raise ValueError("Gap in turn log")
        plan = row["response_guard"].get("v7", {})
        route, slot = plan.get("route"), plan.get("slot")
        active = sum(t.get("state") in {"waiting", "open", "blocked"} for t in plan.get("tasks", []))
        preview = []
        for entry in row["pending_after"]:
            if entry.get("displayed_turn") == i and entry["kind"] in ACTIONS:
                preview.append([entry["kind"], aliases.get(entry["order_id"], "")])
        commits = []
        for event in row["store_events"]:
            kind = WRITES.get(event.get("event_type"))
            if not kind:
                continue
            if not event["op_id"] or event["op_id"] in seen:
                raise ValueError("Duplicate write log")
            seen.add(event["op_id"])
            commits.append([kind, aliases.get(event.get("order_id"), "")])
        output.append(
            [
                route if route in ROUTES else "other",
                slot if slot in SLOTS else "",
                active,
                preview,
                commits,
            ]
        )
    return output


def traces(runs, base=REPORTS):
    checked = {}
    for label in FILES:
        data = read(base / f"plan-v10-{label}.json")
        for arm in data["arms"]:
            if arm not in {"full94", "full949", "full100", "full101", "full102", "full103"}:
                raise ValueError("Unexpected arm")
            for row in data["cases"]:
                if type(row["task"]) is not int:
                    raise ValueError("Invalid case")
                by = checked.setdefault(row["task"], {})
                value = (row[arm]["turns"], row[arm]["written"])
                if value != by.setdefault(arm, value):
                    raise ValueError("Inconsistent audit")
    if len(checked) != 114:
        raise ValueError("Wrong case count")
    result = {}
    for task, audits in checked.items():
        allrows = {}
        keys = set()
        for arm in audits:
            file = runs / arm / str(task) / "trial-1/events.jsonl"
            rows = [json.loads(s) for s in file.read_text("utf8").splitlines()]
            allrows[arm] = rows
            for row in rows:
                for entry in row["pending_after"] + row["store_events"]:
                    if entry.get("order_id"):
                        keys.add(entry["order_id"])
        aliases = {k: chr(65 + i) for i, k in enumerate(sorted(keys))}
        public = {}
        for arm, rows in allrows.items():
            trace = compact(rows, aliases)
            if (len(trace), sum(len(t[4]) for t in trace)) != audits[arm]:
                raise ValueError(f"Audit conflict {task}, {arm}")
            public[arm] = trace
        result[task] = public
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--reports", type=Path, default=REPORTS)
    args = parser.parse_args()
    public = traces(args.runs, args.reports)
    path = args.reports / "plan-v10-traces.json"
    path.write_text(
        json.dumps(public, separators=(",", ":"), sort_keys=True) + "\n", encoding="utf8", newline="\n"
    )
    print("Trace counts agree with audited writes and turns", len(public))


if __name__ == "__main__":
    main()
