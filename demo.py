"""Replay two recorded CartPact runs offline. No live evaluation or model calls."""

import argparse
import json
from itertools import zip_longest
from pathlib import Path

REPORTS = Path(__file__).resolve().parent / "reports" / "archive"
PAIRS = ("cents", "native", "iteration")
VERSIONS = {
    "full94": "V9.4",
    "full949": "V9.4",
    "full101": "V10.1",
    "full102": "V10.2",
    "full103": "V10.2",
}


def verify(pair, traces):
    """Reconcile both runs with the exported counts before displaying any case."""
    cases = pair["cases"]
    ids = {case["task"] for case in cases}
    if len(ids) != len(cases) or ids != set(range(114)):
        raise ValueError("Expected exactly one record per task ID (0-113)")

    multi = [case for case in cases if case["refs"] >= 2]
    for arm in pair["arms"]:
        for case in cases:
            task = case["task"]
            stats = case[arm]
            turns = traces[str(task)][arm]
            commits = sum(len(turn[4]) for turn in turns)
            if (len(turns), commits) != (stats["turns"], stats["written"]):
                raise ValueError(f"Trace count mismatch for {arm}, task {task}")
            if not (
                0 <= stats["matched"] <= min(case["refs"], commits)
                and stats["matched"] + stats["unmatched"] == commits
            ):
                raise ValueError(f"Write count mismatch for {arm}, task {task}")

        for rows, audit in ((cases, pair["summary"]), (multi, pair["groups"]["multi"]["summary"])):
            totals = {"planned": len(rows), "reference_operations": sum(c["refs"] for c in rows)}
            for key in ("turns", "written", "matched", "unmatched", "success"):
                totals[key] = sum(c[arm][key] for c in rows)
            for key, value in totals.items():
                if value != audit[arm][key]:
                    raise ValueError(f"Audit mismatch for {arm}, {len(rows)} tasks, {key}")


def describe(turn):
    route, slot, active, previews, commits = turn
    events = []
    for label, actions in (("COMMIT", commits), ("Preview", previews)):
        for action, alias in actions:
            events.append(f"{label} {action.replace('_', ' ')} {alias}".rstrip())
    if route != "preview":
        step = {
            "identity": "Check identity", "identity_retry": "Retry identity check",
            "intake": "Gather requests", "await": "Await confirmation",
            "conflict": "Resolve conflict", "handoff": "Hand off",
            "collect": "Ask for", "followup": "Follow up",
        }.get(route, route.capitalize())
        if slot and slot != route:
            detail = "alternative" if slot == "different" else slot
            step += f" {detail}" if route == "collect" else f" ({detail})"
        elif route == "collect":
            step += " details"
        events.append(step)
    line = f"{active:>2}  " + " / ".join(events)
    if len(line) <= 34:
        return [line]
    return [f"{active:>2}  {events[0]}", *(f"    {event}" for event in events[1:])]


def outcome(stats):
    if stats["success"]:
        return "PASS"
    if not stats["valid"]:
        return "FAIL (incomplete)"
    if stats["reference_error"]:
        return "FAIL (reference error)"
    if stats["db"] != "pass":
        return "FAIL (database mismatch)"
    return "FAIL (language check)" if stats["nl"] == "fail" else "FAIL"


def summary(pair, arm):
    all_tasks = pair["summary"][arm]
    multi = pair["groups"]["multi"]["summary"][arm]
    return [
        VERSIONS[arm],
        f"{all_tasks['success']}/{all_tasks['planned']}",
        f"{multi['success']}/{multi['planned']}",
        f"{multi['matched']}/{multi['reference_operations']}",
        multi["unmatched"],
    ]


def replay(name, task):
    pair = json.loads((REPORTS / f"plan-v10-{name}.json").read_text(encoding="utf-8"))
    traces = json.loads((REPORTS / "plan-v10-traces.json").read_text(encoding="utf-8"))
    verify(pair, traces)
    case = next(c for c in pair["cases"] if c["task"] == task)
    left, right = pair["arms"]
    amount = pair["builds"][left]["amount_format"]
    print(f"CartPact | Recorded replay | Amounts: {amount} | No live evaluation\n")
    labels = [
        "Retail benchmark",
        "All tasks: strict passes",
        "Multi-action: strict passes",
        "Multi-action: matched reference writes",
        "Multi-action: unmatched commits",
    ]
    for label, a, b in zip(labels, summary(pair, left), summary(pair, right)):
        print(f"{label:<40}{a:>10}{b:>10}")

    print(f"\nTask {task} | Reference writes: {case['refs']} | Independently simulated conversations")
    print("Active includes waiting and blocked requests. Letters identify orders.")
    print("Preview shows a proposed write. COMMIT records a local write.\n")
    print(f"Turn   {'Active / ' + VERSIONS[left]:<37}Active / {VERSIONS[right]}")
    runs = traces[str(task)]
    for i, (a, b) in enumerate(zip_longest(runs[left], runs[right]), 1):
        number = str(i)
        for x, y in zip_longest(describe(a) if a else [], describe(b) if b else [], fillvalue=""):
            print(f"{number:>4}   {x:<37}{y}".rstrip())
            number = ""
    scores = [f"{case[k]['matched']} matched, {case[k]['unmatched']} unmatched" for k in pair["arms"]]
    print(f"\nWrites {scores[0]:<37}{scores[1]}")
    print(f"Task   {outcome(case[left]):<37}{outcome(case[right])}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", type=int, default=30, help="recorded task ID, 0-113 (default: 30)")
    parser.add_argument("--pair", choices=PAIRS, default="cents", help="comparison (default: cents)")
    args = parser.parse_args(argv)
    if not 0 <= args.task <= 113:
        parser.error("task ID must be between 0 and 113")
    try:
        replay(args.pair, args.task)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        parser.error(f"Cannot replay report: {error}")


if __name__ == "__main__":
    main()
