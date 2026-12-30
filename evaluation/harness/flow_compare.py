"""Offline matched traces, isolated from the runtime. No rewards are computed here."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from . import flow_diagnosis as diag
from .plan_audit import require, omitted_terminal_errors
from .plan_challenge import canonical, read, KINDS
from .plan_segments import segment
from .session import is_write_event


ARMS = {"before": "flow-base", "after": "flow-next"}
FLAGS = ("verified_refund_terms", "resumed_item_choice", "verified_item_tool",
         "payment_choice_prompt", "refund_method_prompt", "guided_followup", "preview_repeated")
TRACE_SIGNALS = ("quote_not_in_message", "write_payment_error", "accepted_without_execution",
                 "write_guard_blocked", "repeated_failed_call")


def signature(kind, args):
    # Session identity is checked independently by diag.analyze(). Keep item pairs together.
    return kind, json.dumps(canonical(kind, args), sort_keys=True)


def trace(turns, records, refs):
    _, actions, decisions = records
    timeline = []
    required = Counter(signature(KINDS[a["name"]], a["arguments"]) for a in refs)
    actual = Counter()
    counts = Counter()
    for t in turns:
        n = t["turn"]
        g = t["response_guard"]
        a = g.get("service_audit") or {}
        evidence = (t.get("context") or {}).get("plan_update") or {}
        hits = [k for k in FLAGS if a.get(k) or g.get(k)]
        counts.update(hits)
        counts["accepted_add"] += (evidence.get("accepted") or []).count("add")
        counts["accepted_drop"] += (evidence.get("accepted") or []).count("drop")
        counts["rejected_ops"] += len(evidence.get("rejected") or [])
        counts["plan_attempts"] += int("accepted" in evidence or "error" in evidence)
        counts["failed_extraction"] += int(bool(evidence.get("error")))
        counts["verified_fallback"] += int(bool(evidence.get("fallback")))
        markers = []
        if "quote_not_in_message" in (evidence.get("rejected") or []):
            markers.append("evidence")
        if any(d["approved"] for d in decisions.get(n, {}).values()):
            markers.append("approved")
        if "accepted_without_execution" in (g.get("findings") or []):
            markers.append("unsubmitted")
        for e in t["store_events"]:
            name = e["event_type"]
            if name == "identity_bound":
                markers.append("bound")
            elif name.endswith("_displayed"):
                markers.append("show " + actions[e["op_id"]]["kind"])
            elif is_write_event(name):
                row = actions[e["op_id"]]
                key = signature(row["kind"], json.loads(row["args_json"]))
                actual[key] += 1
                markers.append(("matched " if actual[key] <= required[key] else "other ") + row["kind"])
        timeline.append(dict(turn=n, flags=hits, marks=markers))
    return dict(matched=(actual & required).total(), written=actual.total(),
                trace=timeline, observations=dict(counts))


def process(runs, data, reports, *, state=None):
    prefix = "plan-flow" if state is None else "plan-state-" + state["tag"]
    arms = ARMS if state is None else state["arms"]
    pair = read(reports/f"{prefix}-paired.json")
    audit = read(reports/f"{prefix}-outcomes.json")
    design = read(runs/"design.json")
    task_data = (data/"tasks.json").read_bytes()
    tasks = {int(x["id"]): x for x in read(data/"tasks.json")}
    if state is not None:
        from .state_compare import validate_design
        design = validate_design(design, runs, tasks, arms)
    db = read(data/"db.json")
    rows = pair["trial_results"]
    ordered = sorted(design["tasks"])
    require(len(set(ordered)) == len(ordered) and sorted(x["task"] for x in rows) == ordered,
            "Cases differ from the initial design")
    report = dict(version=1, groups=segment(pair, tasks), cases=[])
    case_map = {}
    for row in rows:
        task = tasks[int(row["task"])]
        refs = [a for a in task["evaluation_criteria"]["actions"] or [] if a["name"] in KINDS]
        case = dict(task=int(row["task"]), goals=[KINDS[a["name"]] for a in refs])
        case_map[case["task"]] = case
        report["cases"].append(case)
    for arm, name in arms.items():
        batch = runs/name
        manifest = read(batch/"manifest.json")
        require(manifest["flow_v4"] == str(int(state is not None or arm == "after")) and manifest["tasks_v3"] == "1"
                and manifest["service_v2"] == "1" and manifest["model"] == design["model"]
                and manifest["dialogue_limit"] == design["turns"] and manifest["parallel"] == design["parallel"]
                and manifest["profile"] == design["profile"] and manifest["trials"] == 1
                and manifest["data"]["tasks.json"] == sha256(task_data).hexdigest(), "Manifest mismatch")
        checked = {c["task"]: c for c in audit["batches"][name]["cases"]}
        group = []
        counts = Counter()
        for row in rows:
            task_id, side = int(row["task"]), row[arm]
            task = tasks[task_id]
            directory = batch/str(task_id)/"trial-1"
            turns = [json.loads(line) for line in (directory/"events.jsonl").read_text("utf-8-sig").splitlines()]
            result = read(directory/"result.json")
            require(len(turns) == result["turns"] and result["success"] == side["success"], "Score mismatch")
            records = diag.ledger(directory/"retail.sqlite", turns)
            omitted = omitted_terminal_errors(directory, turns, result)
            if omitted:
                counts["legacy_gap"] += omitted
                result = dict(result, tool_errors=result["tool_errors"] + omitted)
            obs = diag.analyze(directory, task, db, turns, result, records,
                               allow_unattributed_handoff=state is not None)
            group.append(obs)
            refs = [a for a in task["evaluation_criteria"]["actions"] or [] if a["name"] in KINDS]
            detail = trace(turns, records, refs)
            require(detail["written"] == obs["written"] and len(detail["trace"]) == len(side["timeline"]),
                    "Trace mismatch")
            counts.update(detail["observations"])
            case_map[task_id][arm] = dict(**detail, stages=sorted(obs["reached"]), approved=obs["approved_ops"],
                                          signals={k: obs["signals"][k] for k in TRACE_SIGNALS},
                                          mismatch=obs["mismatch"], db_match=checked[task_id]["db_match"])
        require(sum(x["written"] for x in group) == pair[arm]["authorization"]["writes"], "Ledger mismatch")
        require(counts["legacy_gap"] == pair[arm].get("verified_omitted_errors", 0), "Unexpected gap")
        multiple = [case_map[r["task"]][arm] for r in group if r["refs"] >= 2]
        report[arm] = dict(summary=diag.summary(group), breakdown=diag.breakdown(group),
                           observations=counts, matched=sum(c[arm]["matched"] for c in report["cases"]),
                           multi_tasks=len(multiple), multi_two_writes=sum(c["written"] >= 2 for c in multiple),
                           multi_two_matched=sum(c["matched"] >= 2 for c in multiple))
    report["reference_operations"] = sum(len(c["goals"]) for c in report["cases"])
    report["notes"] = ["Reference actions are used only after the experiment. The original strict reward is unchanged.",
                       "Matches count exact action kinds and canonical arguments up to multiplicity. Alternative solutions may exist.",
                       "A stage reached once is not proof of all tasks completed. A match is not proof of a correct final DB."]
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for arg in ("runs", "data", "reports"):
        parser.add_argument("--"+arg, type=Path, required=True)
    args = parser.parse_args()
    result = process(args.runs, args.data, args.reports)
    with (args.reports/"plan-flow-stages.json").open("x", encoding="utf8", newline="\n") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
        f.write("\n")
