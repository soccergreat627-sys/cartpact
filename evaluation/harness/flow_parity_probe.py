"""Explain strict DB failures after two confirmed operations. This never updates scores."""
import argparse
import json
from pathlib import Path

from .plan_challenge import Customer, digest, offline, read
from .transaction_parity import difference, local_replay


def execution_order(task, turns):
    """Rebuild the execution order from displayed approvals and store events."""
    customer = Customer(task)
    prompt = task["message"]
    order = []
    for t in turns:
        if prompt != t["user_message"]:
            raise ValueError("Unexpected message")
        for e in t["store_events"]:
            if e["event_type"] == "return_requested" or e["event_type"].endswith("_executed"):
                order.append(customer.approved.get(e["op_id"]))
        prompt = customer.reply(t)
    if customer.unexpected or len(order) != 2 or set(order) != {0, 1} or customer.done != {0, 1}:
        raise ValueError("Ambiguous or incomplete receipt sequence")
    return [(i, task["goals"][i]["name"], task["goals"][i]["args"]) for i in order]


def audit(folder, tau, tasks, score, run_seed):
    db, env_for = offline(tau)
    source = tau/"data/tau2/domains/retail/db.json"
    seed = run_seed.read_bytes()
    manifest = read(folder/"manifest.json")
    data = read(score)
    if not (digest(tasks) == manifest["tasks"] == data["tasks"] and
            manifest["code"] == data["code"] and digest(run_seed) == manifest["seed"]
            and db.model_validate_json(seed).get_hash() == db.load(source).get_hash()):
        raise ValueError("Mismatched inputs")
    output = []
    for t, case in zip(read(tasks), data["cases"], strict=True):
        key = t["id"]
        if case["task"] != key:
            raise ValueError("Mismatched task")
        env = env_for(db=db.load(source))
        for goal in t["goals"]:
            env.make_tool_call(tool_name=goal["name"], requestor="assistant", **goal["args"])
        gold = env.get_db_hash()
        for k, side in enumerate(("before", "after")):
            r = case[side]
            if r["completed"] != 2 or r["unexpected"] or r["flagged"]:
                continue
            root = folder/str(k)/str(key)
            turns = [json.loads(x) for x in (root/"events.jsonl").read_text("utf8").splitlines()]
            actions = execution_order(t, turns)
            observed = db.model_validate(read(root/"final.json"))
            if (observed.get_hash() == gold) != r["db"]:
                raise ValueError("Inconsistent archived score")
            result = dict(task=key, side=side, observed=r["db"], difference="none")
            if not r["db"]:
                shape, fields, gap = difference(env.tools.db.model_dump(), observed.model_dump())
                result.update(difference=shape, fields=fields, gap=gap)
            for fmt in ("cents", "tau2-float"):
                local, rejected = local_replay(seed, actions, fmt)
                check = db.model_validate(local).get_hash()
                if rejected or (fmt == "cents" and check != observed.get_hash()):
                    raise ValueError("Could not reproduce the actual final state")
                result[fmt] = check == gold
            output.append(result)
    return dict(offline=True, tasks=data["tasks"], eligible=len(output), rows=output)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-seed", type=Path, required=True)
    for name in ("folder", "tau", "tasks", "score", "out"):
        p.add_argument("--"+name, type=Path, required=True)
    a = p.parse_args()
    report = audit(a.folder, a.tau, a.tasks, a.score, a.run_seed)
    with a.out.open("x", encoding="utf8", newline="\n") as dest:
        json.dump(report, dest, ensure_ascii=False, indent=2)
        dest.write("\n")
    print("Verified receipt sequences", report["eligible"])
