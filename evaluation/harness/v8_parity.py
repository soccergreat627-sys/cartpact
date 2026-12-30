"""Read-only diagnostics for completed V8 retail runs (no grader or API calls).

"partition" is exclusive and sums to planned. "counts" and "task_ids" are
overlapping flags. Only_subcent is a DB diagnostic: cents must reproduce
the recorded prediction, native arithmetic must reproduce the reference
and every difference must be an amount below one cent with equal rounded
cents. Only_subcent_eligible additionally requires a valid USER_STOP and
a passing or inapplicable NL criterion. Neither category changes success.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sqlite3

from . import plan_audit, retail_outcomes, state_compare
from .plan_audit import require
from .plan_challenge import read
from .service_report import file_at, grade, integer
from .session import classify

FULL = set(range(114))
FLAGS = (
    "completed", "missing", "success", "failed", "valid", "invalid", "aborted",
    "reference_errors", "reference_success", "reference_failed",
    "db_match", "db_mismatch", "no_db_verdict", "db_match_failed",
    "db_match_nl_failed", "db_match_invalid", "db_match_aborted",
    "only_subcent", "only_subcent_eligible", "only_subcent_blocked",
    "mismatch_no_writes", "mismatch_other", "replay_unverified",
)
PARTITION = (
    "missing", "success", "reference_failed", "no_db_verdict",
    "db_match_invalid", "db_match_aborted", "db_match_nl_failed",
    "only_subcent_eligible", "only_subcent_blocked", "mismatch_no_writes",
    "mismatch_other", "replay_unverified",
)


def _check(raw, judge, task):
    require(str(raw["task_id"]) == str(task) and integer(raw["trial"]) == 1
            and raw["suite"] == "tau-base" and raw["profile"] == "plan-multi",
            "Unexpected trial identity")
    db, nl = grade(raw, "db"), grade(raw, "nl")
    verdict = raw.get("db_status") in {"OK", "INVALID_REFERENCE"}
    require(verdict == (db != "unknown"), "Inconsistent DB status")
    if verdict:
        record = judge["db"]
        reference = raw["db_status"] == "INVALID_REFERENCE"
        require(str(record["task_id"]) == str(task) and record["status"] == raw["db_status"]
                and record["db_match"] is (db == "pass")
                and record["official_reward"]["reward"] == raw["db_reward"]
                and bool(record.get("gold_errors")) == bool(raw.get("reference_errors")) == reference,
                "DB result disagrees with judge")
        for key in ("predicted_hash", "gold_hash"):
            require(re.fullmatch("[a-f0-9]{64}", record[key]), "Invalid database digest")
        require(record["predicted_hash"] == record["snapshot_hash"]
                and (record["predicted_hash"] == record["gold_hash"]) == record["db_match"],
                "DB hashes disagree with judge")
    if nl != "unknown":
        require(judge["nl"]["status"] == raw["nl_status"] and (
                (nl == "na" and raw["nl_reward"] == 1) or
                (raw["nl_status"] == "OK" and raw["nl_reward"] == judge["nl"]["reward"])),
                "NL result disagrees with judge")
    reward = (raw["db_reward"] * raw["nl_reward"]
              if verdict and nl != "unknown" else None)
    valid, success = classify(raw["termination"], reward, raw.get("eval_error"))
    require(raw["reward"] == reward and raw["valid"] is valid and raw["success"] is success,
            "Mismatched strict result")


def _replay(folder, seed, written):
    for name in ("events.jsonl", "retail.sqlite", "retail.sqlite-wal"):
        file_at(folder, name)
    try:
        label = state_compare.replay_amounts(folder, seed)
    except (OSError, ValueError, AttributeError, TypeError, KeyError, IndexError, sqlite3.Error):
        # Bad traces are not evidence of either a business defect or a rounding error.
        return "replay_unverified"
    if written == 0:
        return "mismatch_no_writes" if label == "no_writes" else "replay_unverified"
    if label == "only_subcent":
        return "only_subcent"
    if label in {"both_mismatch", "other_difference"}:
        return "mismatch_other"
    return "replay_unverified"


def _case(folder, task, seed, partial):
    path = file_at(folder, "result.json")
    if not path.is_file():
        require(partial, "Incomplete trial set")
        return {"missing"}
    raw = read(path)
    judge_path = file_at(folder, "judge.json")
    _check(raw, read(judge_path) if judge_path.is_file() else {}, task)
    db, nl = grade(raw, "db"), grade(raw, "nl")
    aborted = raw["termination"] != "USER_STOP"
    fields = {"completed", "success" if raw["success"] else "failed",
              "valid" if raw["valid"] else "invalid",
              {"pass": "db_match", "fail": "db_mismatch", "unknown": "no_db_verdict"}[db]}
    if aborted:
        fields.add("aborted")
    if raw.get("reference_errors") or raw.get("db_status") == "INVALID_REFERENCE":
        fields.update(("reference_errors", "reference_success" if raw["success"] else "reference_failed"))
    if db == "pass" and not raw["success"]:
        fields.add("db_match_failed")
        if nl == "fail":
            fields.add("db_match_nl_failed")
        if not raw["valid"]:
            fields.add("db_match_invalid")
        if aborted:
            fields.add("db_match_aborted")
    if db == "fail" and "reference_errors" not in fields:
        writes = integer(raw["safety"]["writes"])
        require(writes is not None, "Invalid write count")
        reason = _replay(folder, seed, writes)
        fields.add(reason)
        if reason == "only_subcent":
            eligible = raw["valid"] and not aborted and nl in {"pass", "na"}
            fields.add("only_subcent_eligible" if eligible else "only_subcent_blocked")
    return fields


def _summary(rows):
    ids = {key: [] for key in FLAGS}
    partition = {key: [] for key in PARTITION}
    for task, flags in sorted(rows.items()):
        for key in flags:
            ids[key].append(task)
        # A reference error is a flag on either outcome. A strict success
        # stays a success. On failures the first applicable reason wins.
        first = next((key for key in PARTITION if key in flags), None)
        require(first, "Unclassified trial")
        partition[first].append(task)
    return dict(counts=dict(planned=len(rows), **{k: len(v) for k, v in ids.items()}),
                task_ids=ids, partition={k: len(v) for k, v in partition.items()},
                partition_ids=partition)


def parity(runs, data, batches, *, partial=False):
    require(batches and len(set(batches)) == len(batches), "Missing or duplicate batches")
    fingerprints = retail_outcomes._fingerprints(data)
    seed = (data / "db.json").read_bytes()
    result = {}
    for name in batches:
        require(re.fullmatch(r"(?:full|pilot)8[0-9]{1,3}", name), "Invalid V8 batch")
        manifest = plan_audit._manifest(runs, name)
        tasks = manifest["tasks"]
        require(len(tasks) == len(set(tasks)) and set(tasks) <= FULL
                and (partial or set(tasks) == FULL), "Expected a complete 114-task plan")
        require(manifest["trials"] == 1 and manifest.get("v8") == "1"
                and manifest["profile"] == "plan-multi" and manifest["amount_format"] == "cents",
                "Expected one cents-mode V8 trial")
        require(all(manifest["data"][k] in values for k, values in fingerprints.items()),
                "Run and supplied retail data differ")
        rows = {task: _case(file_at(runs, name, str(task), "trial-1"), task, seed, partial)
                for task in tasks}
        result[name] = _summary(rows)
    return dict(version=1, partial=partial, batches=result)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("runs", "data", "out"):
        parser.add_argument("--" + arg, required=True, type=Path)
    parser.add_argument("--batches", nargs="+", metavar="BATCH")
    parser.add_argument("--partial", nargs="*", metavar="BATCH",
                        help="Development only. Permit subset plans and explicitly mark missing trials.")
    args = parser.parse_args(argv)
    if args.partial and args.batches:
        parser.error("Supply batch names once")
    try:
        report = parity(args.runs.resolve(), args.data.resolve(), args.batches or args.partial,
                        partial=args.partial is not None)
        out = args.out.resolve()
        require(out.suffix == ".json" and not any(out.is_relative_to(p.resolve())
                for p in (args.runs, args.data)), "Select a separate JSON output")
        with out.open("x", encoding="utf-8", newline="\n") as f:
            json.dump(report, f, indent=2, allow_nan=False)
            f.write("\n")
    except (ValueError, KeyError, OSError, TypeError, AttributeError, sqlite3.Error):
        parser.error("Invalid batch, inconsistent scores, incomplete inputs or unavailable output")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
