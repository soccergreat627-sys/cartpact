"""Offline, task-paired audit of two baseline runs and up to three V7 builds."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import sqlite3

from . import flow_compare, flow_diagnosis, plan_audit, retail_outcomes, service_report
from .plan_audit import require
from .plan_challenge import KINDS, read
from .session import is_write_event


HISTORY = "plan-state-v61-outcomes.json"
CURRENT = "plan-v7-outcomes.json"
OUTPUT = "plan-v7-full.json"
TASK_COUNT = 114
FLAGS = ("state_v6", "sequence_v62", "v7")
EXPECTED = {"full53": "000", "full61": "100", "full72": "111", "full74": "111", "full76": "111"}
GROUPS = ("zero", "one", "multi")


def _plans(roots, tasks, fingerprints):
    """Reject changes in the common evaluation contract. Record separate spending caps."""
    require(len(tasks) == TASK_COUNT, "Expected the full Retail split")
    plans = {}
    settings = dict(model="glm-4-flashx-250414", profile="plan-multi", amount_format="cents",
                    dialogue_limit=24, parallel=5, trials=1, service_v2="1", tasks_v3="1",
                    guided_tools="1", flow_v4="1", compose_v5="1")
    for name, root in roots.items():
        m = plan_audit._manifest(root, name)
        require(len(m["tasks"]) == len(tasks) and set(m["tasks"]) == tasks.keys(), "Incomplete task plan")
        require(all(m.get(k) == v for k, v in settings.items()), "Incompatible settings")
        require(all(m.get(k, "0") == flag for k, flag in zip(FLAGS, EXPECTED[name], strict=True)),
                "Unexpected feature configuration")
        require(service_report.integer(m.get("token_cap")), "Invalid token cap")
        require(all(m["data"][k] in choices for k, choices in fingerprints.items()), "Different Retail data")
        if plans:
            other = next(iter(plans.values()))
            require(all(m[k] == other[k] for k in ("data", "transport", "tasks")), "Changed data, transport or order")
        require(all(m["source"] != other["source"] for other in plans.values()), "Duplicated build")
        plans[name] = m
    return plans


def _operations(turns, ledger, refs, owner):
    """Match persisted writes. Keep unapproved or misbound writes in the denominator."""
    users, actions, decisions = ledger
    approved, committed = set(), set()
    approvals = missing = unapproved = wrong_owner = 0
    eligible = []
    for turn in turns:
        votes = decisions.get(turn["turn"], {})
        yes = {op for op, d in votes.items() if d["approved"] == 1 and
               d["source"] == "classifier" and d["category"] == "unconditional_approve"}
        approved.update(yes)
        approvals += len(yes)
        writes, events = set(), []
        for event in turn["store_events"]:
            if is_write_event(event["event_type"]):
                op = event["op_id"]
                writes.add(op)
                unapproved += op not in yes
                # Canonicalization drops the profile user_id. Check that binding separately.
                if refs and (users[event["event_id"]] != owner or
                             json.loads(actions[op]["args_json"]).get("user_id", owner) != owner):
                    wrong_owner += 1
                    continue
            events.append(event)
        committed.update(writes)
        missing += len(yes - writes)
        eligible.append(dict(turn, store_events=events))
    detail = flow_compare.trace(eligible, ledger, refs)
    written = detail["written"] + wrong_owner
    matched = detail["matched"]
    safety = plan_audit.monitor(turns)
    require(written == safety["writes"] and 0 <= matched <= min(written, len(refs)), "Trace count mismatch")
    return dict(written=written, matched=matched, unmatched=written - matched,
                approvals=approvals, approved_without_commit=missing,
                approved_never_committed=len(approved - committed),
                no_preview=bool(refs) and safety["prepared"] == 0,
                no_display=bool(refs) and safety["displayed"] == 0,
                flagged_writes=safety["flagged_writes"], wrong_owner_writes=wrong_owner,
                writes_without_approval=unapproved)


def _case(folder, row, refs, owner):
    raw = read(service_report.file_at(folder, "result.json"))
    source = service_report.file_at(folder, "events.jsonl")
    turns = []
    if source.exists():
        with source.open(encoding="utf-8-sig") as stream:
            for line in stream:
                if line.strip():
                    turn = json.loads(line)
                    if turn.get("type", "turn") == "turn":
                        turns.append(turn)
    require(len(turns) == row["turns"] == raw["turns"], "Missing turns")
    ledger = flow_diagnosis.ledger(service_report.file_at(folder, "retail.sqlite"), turns)
    ops = _operations(turns, ledger, refs, owner)
    require(ops["written"] == raw["safety"]["writes"], "Ledger disagrees with result")
    usage = plan_audit._tokens(raw, row["usage"])
    public = {k: row[k] for k in ("success", "valid", "aborted", "reference_error", "db", "nl", "stop", "turns")}
    return dict(**public, **ops, **usage, tool_errors=sum(row["errors"].values()),
                reported_unconfirmed=len(raw["safety"]["unconfirmed_writes"]),
                reported_duplicate_operations=len(raw["safety"]["duplicate_writes"]))


SUMS = ("success", "valid", "aborted", "tool_errors", "turns", "input_tokens", "output_tokens", "tokens",
        "requests", "service_tokens", "service_input_tokens", "service_output_tokens", "service_requests",
        "matched", "written", "unmatched", "approvals", "approved_without_commit", "approved_never_committed",
        "no_preview", "no_display", "flagged_writes", "reported_unconfirmed", "reported_duplicate_operations",
        "wrong_owner_writes", "writes_without_approval")


def _summary(cases, name):
    rows = [c[name] for c in cases]
    total = {k: sum(r[k] for r in rows) for k in SUMS}
    n = len(rows)
    return dict(**total, planned=n, failed=n-total["success"], invalid=n-total["valid"],
                success_per_planned=total["success"]/n if n else None,
                reference_errors=sum(r["reference_error"] for r in rows),
                db_matches=sum(r["db"] == "pass" for r in rows),
                terminations=dict(Counter(r["stop"] for r in rows)),
                reference_operations=sum(c["refs"] for c in cases),
                all_matched=sum(c["refs"] > 0 and c[name]["matched"] == c["refs"] for c in cases),
                two_matched=sum(r["matched"] >= 2 for r in rows),
                unmatched_tasks=sum(r["unmatched"] > 0 for r in rows),
                approved_without_commit_tasks=sum(r["approved_without_commit"] > 0 for r in rows),
                flagged_tasks=sum(bool(r["flagged_writes"] or r["reported_unconfirmed"] or
                                       r["reported_duplicate_operations"]) for r in rows))


def _block(cases, names):
    pairs = {}
    for left, right in combinations(names, 2):
        gains, losses = [], []
        both = 0
        for case in cases:
            a, b = case[left]["success"], case[right]["success"]
            if a != b:
                (gains if b else losses).append(case["task"])
            elif a:
                both += 1
        pairs[f"{left}_vs_{right}"] = dict(
            planned=len(cases), gains=len(gains), losses=len(losses), both_pass=both,
            both_fail=len(cases)-both-len(gains)-len(losses), gain_ids=gains, loss_ids=losses,
            p=plan_audit.mcnemar_exact(len(gains), len(losses)))
    return dict(summary={name: _summary(cases, name) for name in names}, paired=pairs)


def _check_totals(summary, audited):
    for key in ("planned", "success", "failed", "valid", "invalid", "aborted", "reference_errors",
                "terminations", "tool_errors"):
        require(summary[key] == audited[key], "Different result totals")
    require(all(summary[k] == v for k, v in audited["usage"].items()), "Different usage totals")
    safety = audited["authorization"]
    require(summary["written"] == safety["writes"] and summary["flagged_tasks"] == len(safety["flagged_tasks"])
            and all(summary[k] == safety[k] for k in ("flagged_writes", "reported_unconfirmed",
                                                    "reported_duplicate_operations")), "Different safety totals")


def _compare(roots, audits, data):
    raw_tasks = read(data / "tasks.json")
    tasks = {int(t["id"]): t for t in raw_tasks}
    require(len(tasks) == len(raw_tasks), "Duplicate task IDs")
    plans = _plans(roots, tasks, retail_outcomes._fingerprints(data))
    db = read(data / "db.json")
    cases = {}
    references = {}
    for task_id, task in sorted(tasks.items()):
        actions = task["evaluation_criteria"]["actions"] or []
        require(all(a["name"] in KINDS or not a["name"].startswith(("modify_", "cancel_", "return_", "exchange_"))
                    for a in actions), "Unclassified write")
        refs = [a for a in actions if a["name"] in KINDS]
        references[task_id] = (refs, flow_diagnosis.owner(task, db) if refs else None)
        cases[task_id] = dict(task=task_id, refs=len(refs), group=GROUPS[min(2, len(refs))])
    audited, builds, target_sizes = {}, {}, {}
    for name, root in roots.items():
        m = plans[name]
        audited[name], rows, checks = plan_audit.analyze(root, name, m, audits[name])
        require(rows.keys() == {(t, 1) for t in tasks}, "Unpaired trials")
        for (task, trial), row in rows.items():
            case = cases[task]
            entry = checks[task, trial]
            require(case.setdefault("reference_error", entry["reference_error"]) is row["reference_error"],
                    "Inconsistent reference errors")
            if entry["status"] == "ok":
                size = entry["entities"]["target_entities"]
                require(target_sizes.setdefault(task, size) == size, "Reference entity count changed")
            folder = service_report.file_at(root, name, str(task), f"trial-{trial}")
            case[name] = _case(folder, row, *references[task])
        builds[name] = dict(source_sha256=sha256(json.dumps(m["source"], sort_keys=True).encode()).hexdigest(),
                            token_cap=m["token_cap"], **{k: m.get(k, "0") for k in FLAGS})
    items = list(cases.values())
    report = _block(items, roots)
    for name in roots:
        _check_totals(report["summary"][name], audited[name])
    groups = {g: _block([c for c in items if c["group"] == g], roots) for g in GROUPS}
    return dict(version=1, **report, groups=groups, builds=builds, cases=items, notes=[
        "按官方任务号配对，每题一次。保留中止、无效会话及参考异常。分组按参考写操作数 0、1、至少 2。",
        "成功沿用原始严格判分。p 是双侧精确 McNemar 检验，未做多重比较校正。",
        "matched 按动作种类、规范化参数、账户和出现次数匹配。unmatched 含可行的其他操作路径。",
        "all_matched 仅统计至少一笔参考写入且全部匹配的题，允许额外写入。two_matched 至少匹配两笔。",
        "approved_without_commit 按每轮无条件批准但同轮未执行的操作计。approved_never_committed 按整场去重。",
        "no_preview 和 no_display 仅计需写且全程未准备或未展示的题。flagged_writes 来自原有顺序及范围审计。",
        "tokens 含全部输入和输出。service_tokens 不含模拟用户和裁判。"])


def compare(history, runs, data, reports, *, include_74=False, include_76=False):
    baseline, current = (read(reports / path) for path in (HISTORY, CURRENT))
    require(baseline["version"] == current["version"] == 1, "Expected v1 outcome audits")
    candidates = ("full72", "full74") if include_74 else ("full72",)
    if include_76:
        candidates += ("full76",)
    roots = {"full53": history, "full61": history, **dict.fromkeys(candidates, runs)}
    require(set(candidates) <= current["batches"].keys(), "Missing V7 outcome audit")
    audits = {name: (current if name in candidates else baseline)["batches"][name] for name in roots}
    return _compare(roots, audits, data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("history", "runs", "data", "reports"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--include-74", action="store_true",
                        help="Include full74 alongside full72 from the same V7 outcome audit")
    parser.add_argument("--include-76",action="store_true",help="Include the V7.6 identity revision")
    args = parser.parse_args(argv)
    paths = {k: p.resolve() for k, p in vars(args).items() if isinstance(p, Path)}
    out = paths["reports"] / OUTPUT
    try:
        result = compare(**paths, include_74=args.include_74,include_76=args.include_76)
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    except (ValueError, AttributeError, TypeError, KeyError, OSError, sqlite3.Error):
        parser.error("Missing, inconsistent or incompatible full run, event ledger or outcome audit")
    with out.open("x", encoding="utf8", newline="\n") as f:
        f.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
