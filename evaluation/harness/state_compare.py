"""Post-run only. Check matched manifests, then join the final agenda, ledger and strict scores."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from .plan_audit import require
from .plan_challenge import read, KINDS


def validate_design(design, runs, tasks, arms):
    require(set(arms) == {"before", "after"} and arms["before"] != arms["after"], "Missing comparison")
    require(len(design["ids"]) == len(tasks) == 114 and set(design["ids"]) == tasks.keys(), "Incomplete split")
    manifests = [read(runs/arms[s]/"manifest.json") for s in ("before", "after")]
    expected = dict(model="glm-4-flashx-250414", profile="plan-multi", guided_tools="1", service_v2="1",
                    tasks_v3="1", flow_v4="1", compose_v5="1", tasks=design["ids"], dialogue_limit=design["turns"],
                    amount_format=design["mode"], trials=1, parallel=design["parallel"], token_cap=design["cap"])
    for side, m in enumerate(manifests):
        require(all(k in m and m[k] == v for k, v in expected.items()), "Settings differ")
        require(m.get("state_v6", "0") == str(side), "State flag mismatch")
    left, right = manifests
    require(left["transport"] == right["transport"] and left["data"] == right["data"], "Changed judge or data")
    require(left["source"] != right["source"], "Expected two builds")
    return dict(design, tasks=design["ids"], model=left["model"], profile=left["profile"])


def agenda(directory, actions):
    # Scope recall is purposely less strict than an exact transaction match.
    target = Counter((KINDS[a["name"]], a["arguments"].get("order_id")) for a in actions if a["name"] in KINDS)
    with sqlite3.connect((directory/"retail.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        state = db.execute("select payload_json from request_plan").fetchall()
    require(len(state) <= 1, "Multiple customers in one trial")
    plan = json.loads(state[0][0]) if state else {}
    goals = plan.get("goals", [])
    rows = [g for g in goals if g.get("end_reason") != "duplicate_target"]
    scopes = Counter((g["kind"], g.get("order_id") or None) for g in rows)
    transitions = plan.get("progress_v3", {}).get("transitions", [])
    return dict(scopes=(scopes & target).total(), unbound=sum(not oid and k != "modify_user_address"
                     for k, oid in scopes), duplicates=(scopes - Counter(scopes.keys())).total(),
                revisions=sum(bool(g.get("retired_op_id")) for g in rows),
                merge=sum(g.get("end_reason") == "duplicate_target" for g in goals),
                choice=any(t.get("reason") == "conflicting_goals" for t in transitions),
                dependency=any(str(t.get("reason")).startswith("wait_for_") for t in transitions))


def replay_amounts(folder, seed):
    """Reapply only the observed commits, in ledger order, without touching the evaluation DB."""
    from .flow_diagnosis import ledger
    from .session import is_write_event
    from .transaction_parity import local_replay, difference

    def digest(state):
        # Same null defaults as the reference order model. Verify the original
        # digest first to catch schema or transport drift.
        keys = ("cancel_reason", "exchange_items", "exchange_new_items", "exchange_payment_method_id",
                "exchange_price_difference", "return_items", "return_payment_method_id")
        orders = {k: {**dict.fromkeys(keys), **v} for k, v in state["orders"].items()}
        payload = json.dumps(dict(state, orders=orders), sort_keys=True, default=str)
        return sha256(payload.encode()).hexdigest()

    judge = read(folder/"judge.json")["db"]
    if judge["status"] != "OK":
        return "no_db_verdict"
    turns = [json.loads(line) for line in (folder/"events.jsonl").read_text("utf-8-sig").splitlines()]
    users, actions, _ = ledger(folder/"retail.sqlite", turns)
    names = {v:k for k,v in KINDS.items()}
    calls = []
    for turn in turns:
        for event in turn["store_events"]:
            if not is_write_event(event["event_type"]):
                continue
            action = actions[event["op_id"]]
            args = json.loads(action["args_json"])
            if action["kind"] == "modify_user_address":
                args["user_id"] = users[event["event_id"]]
            calls.append((len(calls), names[action["kind"]], args))
    if not calls:
        return "no_writes"
    cents, rejected = local_replay(seed, calls)
    if rejected or digest(cents) != judge["predicted_hash"]:
        return "replay_disagrees"
    native, rejected = local_replay(seed, calls, "tau2-float")
    if rejected:
        return "replay_rejected"
    if digest(native) == judge["gold_hash"]:
        if judge["db_match"]:
            return "both_match"
        category, _, gap = difference(native, cents)
        if category == "subcent_amount_only" and 0 < float(gap) < .01:
            return "only_subcent"
        return "other_difference"
    return "cents_only" if judge["db_match"] else "both_mismatch"


def compare(runs, data, reports, tag, after):
    from .flow_compare import process
    require(re.fullmatch(r"[\w-]+", tag) and re.fullmatch(r"[\w-]+", after), "Invalid path")
    arms = dict(before="full53", after=after)
    report = process(runs, data, reports, state=dict(arms=arms, tag=tag))
    tasks = {int(t["id"]): t["evaluation_criteria"]["actions"] or [] for t in read(data/"tasks.json")}
    report["arms"] = arms
    seed = (data/"db.json").read_bytes()
    report["hashes"] = {key:sha256((reports/f"plan-state-{tag}-{key}.json").read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                        for key in ("paired", "outcomes")}
    for side, run in arms.items():
        counts, amounts = Counter(), Counter()
        report[side]["build"] = sha256(json.dumps(read(runs/run/"manifest.json")["source"],
                                                   sort_keys=True).encode()).hexdigest()
        for case in report["cases"]:
            key, row = case["task"], case[side]
            folder = runs/run/str(key)/"trial-1"
            metrics = agenda(folder, tasks[key])
            result = read(folder/"result.json")
            if result["termination"] == "BRIDGE_ERROR":
                label = str(result["termination_detail"]).split(":")[0]
                counts[label if label in ("simulator_cycle", "dialogue_limit") else "other_abort"] += 1
            counts.update(metrics)
            if len(case["goals"]) >= 2:
                counts["all_scopes"] += int(metrics["scopes"] == len(case["goals"]))
                counts["all_matched"] += int(row["matched"] == len(case["goals"]))
            counts["no_record"] += int(bool(row["signals"]["accepted_without_execution"]))
            counts["no_preview"] += int(bool(case["goals"]) and "preview" not in row["stages"])
            row["agenda"] = metrics
            row["amounts"] = replay_amounts(folder, seed) if row["written"] else "no_writes"
            amounts[row["amounts"]] += 1
        report[side]["agenda"] = dict(counts)
        report[side]["amounts"] = dict(amounts)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("runs", "data", "reports"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--tag", default="v6")
    parser.add_argument("--after", default="full6")
    opts = parser.parse_args()
    result = compare(opts.runs.resolve(), opts.data.resolve(), opts.reports.resolve(), opts.tag, opts.after)
    out = opts.reports/f"plan-state-{opts.tag}-stages.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf8", newline="\n")
