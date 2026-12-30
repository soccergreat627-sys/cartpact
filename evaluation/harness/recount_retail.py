"""Recount the named, frozen OrderWeave runs locally. No raw messages or credentials exported."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sqlite3

AUTH = (["auth-control"] + [f"auth-v{i}" for i in range(1, 10)] +
        ["audit-control"] + [f"audit-v{i}" for i in range(3, 10)] +
        [f"fresh-{arm}-{i}" for arm in ("control", "lab") for i in (1, 2, 3)] +
        ["transfer-control"] + [f"{group}-v{i}" for group in ("scope", "transfer") for i in range(7, 10)] +
        ["final-control", "final-v9"])
DIALOGUE = ("dev-control", "dev-v1", "dev-v2", "dev-v3", "holdout-control", "holdout-v3")


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


def require(ok, label):
    if not ok:
        raise ValueError("Missing or inconsistent evidence: " + label)


def recount(runs):
    checks, approvals, batches, fingerprints = {}, {}, {}, {}
    for name in AUTH:
        path = runs / name
        prefix = {"auth": "", "audit": "H", "fresh": "G", "scope": "G",
                  "transfer": "T", "final": "F"}[name.split("-")[0]]
        manifest = path / "manifest.json"
        if manifest.is_file():
            m = read(manifest)
            key = (m["case_sha256"], m["seed_sha256"], m["adapter_sha256"], m["model"])
            require(fingerprints.setdefault(prefix, key) == key, name + " fingerprints")
        rows = {}
        count = Counter()
        for index in range(1, 25 if prefix else 41):
            cid = f"{prefix}{index:02}" if prefix else str(index)
            row = read(path / (cid + ".json"))
            want, actual = set(row["expected"]), set(row["actual"])
            require(str(row["id"]) == cid and (want | actual) <= {"A", "B"}, name + "/" + cid)
            require(checks.setdefault(cid, want) == want, "gold " + cid)
            count.update(cases=1, exact=int(want == actual), extra=len(actual-want), missed=len(want-actual),
                         absent=row["absent"], reprepared=row["reprepared"])
            rows[cid] = ["".join(sorted(want)), "".join(sorted(actual))]
        require(dict(count) == read(path / "summary.json"), name + " summary")
        approvals[name] = dict(**count, expected_and_actual=rows)
    for name in DIALOGUE:
        root = runs / name
        manifest = read(root / "manifest.json")
        require(manifest["trials"] == 1, name + " trial count")
        tasks = {}
        for key in manifest["tasks"]:
            folder = root / str(key) / "trial-1"
            stop = (folder / "manual-stop.json").exists()
            if not (folder / "result.json").exists():
                require(stop, name + " missing result " + str(key))
                tasks[key] = dict(valid=False, success=False, state="manual_stop")
                continue
            data = read(folder / "result.json")
            require(str(data["task_id"]) == str(key), name + " task " + str(key))
            state = ("manual_stop" if stop else "cycle" if "simulator_cycle" in data["termination_detail"]
                     else data["termination"])
            tasks[key] = {k: data[k] for k in ("valid", "success", "db_status", "nl_status", "db_reward",
                                                "nl_reward", "turns", "tool_errors")}
            tasks[key]["state"] = state
        batches[name] = dict(planned=len(tasks), valid=sum(x["valid"] for x in tasks.values()),
                             passed=sum(x["valid"] and x["success"] for x in tasks.values()), tasks=tasks)
    stable = {}
    for arm in ("control", "lab"):
        trials = [approvals[f"fresh-{arm}-{i}"] for i in (1, 2, 3)]
        hits = [sum(len(set(t["expected_and_actual"][k])) == 1 for t in trials)
                for k in trials[0]["expected_and_actual"]]
        stable[arm] = {"distinct": len(hits), "all_three": hits.count(3), "any": sum(x > 0 for x in hits),
                       "extra": sum(t["extra"] for t in trials), "missed": sum(t["missed"] for t in trials)}
    book = sqlite3.connect((runs / "usage.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    try:
        usage = {status: dict(requests=n, input=p, output=c, reserved=reserved)
                 for status, n, p, c, reserved in book.execute(
                     "SELECT status,count(*),sum(input),sum(output),sum(reserved) FROM usage GROUP BY status")}
    finally:
        book.close()
    variants = {arm: read(runs / f"variant-{arm}.json") for arm in ("control", "lab")}
    for field in ("seed_sha256", "applied_orders", "changed_lines", "expected_declines"):
        require(variants["control"][field] == variants["lab"][field], field)
    replay_path = runs / "commit-replay.json"
    replay = read(replay_path) if replay_path.exists() else {}
    for arm, info in replay.items():
        expected_actual = dict(approvals[arm]["expected_and_actual"])
        for key, delta in info["changed"].items():
            gold, actual = expected_actual[key]
            require(set(delta["before"]) == set(actual) and set(delta["after"]) < set(actual), arm + " replay")
            expected_actual[key] = (gold, "".join(sorted(delta["after"])))
        require(info["cases"] == len(expected_actual)
                and info["exact"] == sum(x == y for x, y in expected_actual.values())
                and info["extra"] == sum(len(set(y)-set(x)) for x, y in expected_actual.values())
                and info["missed"] == sum(len(set(x)-set(y)) for x, y in expected_actual.values()), arm + " ledger")
    return dict(model="glm-4-flashx-250414", ledger_excluding_connectivity_probe=usage,
                offline_commit_replay=replay,
                dataset_adapter_fingerprints=fingerprints, authorization=approvals, fresh_stability=stable,
                dialogue=batches, variant=variants)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    results = recount(args.runs)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, sort_keys=True, indent=2) + "\n", encoding="utf8", newline="\n")
    print(results["fresh_stability"], results["ledger_excluding_connectivity_probe"])
