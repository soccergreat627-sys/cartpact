"""Paired, offline τ² Retail audit, one official trial per case in each batch.

python -m evaluation.harness.v10_audit --before RUNS/full94 --after RUNS/full100 --out NEW.json
Optional --outcomes checks independently generated outcome reports. It never runs a
new judge or a reference replay. The exact action-count cohorts are pinned to V8.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from math import isfinite, sqrt
from pathlib import Path
import re
import sqlite3

from . import flow_diagnosis, plan_audit, retail_outcomes, service_report as service
from . import v7_compare, v8_parity, v9_audit
from .plan_audit import require
from .plan_challenge import KINDS, read
from .service_report import file_at

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "evaluation/data/tau_retail/upstream_data/tau2/domains/retail"
ANCHOR = REPO / "reports/archive/plan-v8-full.json"
# Digest of only sorted [task,number of write actions] pairs from the historical report.
SPLIT_SHA256 = "35bff913867121bd3fe3b86fe544256795e1e0b9f6dbe6d8532774604eeae4a4"
FOCUS_SHA256 = "128ebe9a0d9f7f5a977d4169991da5a86bef0e9a21da24eab88d6f407f1b657b"
FEATURES = (
    "guided_tools",
    "service_v2",
    "tasks_v3",
    "flow_v4",
    "compose_v5",
    "state_v6",
    "sequence_v62",
    "v7",
    "v8",
    "v9",
    "v10",
)
SETTINGS = ("model", "profile", "amount_format", "parallel", "dialogue_limit", "trials")


def _sha(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _cohort(rows, anchor):
    old = read(anchor)
    counts = sorted((r["task"], r["refs"]) for r in rows)
    require(
        old["version"] == 1
        and _sha(counts) == SPLIT_SHA256
        and counts == sorted((r["task"], r["refs"]) for r in old["cases"]),
        "Retail split changed",
    )
    focus = set(old["focus_ids"])
    require(
        _sha(sorted(focus)) == FOCUS_SHA256
        and len(focus) == v9_audit.FOCUS_COUNT
        and focus == {r["task"] for r in old["cases"] if r["focus"]},
        "Invalid historical focus set",
    )
    for row in rows:
        row["focus"] = row["task"] in focus
    for key, (size, total) in v9_audit.SPLIT.items():
        selected = [r for r in rows if r["group"] == key]
        require(len(selected) == size and sum(r["refs"] for r in selected) == total, "Wrong reference groups")


def _definitions(data, anchor):
    # Offline signature matching only. No task instructions, expected arguments
    # or customer identifiers leave this function's audit pipeline.
    db = read(file_at(data, "db.json"))
    tasks = read(file_at(data, "tasks.json"))
    require(len(tasks) == v7_compare.TASK_COUNT, "Expected the complete Retail split")
    index = {}
    rows = []
    for task in tasks:
        task_id = int(task["id"])
        require(task_id not in index, "Duplicate task")
        actions = task["evaluation_criteria"]["actions"] or []
        require(
            all(
                a["name"] in KINDS or not a["name"].startswith(("modify_", "cancel_", "return_", "exchange_"))
                for a in actions
            ),
            "Unclassified reference operation",
        )
        refs = [a for a in actions if a["name"] in KINDS]
        index[task_id] = (refs, flow_diagnosis.owner(task, db) if refs else None)
        rows.append(dict(task=task_id, refs=len(refs), group=v7_compare.GROUPS[min(2, len(refs))]))
    rows.sort(key=lambda r: r["task"])
    _cohort(rows, anchor)
    return rows, index


def _plan(path, index, fingerprints):
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", path.name), "Invalid batch name")
    m = plan_audit._manifest(path.parent, path.name)
    require(
        m["profile"] == "plan-multi"
        and m["trials"] == 1
        and len(m["tasks"]) == len(index)
        and set(m["tasks"]) == set(index),
        "Expected one complete trial per task",
    )
    require(
        m["amount_format"] in {"cents", "tau2-float"}
        and all(service.integer(m.get(k)) for k in ("parallel", "dialogue_limit", "token_cap")),
        "Invalid batch limits",
    )
    require(all(m.get(k, "0") in ("0", "1") for k in FEATURES), "Invalid feature setting")
    require(all(m["data"].get(k) in v for k, v in fingerprints.items()), "Different Retail data")
    for name, digest in m["transport"].items():
        prefix = "core" if name == "glm_chat.py" else "evaluation/harness"
        require(m["source"].get(f"{prefix}/{name}") == digest, "Transport source mismatch")
    numbered = {p.name for p in path.iterdir() if p.is_dir() and p.name.isdecimal()}
    require(numbered == {str(t) for t in index}, "Missing or unexpected task directory")
    for task in index:
        folder = file_at(path, str(task))
        require([p.name for p in folder.glob("trial-*")] == ["trial-1"], "Missing or extraneous trial")
    return m


def _receipts(folder, mode, written):
    path = file_at(folder, "retail.sqlite")
    wal = file_at(folder, "retail.sqlite-wal")
    require(not wal.exists() or wal.stat().st_size == 0, "Uncheckpointed trial database")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        require(
            db.execute("SELECT value FROM meta WHERE key='amount_format'").fetchall() == [(mode,)],
            "Run and persisted currency formats differ",
        )
        recorded = {
            op: (client, conv, owner, kind, order, json.loads(args))
            for op, client, conv, owner, kind, order, args in db.execute(
                "SELECT op_id,client_user_id,conv_id,retail_user_id,kind,order_id,args_json FROM action_operations"
            )
        }
        consumed = {
            op: (client, conv, owner, kind, order, json.loads(args))
            for op, client, conv, owner, kind, order, args in db.execute(
                "SELECT op_id,client_user_id,conv_id,retail_user_id,kind,order_id,args_json "
                "FROM pending_actions WHERE status='consumed'"
            )
        }
        require(len(recorded) == written and recorded == consumed, "Consumed previews disagree with ledger")
        for op, client, conv, owner, event, order, raw in db.execute(
            "SELECT op_id,client_user_id,conv_id,retail_user_id,event_type,order_id,payload_json FROM retail_events"
        ):
            if not event.endswith("_executed") and event != "return_requested":
                continue
            payload = json.loads(raw)
            require(
                recorded.pop(op, None) == (client, conv, owner, payload["kind"], order, payload["args"]),
                "Receipt and event disagree",
            )
        require(not recorded, "Unmatched receipt")


def _read_arm(path, alias, manifest, rows, index, outcome):
    arm = service.arm(path.parent, path.name)
    trials = {(r["task"], r["trial"]): r for r in arm["cases"]}
    require(
        len(trials) == len(arm["cases"]) and trials.keys() == {(t, 1) for t in index}, "Unpaired trial set"
    )
    external = plan_audit._audit_rows(outcome, trials) if outcome is not None else None
    tariffs = set()
    for item in rows:
        t = item["task"]
        slot = trials[t, 1]
        folder = file_at(path, str(t), "trial-1")
        result = read(file_at(folder, "result.json"))
        require(
            not slot["pending"]
            and slot["stop"] not in {"MALFORMED", "UNKNOWN", "MANUAL", "MISSING", "PARTIAL"}
            and not file_at(folder, "manual-stop.json").exists()
            and result["model"] == manifest["model"]
            and result["success"] is slot["success"],
            "Missing or inconsistent result",
        )
        judge = file_at(folder, "judge.json")
        v8_parity._check(result, read(judge) if judge.is_file() else {}, t)
        before = plan_audit._logs(folder, path.name, slot, result)
        detail = v7_compare._case(folder, slot, *index[t])
        require(
            before["writes"] == detail["written"] and before["flagged_writes"] == detail["flagged_writes"],
            "Inconsistent trace counts",
        )
        _receipts(folder, manifest["amount_format"], detail["written"])
        cost = result["cost"]
        prices = [cost[k] for k in ("system_cny", "user_cny", "judge_cny", "total_cny")]
        require(
            all(type(x) in (int, float) and isfinite(x) and x >= 0 for x in prices)
            and abs(sum(prices[:3]) - prices[3]) < 1e-6,
            "Invalid monetary ledger",
        )
        tariffs.add(cost["pricing_digest"])
        detail.update(cny=prices[3], service_cny=prices[0])
        if external and external[t, 1]["status"] == "ok":
            require(
                sum(len(result["changed"][k]) for k in retail_outcomes.TABLES)
                == external[t, 1]["entities"]["actual_entities"],
                "Outcome entity totals disagree",
            )
        item[alias] = detail
    require(
        len(tariffs) == 1 and re.fullmatch("[a-f0-9]{64}", next(iter(tariffs))), "Changed tariff within batch"
    )
    return dict(
        batch=path.name,
        source_sha256=sha256(json.dumps(manifest["source"], sort_keys=True).encode()).hexdigest(),
        transport_sha256=_sha(manifest["transport"]),
        order_sha256=_sha(manifest["tasks"]),
        tariff_sha256=next(iter(tariffs)),
        token_cap=manifest["token_cap"],
        outcome_verified=external is not None,
        **{k: manifest[k] for k in SETTINGS},
        **{k: manifest.get(k, "0") for k in FEATURES},
    )


def _meter(path, alias, cap, cases):
    """Reconcile every successful call. Do not charge rejected reservations as observed usage."""
    file = file_at(path.parent, "usage.sqlite")
    file_at(path.parent, "usage.sqlite-wal")
    expected = {f"{path.name}/{r['task']}/1": r for r in cases}
    counts = Counter()
    affected = {}
    billed = {}
    with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        caps = db.execute("SELECT cap FROM settings").fetchall()
        require(len(caps) == 1 and service.integer(caps[0][0]), "Invalid meter cap")
        shared_cap = caps[0][0]
        shared_spend = db.execute("SELECT COALESCE(SUM(reserved),0) FROM usage").fetchone()[0]
        for label, status, inp, out, reserved in db.execute(
            "SELECT label,status,input,output,reserved FROM usage WHERE instr(label,?)=1", (path.name + "/",)
        ):
            require(label in expected and service.integer(reserved) is not None, "Invalid reservation")
            task = expected[label]["task"]
            if status == "ok":
                require(
                    service.integer(inp) is not None
                    and service.integer(out) is not None
                    and inp + out == reserved,
                    "Invalid billed usage",
                )
                bucket = billed.setdefault(label, Counter())
                bucket.update(requests=1, input_tokens=inp, output_tokens=out)
                counts["ok"] += 1
                counts["billed_tokens"] += reserved
            else:
                key = {"429": "rate_limited", "reserved": "unfinished"}.get(str(status), "other_rejected")
                counts[key] += 1
                counts["held_tokens"] += reserved
                affected.setdefault(key, set()).add(task)
    for label, item in expected.items():
        usage = billed.get(label, Counter())
        require(
            all(usage[k] == item[alias][k] for k in ("requests", "input_tokens", "output_tokens")),
            "Successful usage differs from trial",
        )
        for cause in ("BUDGET_STOP", "INPUT_LIMIT"):
            if item[alias]["stop"] == cause:
                affected.setdefault(cause, set()).add(item["task"])
    flags = sorted(affected)
    if counts["held_tokens"]:
        flags.append("held_reservations")
    if shared_cap != cap:
        flags.append("cap_changed")
    if shared_spend > shared_cap:
        flags.append("shared_cap_exceeded")
    if counts["billed_tokens"] + counts["held_tokens"] > cap:
        flags.append("batch_cap_exceeded")
    keys = ("ok", "billed_tokens", "held_tokens", "rate_limited", "other_rejected", "unfinished")
    return dict(
        verified_trials=len(cases),
        declared_cap=cap,
        shared_cap=shared_cap,
        anomalies=flags,
        task_ids={k: sorted(v) for k, v in affected.items()},
        **{k: counts[k] for k in keys},
    )


def _interval(hits, total):
    """Descriptive Wilson interval for one arm, separate from the paired test."""
    if not total:
        return None
    z = 1.959963984540054
    p = hits / total
    center = p + z * z / (2 * total)
    error = z * sqrt((p * (1 - p) + z * z / (4 * total)) / total)
    denominator = 1 + z * z / total
    return [max(0, (center - error) / denominator), min(1, (center + error) / denominator)]


def _block(cases, names):
    left, right = names
    block = v7_compare._block(cases, names)
    block["safety"] = {name: v9_audit._safety(cases, name) for name in names}
    for name, s in block["summary"].items():
        v9_audit._extend(s, cases, name)
        s["success_wilson95"] = _interval(s["success"], s["planned"])
        s["total_cny"] = round(sum(c[name]["cny"] for c in cases), 8)
        s["service_cny"] = round(sum(c[name]["service_cny"] for c in cases), 8)
        s["db_mismatch_despite_exact_actions"] = [
            c["task"]
            for c in cases
            if c["refs"] > 0
            and c["refs"] == c[name]["written"] == c[name]["matched"]
            and c[name]["db"] == "fail"
        ]
        s["budget_stop_ids"] = [c["task"] for c in cases if c[name]["stop"] in {"BUDGET_STOP", "INPUT_LIMIT"}]
        s["matched_count_histogram"] = dict(Counter(str(c[name]["matched"]) for c in cases))
    pair = block["paired"][f"{left}_vs_{right}"]
    pair["delta_pp"] = 100 * (pair["gains"] - pair["losses"]) / len(cases) if cases else None
    progress = {}
    for label, field in (("matched", "matched"), ("additional_writes", "unmatched")):
        higher = [c["task"] for c in cases if c[right][field] > c[left][field]]
        lower = [c["task"] for c in cases if c[right][field] < c[left][field]]
        progress[label] = dict(
            higher_ids=higher,
            lower_ids=lower,
            unchanged=len(cases) - len(higher) - len(lower),
            net=sum(c[right][field] - c[left][field] for c in cases),
        )
    pair["progress"] = progress
    pair["both_failed_more_matched_ids"] = [
        c["task"]
        for c in cases
        if not c[left]["success"] and not c[right]["success"] and c[right]["matched"] > c[left]["matched"]
    ]
    return block


def _outcomes(paths, names):
    if not paths:
        return {}, []
    records = {}
    hashes = []
    for path in paths:
        data = Path(path).read_bytes()
        raw = json.loads(data.decode("utf-8-sig"))
        require(raw["version"] == 1, "Unsupported outcomes version")
        hashes.append(sha256(data.replace(b"\r\n", b"\n")).hexdigest())
        for name in names:
            if name in raw["batches"]:
                require(name not in records, "Duplicate outcome batch")
                records[name] = raw["batches"][name]
    require(set(records) == set(names), "Missing outcome data for a paired arm")
    return records, hashes


def compare(before, after, *, data=DATA, anchor=ANCHOR, outcomes=()):
    dirs = (Path(before).resolve(), Path(after).resolve())
    require(dirs[0] != dirs[1], "Pair two separate runs")
    labels = tuple(d.name for d in dirs)
    names = labels if labels[0] != labels[1] else ("before", "after")
    require(not outcomes or names == labels, "Outcome matching requires distinguishable batch names")
    require(not set(names) & {"task", "group", "refs", "focus", "reference_error"}, "Ambiguous batch name")
    rows, index = _definitions(Path(data), Path(anchor))
    fingerprints = retail_outcomes._fingerprints(Path(data))
    plans = {name: _plan(path, index, fingerprints) for name, path in zip(names, dirs, strict=True)}
    checks, digests = _outcomes(outcomes, names)
    builds = {}
    meter = {}
    for name, path in zip(names, dirs, strict=True):
        m = plans[name]
        builds[name] = _read_arm(path, name, m, rows, index, checks.get(name))
        meter[name] = _meter(path, name, m["token_cap"], rows)
    left, right = names
    for c in rows:
        c["reference_error"] = c[left]["reference_error"] or c[right]["reference_error"]
    reference_disagreement = [
        c["task"] for c in rows if c[left]["reference_error"] != c[right]["reference_error"]
    ]
    settings = (*SETTINGS, "transport_sha256", "tariff_sha256", "order_sha256")
    differences = [k for k in settings if builds[left][k] != builds[right][k]]
    groups = {g: _block([r for r in rows if r["group"] == g], names) for g in v7_compare.GROUPS}
    for key, on in (("focus", True), ("nonfocus", False)):
        groups[key] = _block([r for r in rows if r["focus"] is on], names)
    result = _block(rows, names)
    for name in names:
        require(
            result["summary"][name]["tokens"] == meter[name]["billed_tokens"]
            and result["summary"][name]["requests"] == meter[name]["ok"],
            "Summary and meter disagree",
        )
    return dict(
        version=1,
        arms=list(names),
        **result,
        groups=groups,
        builds=builds,
        cases=rows,
        data={k: plans[k]["data"] for k in names},
        meter=meter,
        split_sha256=SPLIT_SHA256,
        focus_ids=[c["task"] for c in rows if c["focus"]],
        outcome_digests=digests,
        comparison=dict(
            settings_changed=differences,
            mixed_currency=builds[left]["amount_format"] != builds[right]["amount_format"],
            source_identical=builds[left]["source_sha256"] == builds[right]["source_sha256"],
            feature_changes=[k for k in FEATURES if builds[left][k] != builds[right][k]],
            reference_disagreement_ids=reference_disagreement,
        ),
        notes=[
            "Both arms retain every planned trial, including aborts and reference anomalies. The official stored success bit is checked, never adjusted.",
            "zero, one and multi are fixed by V8 reference-write counts. focus is the overlapping historical set of 61 tasks.",
            "Matched writes use account and canonical argument multiplicity. Extra writes and missing references are separate.",
            "Progress counts changes in write coverage. Only the paired strict outcomes count as wins or losses.",
            "p is the two-sided exact McNemar test. Arm intervals are descriptive Wilson 95% intervals. Group tests are exploratory.",
            "Different currency formats or other changed settings confound attribution to controller changes.",
            "Reservations, rejected calls and successful usage are separate. Shared caps apply across batches.",
            "Optional outcome digests reflect supplied external reports. No new outcome evaluation is performed.",
        ],
    )


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "out"):
        cli.add_argument("--" + key, type=Path, required=True)
    cli.add_argument("--data", type=Path, default=DATA)
    cli.add_argument("--anchor", type=Path, default=ANCHOR)
    cli.add_argument("--outcomes", type=Path, nargs="+", default=[])
    args = cli.parse_args(argv)
    out = args.out.resolve()
    if (
        out.exists()
        or out.suffix != ".json"
        or any(out.is_relative_to(d.resolve()) for d in [args.before, args.after, args.data])
    ):
        cli.error("Choose an unused JSON path outside the run and data directories")
    try:
        report = compare(args.before, args.after, data=args.data, anchor=args.anchor, outcomes=args.outcomes)
        payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        with out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(payload)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, sqlite3.Error):
        cli.error(
            "Evidence is missing or inconsistent. Check the manifests, official results, ledgers, usage meter and cohort."
        )
    print("checked", len(report["cases"]), "paired trials", sha256(payload.encode()).hexdigest())


if __name__ == "__main__":
    main()
