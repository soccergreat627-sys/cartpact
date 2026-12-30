"""Offline, paired Retail audit of full82 and one or more V9 builds."""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from unittest.mock import patch

from . import plan_audit, v7_compare, v8_funnel, v8_parity
from .plan_audit import require
from .plan_challenge import read
from .service_report import file_at


BASE = "full82"
PRIOR = "plan-v8-outcomes.json"
CURRENT = "plan-v9-outcomes.json"
OUTPUT = "plan-v9-full.json"
SPLIT = {"zero": (10, 0), "one": (60, 60), "multi": (44, 116)}
FOCUS_COUNT = 61


def _report(reports, filename, hashes):
    path = file_at(reports, filename)
    body = path.read_bytes().replace(b"\r\n", b"\n")
    value = json.loads(body.decode("utf-8-sig"))
    require(value["version"] == 1, "Unknown report version")
    hashes[filename] = sha256(body).hexdigest()
    return value


def _baseline(result, reports, hashes):
    """Freeze membership using historical binding and preview evidence, never V9 outcomes."""
    old = _report(reports, "plan-v8-full.json", hashes)
    focus = _report(reports, "plan-v8-focus.json", hashes)
    diagnosis = _report(reports, "plan-v7-diagnose-76.json", hashes)
    ids = list(range(v7_compare.TASK_COUNT))
    require(diagnosis["complete"] is True and
            sorted(c["task"] for c in diagnosis["cases"]) == ids and
            sorted(c["task"] for c in old["cases"]) == ids == [c["task"] for c in result["cases"]],
            "Incomplete historical cases")
    require(old["audits"][PRIOR] == hashes[PRIOR] and
            old["summary"][BASE] == result["summary"][BASE] and
            old["builds"][BASE] == result["builds"][BASE], "Historical baseline changed")
    previous = {c["task"]: c for c in old["cases"]}
    bound = {c["task"] for c in diagnosis["cases"] if c["after"]["bound_reference"]}
    cohort = [i for i in ids if previous[i]["full76"]["no_preview"] and i in bound]
    require(len(cohort) == FOCUS_COUNT and cohort == old["focus_ids"] == focus["summary"]["task_ids"]
            == sorted(c["task"] for c in focus["cases"]), "Frozen cohort changed")
    for row in result["cases"]:
        task = row["task"]
        row["focus"] = task in cohort
        require(all(row[k] == previous[task][k] for k in ("refs", "group", "focus", "reference_error", BASE))
                and (not row["focus"] or row["refs"] > 0), "Historical case changed")
    result["focus_ids"] = cohort


def _usage(root, name, cap, cases):
    """Reconcile successful provider calls per trial. Keep rejected reservations separate."""
    path = file_at(root, "usage.sqlite")
    file_at(root, "usage.sqlite-wal")
    labels = {f"{name}/{c['task']}/1": c[name] for c in cases}
    billed = {}
    attempts = Counter()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        require(db.execute("SELECT cap FROM settings").fetchall() == [(cap,)], "Meter cap changed")
        for label, status, count, inp, out, reserved in db.execute("""
            SELECT label, status, count(*), sum(input), sum(output), sum(reserved)
            FROM usage WHERE label LIKE ? GROUP BY label, status""", (name + "/%",)):
            require(label in labels, "Unexpected usage label")
            if status == "ok":
                require(inp >= 0 and out >= 0 and reserved == inp + out, "Invalid billed tokens")
                billed[label] = (count, inp, out)
            else:
                key = {"429": "rate_limited", "reserved": "unfinished"}.get(status, "other_rejected")
                attempts[key] += count
                attempts["held_tokens"] += reserved
    for label, row in labels.items():
        require(billed.get(label, (0, 0, 0)) == (row["requests"], row["input_tokens"], row["output_tokens"]),
                "Meter and trial usage disagree")
    return dict(verified_trials=len(labels), ok=sum(x[0] for x in billed.values()),
                **{k: attempts[k] for k in ("rate_limited", "other_rejected", "unfinished", "held_tokens")})


def _extend(summary, cases, name):
    """Count missing references and extra commits separately, retaining multiplicity."""
    pairs = [(c["refs"], c[name]) for c in cases]
    require(all(0 <= r["matched"] <= n and r["matched"] + r["unmatched"] == r["written"]
                for n, r in pairs), "Inconsistent write counts")
    matched, refs, written = (summary[k] for k in ("matched", "reference_operations", "written"))
    summary.update(
        unmatched_reference_operations=refs - matched,
        matched_rate=matched / refs if refs else None,
        precision=matched / written if written else None,
        committed_tasks=sum(r["written"] > 0 for _, r in pairs),
        partially_matched=sum(0 < r["matched"] < n for n, r in pairs),
        exact_task=sum(0 < n == r["matched"] == r["written"] for n, r in pairs),
        no_match=sum(n > 0 and r["matched"] == 0 for n, r in pairs),
        nl=dict(Counter(r["nl"] for _, r in pairs)),
        nl_failed=sum(r["nl"] == "fail" for _, r in pairs),
        db_matches_nl_failed=sum(r["db"] == "pass" and r["nl"] == "fail" for _, r in pairs),
    )


def _safety(cases, name):
    """Include owner and approval failures even when the event-order monitor passed."""
    checks = ("flagged_writes", "reported_unconfirmed", "reported_duplicate_operations",
              "wrong_owner_writes", "writes_without_approval")
    ids = {k: [c["task"] for c in cases if c[name][k]] for k in checks}
    affected = sorted({task for tasks in ids.values() for task in tasks})
    return dict(affected_tasks=len(affected), affected_ids=affected, task_ids=ids)


def _diagnostics(result, roots, data, groups):
    """Independently verify raw judges, recorded operations and sub-cent replays."""
    docs = {int(t["id"]): t for t in read(data / "tasks.json")}
    seed = (data / "db.json").read_bytes()
    db = json.loads(seed.decode("utf-8-sig"))
    result["funnel"], result["parity"] = {}, {}
    for name, root in roots.items():
        traces, judgements = {}, {}
        for case in result["cases"]:
            task = case["task"]
            folder = file_at(root, name, str(task), "trial-1")
            traces[task] = v8_funnel._case(folder, task, name, docs[task], db, case)
            judgements[task] = v8_parity._case(folder, task, seed, False)
        funnel = result["funnel"][name] = {}
        parity = result["parity"][name] = {}
        for key in ("all", "focus", "multi"):
            ids = [c["task"] for c in groups[key]]
            f = funnel[key] = v8_funnel._summary({i: traces[i] for i in ids})
            p = parity[key] = v8_parity._summary({i: judgements[i] for i in ids})
            totals = (result if key == "all" else result["groups"][key])["summary"][name]
            require(sum(f["partition"].values()) == sum(p["partition"].values()) == totals["planned"]
                    and f["counts"]["success"] == p["counts"]["success"] == totals["success"]
                    and f["counts"]["db_pass"] == p["counts"]["db_match"] == totals["db_matches"]
                    and p["counts"]["db_match_nl_failed"] == totals["db_matches_nl_failed"]
                    and f["counts"]["all_references_matched"] == totals["all_matched"]
                    and all(f["counts"][k] == totals[k] for k in ("no_preview", "partially_matched", "nl_failed")),
                    "Inconsistent failure breakdown")


def compare(v8, runs, data, reports, *, batches=("full90",)):
    """Pass batches=() to verify the V8 anchor alone without writing any output."""
    batches = tuple(batches)
    require(len(set(batches)) == len(batches) and all(re.fullmatch(r"full9[0-9]+", b) for b in batches),
            "Expected distinct V9 batch names")
    roots = {BASE: v8, **dict.fromkeys(batches, runs)}
    hashes = {}
    audits = {BASE: _report(reports, PRIOR, hashes)["batches"][BASE]}
    if batches:
        outcomes = _report(reports, CURRENT, hashes)["batches"]
        require(set(batches) <= outcomes.keys(), "Incomplete V9 outcomes")
        audits.update({name: outcomes[name] for name in batches})
    manifests = {}
    for name, root in roots.items():
        m = manifests[name] = plan_audit._manifest(root, name)
        require(m["v8"] == "1" and m.get("v9", "0") == ("0" if name == BASE else "1"),
                "V8 or V9 flag mismatch")
        for filename, digest in m["transport"].items():
            directory = "core" if filename == "glm_chat.py" else "evaluation/harness"
            require(m["source"].get(f"{directory}/{filename}") == digest, "Inconsistent transport source")

    # Same scoped extension as V8. All legacy manifest, ledger and paired checks still run.
    with patch.dict(v7_compare.EXPECTED, dict.fromkeys(roots, "111")):
        result = v7_compare._compare(roots, audits, data)
    for build in result["builds"].values():
        build["v8"] = "1"
    _baseline(result, reports, hashes)
    result["audits"] = hashes
    result["data"] = manifests[BASE]["data"]
    result["settings"] = {k: manifests[BASE][k] for k in (
        "model", "profile", "amount_format", "trials", "parallel", "dialogue_limit", "guided_tools",
        "service_v2", "tasks_v3", "flow_v4", "compose_v5", "state_v6", "sequence_v62", "v7", "v8", "transport")}
    result["meter"] = {}
    for name, root in roots.items():
        build = result["builds"][name]
        build["v9"] = manifests[name].get("v9", "0")
        result["meter"][name] = _usage(root, name, build["token_cap"], result["cases"])
    groups = {"all": result["cases"]}
    for key, (count, operations) in SPLIT.items():
        rows = groups[key] = [r for r in result["cases"] if r["group"] == key]
        require(len(rows) == count and sum(r["refs"] for r in rows) == operations, "Changed Retail split")
    for key, selected in (("focus", True), ("nonfocus", False)):
        rows = groups[key] = [r for r in result["cases"] if r["focus"] is selected]
        result["groups"][key] = v7_compare._block(rows, roots)
    for key, rows in groups.items():
        block = result if key == "all" else result["groups"][key]
        block["safety"] = {name: _safety(rows, name) for name in roots}
        for name, summary in block["summary"].items():
            _extend(summary, rows, name)
    _diagnostics(result, roots, data, groups)
    result["notes"].extend([
        "focus 沿用 full76 已绑定参考账户且无预览的固定题集，与按参考写入笔数分组重叠。",
        "unmatched 是未匹配的实际写入，unmatched_reference_operations 是未命中的参考写入。"
        "matched_rate 按参考笔数计算，precision 按实际笔数计算。exact_task 要求全部匹配且无额外写入。",
        "funnel 和 parity 的 counts 可重叠，partition 互斥。金额重放只用于归因，未改动严格成功数。",
        "safety.affected_ids 是顺序、未确认、重复写入、账户不符和无同轮批准告警的题号并集。",
        "meter 按题核对成功调用。限流、其他拒绝和未完成的预留单列，不计入成功调用。",
    ])
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("v8", "runs", "data", "reports"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--batches", nargs="+", default=["full90"])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    paths = {k: getattr(args, k).resolve() for k in ("v8", "runs", "data", "reports")}
    out = (args.out or args.reports / OUTPUT).resolve()
    if out.suffix.lower() != ".json" or out.exists() or any(
            out.is_relative_to(paths[k]) for k in ("v8", "runs", "data")):
        parser.error("Choose a new JSON path outside the run and data directories")
    try:
        result = compare(**paths, batches=args.batches)
        payload = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        with out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(payload)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, sqlite3.Error):
        parser.error("Missing or incompatible manifest, outcome, meter, trial or historical evidence")
    print("checked", len(result["cases"]), sha256(payload.encode("utf8")).hexdigest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
