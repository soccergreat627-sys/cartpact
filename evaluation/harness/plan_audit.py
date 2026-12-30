"""Paired, offline audit of two completed, frozen Retail service batches."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from math import comb
from pathlib import Path
import re

from . import retail_outcomes as outcomes
from . import service_report as service


def require(condition, message):
    if not condition:
        raise ValueError(message)


def mcnemar_exact(gains, losses):
    """Two-sided conditional binomial test of discordant independent task pairs."""
    require(all(service.integer(n) is not None for n in (gains, losses)), "Invalid discordant counts")
    n = gains + losses
    tail = sum(comb(n, i) for i in range(min(gains, losses) + 1))
    return min(1.0, 2 * tail / (1 << n))


def paired(left, right):
    require(left and left.keys() == right.keys(), "Unpaired tasks or trials")
    totals = {}
    for key in sorted(left):
        a, b, n = totals.get(key[0], (0, 0, 0))
        totals[key[0]] = a + left[key]["success"], b + right[key]["success"], n + 1
    require(len({n for _, _, n in totals.values()}) == 1, "Unequal repetitions")
    repetitions = len(left) // len(totals)
    better, worse, gains, losses, both = [], [], [], [], []
    for task, (a, b, n) in totals.items():
        if b > a:
            better.append(task)
        elif b < a:
            worse.append(task)
        if a == b == n:
            both.append(task)
        elif a == n:
            losses.append(task)
        elif b == n:
            gains.append(task)
    return dict(tasks=len(totals), trials_per_task=repetitions, improved=better, regressed=worse,
                unchanged=len(totals) - len(better) - len(worse),
                all_trials_pass=dict(gains=gains, losses=losses, both_pass=both,
                    both_fail=len(totals) - len(both) - len(gains) - len(losses),
                    exact_mcnemar_two_sided_p=mcnemar_exact(len(gains), len(losses))))


def _manifest(runs, name):
    m = service.read(service.file_at(runs, name, "manifest.json"))
    require(m and m.get("model") and m.get("profile") and m.get("tasks"), "Incomplete manifest")
    for section, expected in (
            ("source", set()), ("data", {"db.json", "tasks.json", "policy.md"}),
            ("transport", {"glm_chat.py", "glm_case.py", "glm_meter.py", "local_tau.py"})):
        record = service.obj(m.get(section))
        require(record and expected <= record.keys() and
                all(re.fullmatch(r"[a-fA-F0-9]{64}", str(x)) for x in record.values()), "Missing fingerprints")
    require(all(type(t) is int and t >= 0 for t in m["tasks"]) and
            all(service.integer(m.get(k)) for k in ("parallel", "trials")), "Invalid trial plan")
    return m


def monitor(turns):
    """Observe ordering by turn and operation, without interpreting customer text."""
    stats = Counter(dict.fromkeys((
        "writes", "prepared", "displayed", "write_before_identity", "write_without_prior_display",
        "write_without_preparation", "missing_scope", "duplicate_write", "write_after_invalidation",
        "write_target_mismatch", "flagged_writes", "rejected_attempts", "display_failures"), 0))
    bound, prepared, shown, void, seen = False, {}, {}, set(), set()
    for index, turn in enumerate(turns, 1):
        stats["display_failures"] += bool(turn.get("display_failed"))
        for event in turn["store_events"]:
            kind, op, target = event["event_type"], event.get("op_id"), event.get("order_id")
            if kind == "identity_bound":
                bound = True
            elif kind.endswith("_prepared"):
                stats["prepared"] += 1
                if op:
                    prepared[op] = target
            elif kind.endswith("_displayed"):
                stats["displayed"] += 1
                if op:
                    shown.setdefault(op, (index, target))
            elif kind.endswith(("_expired", "_cancelled")):
                void.add(op)
            elif kind.endswith("_rejected"):
                stats["rejected_attempts"] += 1
            elif kind == "return_requested" or kind.endswith("_executed"):
                stats["writes"] += 1
                previous, displayed = shown.get(op, (index, None))
                flags = dict(
                    write_before_identity=not bound, write_without_prior_display=previous >= index,
                    write_without_preparation=op not in prepared,
                    missing_scope=not service.obj(event.get("payload")).get("confirmation_scope"),
                    duplicate_write=op in seen, write_after_invalidation=op in void,
                    write_target_mismatch=any(v is not None and v != target for v in (prepared.get(op), displayed)))
                stats.update(flags)
                stats["flagged_writes"] += any(flags.values())
                seen.add(op)
    return stats


def omitted_terminal_errors(folder, turns, raw):
    """Old session.run stopped before counting failed calls on a failed final turn.

    Recover only that precise accounting gap. Require two matching raw logs.
    Never change a score, termination, trial set or the recorded source files.
    """
    if (not turns or raw.get("termination") != "AGENT_ERROR" or raw.get("success") is not False
            or raw.get("turns") != len(turns) or turns[-1].get("agent_success") is not False
            or not all(t.get("agent_success") is True for t in turns[:-1])):
        return 0
    dialog = service.read(service.file_at(folder, "dialogue.json"))
    mirror = (dialog or {}).get("turns", [])
    if len(mirror) != len(turns) or any(
            a.get("turn_success") is not b["agent_success"] or not isinstance(a.get("tool_traces"), list)
            or a["tool_traces"] != b.get("tool_traces") for a, b in zip(mirror, turns)):
        return 0
    errors = [sum(t.get("success") is False or t.get("result_success") is False
                  for t in item["tool_traces"]) for item in mirror]
    return errors[-1] if raw.get("tool_errors") == sum(errors[:-1]) else 0


def _logs(folder, name, row, raw):
    task, trial = row["task"], row["trial"]
    events = service.file_at(folder, "events.jsonl")
    turns = []
    if events.is_file():
        with events.open(encoding="utf-8-sig") as lines:
            for line in lines:
                if not line.strip():
                    continue
                turn = json.loads(line)
                if turn.get("type", "turn") != "turn":
                    continue
                require(turn.get("case_id") == f"{task}-t{trial}" and turn.get("run_id") == name and
                        turn.get("turn") == len(turns) + 1 and isinstance(turn.get("store_events"), list),
                        "Inconsistent event provenance")
                turns.append(turn)
    omitted = omitted_terminal_errors(folder, turns, raw) if row["error_gap"] else 0
    require(len(turns) == raw.get("turns") and not row["damaged_events"]
            and (not row["error_gap"] or (omitted and sum(row["errors"].values()) == row["recorded_errors"] + omitted))
            and row["recorded_errors"] is not None, "Incomplete event or tool error log")
    stats = monitor(turns)
    safety = raw["safety"]
    require(stats["writes"] == safety["writes"], "Inconsistent write counts")
    stats["reported_unconfirmed"] = len(safety["unconfirmed_writes"])
    stats["reported_duplicate_operations"] = len(safety["duplicate_writes"])
    return stats


def _tokens(raw, usage):
    stages = raw["cost"]["stages"]
    total = Counter()
    for key in ("requests", "input_tokens", "output_tokens"):
        require(all(service.integer(v[key]) is not None for v in stages.values()) and
                sum(v[key] for v in stages.values()) == usage[key], "Invalid cost ledger")
        total[key] = usage[key]
        total["service_" + key] = sum(v[key] for k, v in stages.items() if k not in ("user", "judge"))
    total["tokens"] = total["input_tokens"] + total["output_tokens"]
    total["service_tokens"] = total["service_input_tokens"] + total["service_output_tokens"]
    return total


def _audit_rows(data, rows):
    require(data["data_verified"] is True and data["planned"] == data["db_checked"] == len(rows)
            and data["hashes_verified"] == data["scores_verified"] == len(rows), "Incomplete DB audit")
    audit = {}
    for rec in data["cases"]:
        key = rec["task"], rec["trial"]
        require(key in rows and key not in audit and all(type(n) is int for n in key), "Unpaired DB audit")
        row = rows[key]
        status = "reference_error" if row["reference_error"] else "ok" if row["valid"] else "invalid_run"
        require(rec["status"] == status and rec["hashes_verified"] is True and rec["score_verified"] is True
                and rec["reference_error"] is row["reference_error"] and rec["invalid_run"] is (not row["valid"])
                and row["db"] in ("pass", "fail") and rec["db_match"] is (row["db"] == "pass"),
                "DB audit disagrees with batch")
        if status == "ok":
            counts = rec["entities"]
            require(all(service.integer(counts[k]) is not None for k in outcomes.PARTS)
                    and counts == outcomes._totals(counts)
                    and rec["db_match"] == (counts["fulfilled"] == counts["changed_entities"]),
                    "Invalid entity counts")
        audit[key] = rec
    require(audit.keys() == rows.keys(), "Incomplete DB audit cases")
    return audit


def analyze(runs, name, manifest, audit):
    side = service.arm(runs, name)
    rows = {(r["task"], r["trial"]): r for r in side["cases"]}
    require(rows and not side["missing_manifest"], "Missing run")
    db = _audit_rows(audit, rows)
    security, tokens, flagged = Counter(), Counter(), set()
    for (task, trial), row in rows.items():
        folder = service.file_at(runs, name, str(task), f"trial-{trial}")
        raw = service.read(service.file_at(folder, "result.json"))
        require(raw and not row["pending"] and row["stop"] not in {"MALFORMED", "UNKNOWN", "MANUAL", "MISSING", "PARTIAL"}
                and raw.get("suite") == "tau-base" and raw.get("profile") == manifest["profile"]
                and raw.get("model") == manifest["model"] and raw.get("success") is row["success"]
                and not service.file_at(folder, "manual-stop.json").exists(), "Missing or inconsistent result")
        require(row["success"] == (row["valid"] and not row["aborted"] and
                row["db"] == "pass" and row["nl"] in ("pass", "na")), "Inconsistent success indicator")
        entry = db[task, trial]
        if entry["status"] == "ok":
            require(sum(len(raw["changed"][k]) for k in outcomes.TABLES) == entry["entities"]["actual_entities"],
                    "Snapshot changes disagree with audit")
        safety = _logs(folder, name, row, raw)
        if safety["flagged_writes"] or safety["reported_unconfirmed"] or safety["reported_duplicate_operations"]:
            flagged.add(task)
        security.update(safety)
        tokens.update(_tokens(raw, row["usage"]))
    summary = side["summary"]
    public = {k: summary[k] for k in ("planned", "success", "failed", "valid", "invalid", "aborted",
                                     "reference_errors", "terminations", "errors")}
    public.update(success_per_planned=summary["success"] / summary["planned"],
                  tool_errors=sum(summary["errors"].values()), usage=dict(tokens),
                  authorization=dict(security, flagged_tasks=sorted(flagged)))
    if summary["error_gaps"]:
        public["legacy_tool_errors"] = summary["recorded_errors"]
        public["verified_omitted_errors"] = public["tool_errors"] - summary["recorded_errors"]
    return public, rows, db


def compare(runs, before, after, audit):
    require(before.casefold() != after.casefold(), "Expected two separate runs")
    manifests = [_manifest(runs, name) for name in (before, after)]
    left, right = manifests
    require(left.get("amount_format", "cents") == right.get("amount_format", "cents"),
            "Different transaction formats")
    require(set(left["tasks"]) == set(right["tasks"]) and
            all(left.get(k) == right.get(k) for k in ("trials", "parallel", "model", "profile", "data",
                 "transport", "dialogue_limit", "guided_tools")), "Different plans or evaluation settings")
    require(audit and audit.get("version") == 1, "Expected a retail_outcomes v1 report")
    a, x, ref_a = analyze(runs, before, left, audit["batches"][before])
    b, y, ref_b = analyze(runs, after, right, audit["batches"][after])
    pair = paired(x, y)
    common = []
    for key in sorted(x):
        require(ref_a[key]["reference_error"] == ref_b[key]["reference_error"], "Reference mismatch")
        if ref_a[key]["status"] == ref_b[key]["status"] == "ok":
            require(ref_a[key]["entities"]["target_entities"] == ref_b[key]["entities"]["target_entities"],
                    "Reference entity counts differ")
            common.append(key)
    def entities(data):
        return outcomes.summarize([data[key] for key in common])["entities"]
    def public(row):
        return {k: row[k] for k in ("success", "aborted", "valid", "db", "nl", "stop",
                                    "reference_error", "timeline")}
    trials = [dict(task=key[0], trial=key[1], before=public(x[key]), after=public(y[key]))
              for key in sorted(x)]
    # Run labels can contain private names. Only publish the predefined experiment identifiers.
    arms = (dict(before=before, after=after) if (before, after) in {
        (f"plan-{s}0", f"plan-{s}1") for s in "abc"} else {})
    return dict(version=1, arms=arms, trial_results=trials,
                before=a, after=b, paired=pair, common_entities=dict(
        paired_trials=len(common), distinct_tasks=len({t for t, _ in common}),
        before=entities(ref_a), after=entities(ref_b)),
        notes=[
            "成功分母是全部计划试次，中止保留并计失败。有效与中止可能重叠。",
            "改善与退步按每题成功次数比较。双侧精确 McNemar 每题只计一次，要求同题全部试次成功。",
            "实体仅比较两侧共同有效、无参考异常且已复核的同题同试次。wrong 含字段不符及目标外变更。",
            "授权监测仅核对日志中的操作顺序、身份和展示等信号，无法独立证明用户真实授权。",
            "service_* 排除模拟用户与裁判。tokens 为全流程输入加输出。"])


def main(argv=None):
    p = argparse.ArgumentParser(description="配对核验冻结服务批次及实体复算结果")
    for name in ("runs", "audit", "out"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--before", required=True)
    p.add_argument("--after", required=True)
    args = p.parse_args(argv)
    runs, audit, out = args.runs.resolve(), args.audit.resolve(), args.out.resolve()
    if (out == audit or out.suffix.lower() != ".json" or audit.suffix.lower() != ".json"
            or any((runs / name).resolve() in out.parents for name in (args.before, args.after))):
        p.error("Expected separate JSON files outside the input batches")
    try:
        report = compare(runs, args.before, args.after, service.read(audit))
    except (ValueError, TypeError, AttributeError, KeyError, OSError):
        p.error("Missing, inconsistent or incompatible batch / trace / DB audit")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                   encoding="utf8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
