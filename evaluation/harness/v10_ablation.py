"""Offline paired planner ablation. Never call a model or open an application database.

Input ends at the user's message that led to the first preview in a recorded
conversation, or at the last turn if no preview was made. No reference objects
enter the task compiler. This measures proposed order/action scopes, not writes.
"""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from agents.core.planning.world import World
from agents.core.planning.ledger import Book, update
from agents.core.planning.selection import explicit_set
from agents.core.planning.intake import canonical
from agents.core.planning.agenda import Agenda, compile_turn
from agents.core.planning.scope import reconcile
from agents.core.planning.constraints import check_scopes
from evaluation.harness.plan_challenge import KINDS
from evaluation.harness.v10_currency import DEFAULT_SEED
from evaluation.harness.v10_report import REPORTS, read

MODES = ("legacy", "incremental", "checked")


def prefix(events):
    owner = None
    lines = []
    start = None
    for num, event in enumerate(events, 1):
        if event["turn"] != num or event["pending_before"]:
            raise ValueError("Discontinuous pre-preview record")
        lines.append(event["user_message"])
        if event["retail_user_id"]:
            if owner and owner != event["retail_user_id"]:
                raise ValueError("Owner changed before preview")
            if not owner:
                start = num
            owner = event["retail_user_id"]
        if event["pending_after"] or event["prepared_op_ids"]:
            break
    return owner, start, lines


def proposals(seed, owner, start, lines, mode):
    if mode not in MODES:
        raise ValueError("Unknown planner intervention")
    if not owner:
        return Counter()
    customer = deepcopy(seed["users"][owner])
    world = World({oid: deepcopy(seed["orders"][oid]) for oid in customer["orders"]}, customer)
    old = mode == "legacy"
    plan = Book(owner) if old else Agenda(owner)
    for num, raw in enumerate(lines, 1):
        msg = raw if old else canonical(raw)
        plan.evidence[str(num)] = msg
        if num < start:
            continue
        already = getattr(plan, "scanned", 0)
        if old:
            update(plan, world, {"goals": []}, msg)
        else:
            compile_turn(plan, world, {"goals": []}, msg)
        expanded = explicit_set(plan, world, msg)
        if mode == "checked":
            check_scopes(plan, world, already)
        if expanded and not old:
            reconcile(plan, world, num, msg)
    return Counter((t.action, t.order or None) for t in plan.active())


def summarize(found, target):
    return {
        "proposed": found.total(),
        "matched": (target & found).total(),
        "extra": (found - target).total(),
    }


def experiment(runs, seedfile=DEFAULT_SEED):
    audit = read(REPORTS / "plan-v10-cents.json")
    tasks = seedfile.with_name("tasks.json")
    for name in audit["arms"]:
        for path in (tasks, seedfile):
            lf = path.read_bytes().replace(b"\r\n", b"\n")
            candidates = {sha256(raw).hexdigest() for raw in (lf, lf.replace(b"\n", b"\r\n"))}
            if audit["data"][name][path.name] not in candidates:
                raise ValueError("Mismatched seed or tasks")
    seed = read(seedfile)
    refs = {int(t["id"]): t["evaluation_criteria"]["actions"] for t in read(tasks)}
    out = {}
    for arm in audit["arms"]:
        if arm not in {"full94", "full102"}:
            raise ValueError("Unexpected input batch")
        results = []
        for case in sorted(audit["cases"], key=lambda c: c["task"]):
            if case["group"] != "multi":
                continue
            task = case["task"]
            path = runs / arm / str(task) / "trial-1" / "events.jsonl"
            events = [json.loads(line) for line in path.read_text("utf8").splitlines()]
            if len(events) != case[arm]["turns"]:
                raise ValueError("Wrong conversation")
            owner, start, lines = prefix(events)
            plans = {m: proposals(seed, owner, start, lines, m) for m in MODES}
            target = Counter(
                (KINDS[a["name"]], a["arguments"].get("order_id"))
                for a in refs[task]
                if a["name"] in KINDS
            )
            if target.total() != case["refs"]:
                raise ValueError("Reference count mismatch")
            results.append(
                dict(
                    task=task,
                    prefix=len(lines),
                    bound=bool(owner),
                    refs=target.total(),
                    **{m: summarize(plans[m], target) for m in MODES},
                )
            )
        if len(results) != 44 or sum(t["refs"] for t in results) != 116:
            raise ValueError("Expected all multi-task runs")
        summary = {"authenticated": sum(c["bound"] for c in results)}
        for mode in MODES:
            summary[mode] = {
                k: sum(t[mode][k] for t in results) for k in ("proposed", "matched", "extra")
            }
        out[arm] = dict(summary=summary, cases=results)
    return dict(
        design=[
            "Hold each recorded customer prefix fixed up to the first preview or end of dialogue. Use the recorded account binding time, original seed and no model-supplied proposals in all arms.",
            "Compare V9 update and common explicit-set resolution with V10 canonicalization, incremental compilation and optional competing-scope validation. No prompts, slot management, previews, dispatch or approvals.",
            "Only active action + order pairs count, with multiplicity. Target is the entire task, including future requests. No credit for an unauthenticated customer.",
            "This is an offline module ablation on seen traces. It neither reconstructs a live conversation nor scores item choice, permission, database results or causal impact on pass rate.",
        ],
        prefixes=out,
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--runs", type=Path, required=True)
    args = cli.parse_args()
    report = experiment(args.runs)
    (REPORTS / "plan-v10-ablation.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf8", newline="\n"
    )
    print({k: v["summary"] for k, v in report["prefixes"].items()})
