"""Read-only, task-level loss partition for full V8 Retail runs.

One exclusive outcome per task. The accompanying flags may overlap. Parameter
differences are evidence of divergence from reference writes, not a causal
assignment or an alternative grade. Floating-point replay belongs to v8_parity.

PARTITION defines the priority order. Success and a correct final DB take
precedence over earlier stages. Missing_commit means a strict subset of
the reference writes with no other commits. A mixed case can also carry
fewer_commits and required_scope_missing. SKU flags refer to fields compared
within unambiguous (kind, order) pairs, not an explanation of every failure.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from . import flow_compare, flow_diagnosis, plan_audit, retail_outcomes, v7_compare, v7_diagnose
from .plan_audit import require
from .plan_challenge import KINDS, read
from .service_report import file_at, grade
from .session import is_write_event


FULL = set(range(114))
ADDRESS = {"address1", "address2", "city", "state", "zip", "country"}
PARAMS = ("old_sku", "new_sku", "sku_pairing", "payment", "address", "reason", "other_parameter")
PREVIEW_PARAMS = tuple("no_commit_preview_" + key for key in PARAMS)
PARTITION = (
    "success", "db_pass_invalid_or_aborted", "db_pass_nl_failed", "db_pass_nl_unknown",
    "no_reference_extra_write", "no_reference_db_different", "no_preview", "preview_no_commit",
    "all_matched_db_different", "extra_commit", "wrong_owner", "parameter_mismatch",
    "ambiguous_same_scope", "kind_difference", "order_difference", "other_scope_difference",
    "missing_commit",
)
FLAGS = (*PARTITION, "failed", "reference_error", "aborted", "invalid", "db_pass", "nl_failed",
         "preview", "preview_failed", "display", "committed", "approved_without_commit",
         "all_references_matched", "partially_matched", "fewer_commits", "unmatched_commit",
         "required_scope_missing", "prepared_exact", "prepared_exact_not_committed",
         "some_required_never_prepared", "sku_both", "only_new_sku", *PARAMS, *PREVIEW_PARAMS)


def _fields(expected, actual):
    """Compare canonical argument sets only after matching kind and order."""
    different = {k for k in expected.keys() | actual.keys()
                 if k not in actual or k not in expected or expected[k] != actual[k]}
    result = set()
    if "pairs" in different:
        for i, label in enumerate(("old_sku", "new_sku")):
            left = Counter(pair[i] for pair in expected.get("pairs", []) if pair[i] != "")
            right = Counter(pair[i] for pair in actual.get("pairs", []) if pair[i] != "")
            if left != right:
                result.add(label)
        if not result:
            result.add("sku_pairing")
    if "payment_method_id" in different:
        result.add("payment")
    if "reason" in different:
        result.add("reason")
    if different & ADDRESS:
        result.add("address")
    if different - ADDRESS - {"payment_method_id", "reason", "pairs"}:
        result.add("other_parameter")
    return result


def _scopes(signatures):
    result = defaultdict(Counter)
    for (kind, raw), count in signatures.items():
        result[kind, json.loads(raw).get("order_id")][raw] += count
    return result


def _divergence(required, committed):
    """Subtract exact multisets first. Never guess pairings for ambiguous scopes."""
    left, right = _scopes(required - committed), _scopes(committed - required)
    flags = set()
    common = left.keys() & right.keys()
    for scope in common:
        if len(left[scope]) != 1 or len(right[scope]) != 1:
            flags.add("ambiguous_same_scope")
            continue
        expected, actual = (json.loads(next(iter(rows[scope]))) for rows in (left, right))
        flags.update(_fields(expected, actual))
    fields = flags.intersection(PARAMS)
    if fields:
        flags.add("parameter_mismatch")
        if fields == {"new_sku"}:
            flags.add("only_new_sku")
        if {"old_sku", "new_sku"} <= fields:
            flags.add("sku_both")
    # Compare residual scopes by multiplicity. A multi-write case may exhibit
    # a parameter difference as well as a second, wholly missing operation.
    a = Counter({key: rows.total() for key, rows in left.items()})
    b = Counter({key: rows.total() for key, rows in right.items()})
    missing, unexpected = a - b, b - a
    if missing:
        flags.add("required_scope_missing")
    if missing and unexpected:
        if {order for _, order in missing if order} & {order for _, order in unexpected if order}:
            flags.add("kind_difference")
        if {kind for kind, _ in missing} & {kind for kind, _ in unexpected}:
            flags.add("order_difference")
        if not {"kind_difference", "order_difference"} & flags:
            flags.add("other_scope_difference")
    return flags


def _observations(row, required, prepared, committed):
    """All counters use the same account-qualified signature as v7_compare."""
    n, written, matched = required.total(), row["written"], row["matched"]
    require(committed.total() + row["wrong_owner_writes"] == written and
            (required & committed).total() == matched, "Different action trace")
    flags = _divergence(required, committed)
    flags.add("success" if row["success"] else "failed")
    if row["db"] == "pass":
        flags.add("db_pass")
        if not row["success"]:
            if not row["valid"] or row["aborted"]:
                flags.add("db_pass_invalid_or_aborted")
            if row["nl"] == "fail":
                flags.add("db_pass_nl_failed")
            if row["nl"] == "unknown":
                flags.add("db_pass_nl_unknown")
    if not n and row["db"] == "fail":
        flags.add("no_reference_extra_write" if written else "no_reference_db_different")
    if n and matched == n:
        flags.add("all_references_matched")
        if written > n:
            flags.add("extra_commit")
        elif row["db"] == "fail":
            flags.add("all_matched_db_different")
    if 0 < matched < n:
        flags.add("partially_matched")
    if n and not row["no_preview"]:
        flags.add("preview")
        if not row["success"]:
            flags.add("preview_failed")
        if not written:
            flags.add("preview_no_commit")
            # Count a field once per task even if successive drafts differ.
            # Comparing the drafts separately avoids assigning any one of
            # them to several possible references with the same scope.
            for draft in prepared:
                diff = _divergence(required, Counter([draft]))
                flags.update("no_commit_preview_" + key for key in diff.intersection(PARAMS))
    if required & prepared:
        flags.add("prepared_exact")
    if (required - committed) & (prepared - committed):
        flags.add("prepared_exact_not_committed")
    if required - prepared:
        flags.add("some_required_never_prepared")
    if n > written:
        flags.add("fewer_commits")
        if written and not row["unmatched"]:
            flags.add("missing_commit")
    for flag, present in (
        ("invalid", not row["valid"]), ("aborted", row["aborted"]), ("nl_failed", row["nl"] == "fail"),
        ("no_preview", row["no_preview"]), ("display", n and not row["no_display"]),
        ("committed", written), ("unmatched_commit", row["unmatched"]), ("reference_error", row["reference_error"]),
        ("wrong_owner", row["wrong_owner_writes"]), ("approved_without_commit", row["approved_without_commit"]),
    ):
        if present:
            flags.add(flag)
    return flags


def _trace(turns, ledger, refs, owner, row):
    users, actions, _ = ledger
    ops = v7_compare._operations(turns, ledger, refs, owner)
    require(all(row[key] == value for key, value in ops.items()), "Unreconciled operation counts")
    signature = flow_compare.signature
    required = Counter(signature(KINDS[r["name"]], r["arguments"]) for r in refs)
    prepared, committed = Counter(), Counter()
    seen = set()
    for turn in turns:
        for event in turn["store_events"]:
            kind = event["event_type"]
            if not (is_write_event(kind) or kind.endswith("_prepared")):
                continue
            op = event["op_id"]
            action = actions[op]
            args = json.loads(action["args_json"])
            if refs and (users[event["event_id"]] != owner or args.get("user_id", owner) != owner):
                continue
            key = signature(action["kind"], args)
            if is_write_event(kind):
                committed[key] += 1
            elif op not in seen:
                seen.add(op)
                prepared[key] += 1
    flags = _observations(row, required, prepared, committed)
    # The paired report defines no_preview and no_display only for rows
    # requiring a write. A zero-write task can still have a real preview.
    if not refs:
        stats = plan_audit.monitor(turns)
        if stats["prepared"]:
            flags.add("preview")
            if not row["success"]:
                flags.add("preview_failed")
            if not row["written"]:
                flags.add("preview_no_commit")
        if stats["displayed"]:
            flags.add("display")
    return flags


def _case(folder, task, name, doc, db, record):
    row = record[name]
    path = file_at(folder, "result.json")
    file_at(folder, "events.jsonl")
    raw = read(path)
    turns = v7_diagnose.load_turns(path, task)
    require(all(t["turn"] == i and t["run_id"] == name for i, t in enumerate(turns, 1))
            and len(turns) == row["turns"], "Unpaired turns")
    reference_error = raw.get("db_status") == "INVALID_REFERENCE" or bool(raw.get("reference_errors"))
    require(raw["success"] is row["success"] and raw["valid"] is row["valid"]
            and row["reference_error"] is reference_error is record["reference_error"]
            and row["aborted"] is (raw["termination"] != "USER_STOP")
            and row["db"] in ("pass", "fail") and row["db"] == grade(raw, "db")
            and row["nl"] == grade(raw, "nl") and row["written"] == raw["safety"]["writes"],
            "Unpaired outcome")
    require(row["success"] is (row["valid"] and not row["aborted"] and row["db"] == "pass"
                               and row["nl"] in ("pass", "na")), "Unexpected strict outcome")
    refs = [r for r in doc["evaluation_criteria"]["actions"] or [] if r["name"] in KINDS]
    require(len(refs) == record["refs"], "Reference count differs")
    owner = flow_diagnosis.owner(doc, db) if refs else None
    ledger = flow_diagnosis.ledger(file_at(folder, "retail.sqlite"), turns)
    return _trace(turns, ledger, refs, owner, row)


def _summary(rows):
    ids = {key: [] for key in FLAGS}
    buckets = {key: [] for key in PARTITION}
    for task, flags in sorted(rows.items()):
        for key in flags:
            ids[key].append(task)
        first = next((key for key in PARTITION if key in flags), None)
        require(first is not None, "Unclassified outcome")
        buckets[first].append(task)
    return dict(counts=dict(planned=len(rows), **{key: len(v) for key, v in ids.items()}),
                task_ids=ids, partition={key: len(v) for key, v in buckets.items()}, partition_ids=buckets)


def analyze(report, runs, data, batches=None):
    """Use the frozen focus set from the full paired report for every candidate."""
    names = batches if batches is not None else [k for k in report["summary"] if k.startswith("full8")]
    require(report["version"] == 1 and names and len(set(names)) == len(names)
            and all(re.fullmatch(r"full8[0-9]+", name) for name in names), "Expected full V8 batches")
    records = {r["task"]: r for r in report["cases"]}
    require(len(records) == len(report["cases"]) and set(records) == FULL
            and all(type(t) is int and type(r["focus"]) is bool for t, r in records.items()),
            "Expected one result for each task")
    focus = sorted(t for t, row in records.items() if row["focus"])
    require(len(focus) == 61 and focus == report["focus_ids"] and all(records[t]["refs"] for t in focus),
            "Different focus cohort")
    docs = read(data / "tasks.json")
    tasks = {int(t["id"]): t for t in docs}
    require(len(tasks) == len(docs) and set(tasks) == FULL, "Different task set")
    fingerprints, db = retail_outcomes._fingerprints(data), read(data / "db.json")
    results = {}
    for name in names:
        manifest = plan_audit._manifest(runs, name)
        digest = sha256(json.dumps(manifest["source"], sort_keys=True).encode()).hexdigest()
        require(set(manifest["tasks"]) == FULL and len(manifest["tasks"]) == len(FULL)
                and manifest["trials"] == 1 and manifest.get("v8") == "1"
                and manifest["profile"] == "plan-multi" and manifest["amount_format"] == "cents"
                and report["builds"][name]["source_sha256"] == digest
                and all(manifest["data"][k] in choices for k, choices in fingerprints.items()),
                "Unexpected run or data fingerprint")
        require(v7_compare._summary(report["cases"], name) == report["summary"][name],
                "Different report totals")
        rows = {t: _case(file_at(runs, name, str(t), "trial-1"), t, name, tasks[t], db, r)
                for t, r in records.items()}
        group = {t: rows[t] for t in focus}
        results[name] = dict(all=_summary(rows), focus=_summary(group),
                             focus_preview_failed=_summary({t: flags for t, flags in group.items()
                                                            if "preview_failed" in flags}))
    return dict(version=1, batches=results)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("reports/archive/plan-v8-full.json"))
    for key in ("runs", "data", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--batches", nargs="+", help="Defaults to all full8 batches in the report")
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if out.exists() or out.suffix.lower() != ".json" or any(
            out.is_relative_to(p.resolve()) for p in (args.runs, args.data)):
        parser.error("Choose a new JSON path outside the runs and data directories")
    try:
        result = analyze(read(args.report), args.runs.resolve(), args.data.resolve(), args.batches)
        with out.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(result, stream, indent=2, allow_nan=False)
            stream.write("\n")
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, sqlite3.Error):
        parser.error("Missing or inconsistent audit, batch, events, reference data or output")
    for name, data in result["batches"].items():
        print(name, "focus_preview_failed", data["focus_preview_failed"]["counts"]["planned"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
