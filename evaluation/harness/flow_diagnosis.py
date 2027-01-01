"""Read-only postmortem of historical plan trajectories. No calls to the service or scorer.

Run as python -B -m evaluation.harness.flow_diagnosis --runs ... --data ...
The only experimental variable is ORDERWEAVE_FLOW_V4 inside select_commits.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata
from unittest.mock import patch

from agents import retail_execution_scope as scope
from evaluation.harness.dialogue_diagnosis import LOOKUPS, owner, read
from evaluation.harness.session import is_write_event
from mcp_tools.retail_domain import WRITE_KINDS

GROUPS = ("plan-a1", "plan-b1", "plan-c1")
STAGES = ("target_bound", "preview", "displayed", "classifier_approved", "committed", "passed")
FLAG = "ORDERWEAVE_FLOW_V4"
PAYMENT_ERRORS = {
    "Payment method not found": "payment_not_found",
    "Payment method should be the original payment method": "payment_original_required",
    "The new payment method should be different from the current one": "payment_unchanged",
}


def ledger(path, turns):
    """Recover immutable preview text, not the final cancellation/consumption state."""
    wal = path.with_name(path.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("Uncheckpointed WAL; cannot read as an immutable database")
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        events = list(conn.execute("SELECT event_id,event_type,op_id,order_id,retail_user_id "
                                   "FROM retail_events ORDER BY event_id"))
        actions = {p["op_id"]: dict(p) for p in conn.execute(
            "SELECT op_id,kind,display_text,args_json,displayed_turn FROM pending_actions")}
        decisions = defaultdict(dict)
        for d in conn.execute("SELECT turn,op_id,approved,category,source FROM confirmation_decisions"):
            t, op = d["turn"], d["op_id"]
            if not 1 <= t <= len(turns) or op in decisions[t]:
                raise ValueError("Invalid classifier decision index")
            decisions[t][op] = dict(d)
    trace = [e for r in turns for e in r["store_events"]]
    keys = ("event_id", "event_type", "op_id", "order_id")
    if len(events) != len(trace) or any(db[k] != e[k] for db, e in zip(events, trace) for k in keys):
        raise ValueError("Database and trace event mismatch")
    return {e["event_id"]: e["retail_user_id"] for e in events}, actions, decisions


def displayed_rows(turn, actions):
    """The next turn starts from prior pending_after. pending_before may already omit rejections."""
    displayed = []
    for p in turn["pending_after"]:
        if p["status"] != "displayed":
            continue
        record = actions[p["op_id"]]
        if (p["args"] != json.loads(record["args_json"]) or p["kind"] != record["kind"]
                or p["displayed_turn"] != record["displayed_turn"]
                or not 1 <= p["displayed_turn"] <= turn["turn"] or not record["display_text"]):
            raise ValueError("Mismatched pending snapshot")
        if (p["displayed_turn"] == turn["turn"]
                and record["display_text"] not in turn["assistant_message"]):
            raise ValueError("Recorded preview missing from displayed reply")
        displayed.append(dict(p, display_text=record["display_text"]))
    return displayed


def selected(message, previous, displayed, decisions, enabled):
    # This CLI runs in a dedicated process. Restore the caller's flag even on failure.
    with patch.dict(os.environ, {FLAG: "1" if enabled else "0"}):
        return set(scope.select_commits(message, previous, displayed, decisions))


def questions(message):
    """Exact question repeats across different turns. Never export these strings."""
    text = unicodedata.normalize("NFKC", message).casefold()
    return {" ".join(q.split()) for q in re.split(r"(?<=[.!?])\s+|\n", text)
            if q.strip().endswith("?") and re.search(r"[a-z]", q)}


def signals(turn, seen_questions, seen_errors):
    c = Counter()
    plan = (turn.get("context") or {}).get("plan_update") or {}
    c["quote_not_in_message"] = (plan.get("rejected") or []).count("quote_not_in_message")
    guard = turn.get("response_guard") or {}
    c["accepted_without_execution"] = (guard.get("findings") or []).count("accepted_without_execution")
    current = questions(turn["assistant_message"])
    repeated = current & seen_questions
    c["repeated_question"] = len(repeated)
    c["repeated_question_with_order"] = sum(bool(re.search(r"\bw\d{4,12}\b", q)) for q in repeated)
    seen_questions.update(current)
    errors = set()
    for t in turn["tool_traces"]:
        c["tool_traces"] += 1
        write_tool = t["tool_name"] in WRITE_KINDS
        c["write_tool_traces"] += int(write_tool)
        if t.get("success") is not False and t.get("result_success") is not False:
            continue
        c["tool_errors"] += 1
        c["write_tool_errors"] += int(write_tool)
        if t.get("blocked_by_guard"):
            c["guard_blocked"] += 1
            c["write_guard_blocked"] += int(write_tool)
        elif t.get("not_executed"):
            c["other_not_executed"] += 1
        elif t.get("success") is True and t.get("result_success") is False:
            c["tool_result_failed"] += 1
            if write_tool:
                c["write_result_failed"] += 1
                result = t.get("result")
                label = PAYMENT_ERRORS.get(str(result.get("error"))) if isinstance(result, dict) else None
                if label:
                    c["write_payment_error"] += 1
                    c[label] += 1
        else:
            c["other_tool_error"] += 1
        if isinstance(t.get("input"), dict):
            errors.add((t["tool_name"], json.dumps(t["input"], sort_keys=True)))
    c["repeated_failed_call"] = len(errors & seen_errors)
    seen_errors.update(errors)
    return c


def replay(turn, previous, displayed, decisions, committed):
    """Pair selector results on identical recorded inputs. No synthetic future state."""
    c = Counter()
    if set(decisions) != {p["op_id"] for p in displayed}:
        raise ValueError("Decision coverage disagrees with prior displayed operations")
    approved = {op for op, d in decisions.items() if d["turn"] == turn["turn"]
                and d["approved"] == 1 and d["source"] == "classifier"
                and d["category"] == "unconditional_approve"}
    if not committed <= approved:
        raise ValueError("Commit without matching same-turn classifier approval")
    if decisions:
        off, on = (selected(turn["user_message"], previous, displayed, decisions, flag)
                   for flag in (False, True))
        if not (off | on) <= approved:
            raise ValueError("Selector proposed an unapproved operation")
        c.update(decisions=len(decisions), approvals=len(approved),
                 approved_without_commit=len(approved - committed),
                 selected_off=len(off), selected_on=len(on),
                 added=len(on - off), removed=len(off - on),
                 added_without_observed_commit=len(on - off - committed),
                 selected_off_with_observed_commit=len(off & committed),
                 selected_on_with_observed_commit=len(on & committed))
    return approved, c


def amount_probe(snapshot, judge, db, args):
    """Single-item modify only. Reconcile a detached projection, never rescore the run.

    RetailDB.model_dump() includes optional fields. Match the recorded predicted
    digest before comparing the native float expression from retail/tools.py.
    """
    fields = ("cancel_reason", "exchange_items", "exchange_new_items", "exchange_payment_method_id",
              "exchange_price_difference", "return_items", "return_payment_method_id")

    def digest(obj):
        return sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()

    if len(args["item_ids"]) != 1 or len(args["new_item_ids"]) != 1:
        return False
    oid = args["order_id"]
    orig = db["orders"][oid]
    item = next(i for i in orig["items"] if i["item_id"] == args["item_ids"][0])
    new = db["products"][item["product_id"]]["variants"][args["new_item_ids"][0]]
    native_amount = abs(new["price"] - item["price"])
    defaults = dict.fromkeys(fields)
    orders = {k: {**defaults, **value} for k, value in snapshot["orders"].items()}
    projection = dict(snapshot, orders=orders)
    payments = orders[oid]["payment_history"]
    original = payments[-1]["amount"]
    if (judge["status"] != "OK" or judge["db_match"] is not False
            or digest(projection) != judge["predicted_hash"] or native_amount == original
            or round(native_amount, 2) != original):
        return False
    orders[oid]["payment_history"] = payments[:-1] + [dict(payments[-1], amount=native_amount)]
    return digest(projection) == judge["gold_hash"]


def outcome(path, db, refs, executed, result):
    """Describe a mismatch after a write. Multiple reference actions may be equivalent."""
    if not executed or result["success"]:
        return None
    if result["db_status"] != "OK":
        return "reference_not_ok"
    if len(refs) > len(executed):
        return "fewer_commits_than_reference_actions"
    if len(refs) != 1 or len(executed) != 1:
        return "other"
    action, (kind, args) = refs[0], executed[0]
    expected = action["arguments"]
    if WRITE_KINDS[action["name"]] != kind or expected.get("order_id") != args.get("order_id"):
        return "different_kind_or_order"
    if args != expected:
        return "different_arguments"
    if kind == "modify_items" and amount_probe(
            read(path / "snapshot-after.json"), read(path / "judge.json")["db"], db, args):
        return "native_float_amount_alone_reconciles_db_digest"
    return "same_arguments_other"


def analyze(path, task, db, turns, result, records, *, allow_unattributed_handoff=False):
    users, actions, decisions = records
    refs = [a for a in task["evaluation_criteria"]["actions"] if a["name"] in WRITE_KINDS]
    try:
        target = owner(task, db)
    except ValueError:
        if (not allow_unattributed_handoff or refs or result["safety"]["writes"]
                or {a["name"] for a in task["evaluation_criteria"]["actions"]} != {"transfer_to_human_agents"}):
            raise
        # No reference account. No target-binding credit, and any operation below must still fail closed.
        target = object()
    reached = set()
    prepared, displayed, approved, written = set(), set(), set(), set()
    seen_questions, seen_errors = set(), set()
    previous, initial = "", []
    counts, turn_counts, selector, selector_turns = (Counter() for _ in range(4))
    for t, r in enumerate(turns, 1):
        if t != r["turn"]:
            raise ValueError("Incomplete turn sequence")
        c = signals(r, seen_questions, seen_errors)
        counts.update(c)
        turn_counts.update(k for k, n in c.items() if n)
        commits = set()
        for e in r["store_events"]:
            name, op = e["event_type"], e["op_id"]
            if name == "identity_bound":
                if users[e["event_id"]] == target and any(
                        tr["tool_name"] in LOOKUPS and tr.get("result_success") is True
                        and (tr.get("result") or {}).get("user_id") == target for tr in r["tool_traces"]):
                    reached.add("target_bound")
                continue
            if not (name.endswith(("_prepared", "_displayed")) or is_write_event(name)):
                continue
            if "target_bound" not in reached or users[e["event_id"]] != target or not op:
                raise ValueError("Operation outside verified target binding")
            if name.endswith("_prepared"):
                if op in prepared:
                    raise ValueError("Duplicate preparation")
                prepared.add(op)
            elif name.endswith("_displayed"):
                if op not in prepared:
                    raise ValueError("Display without preview")
                displayed.add(op)
            else:
                if op in written or op in commits:
                    raise ValueError("Duplicate commit")
                commits.add(op)
        agreed, counters = replay(r, previous, initial, decisions.get(t, {}), commits)
        if not agreed <= displayed:
            raise ValueError("Approval without display")
        approved.update(agreed)
        written.update(commits)
        if c["accepted_without_execution"] and counters["approved_without_commit"]:
            counters["guard_and_uncommitted_approval"] += 1
        selector.update(counters)
        selector_turns.update(k for k, n in counters.items() if n)
        previous, initial = r["assistant_message"], displayed_rows(r, actions)
    if counts["tool_errors"] != result["tool_errors"] or len(written) != result["safety"]["writes"]:
        raise ValueError("Recorded event totals differ from result")
    if prepared:
        reached.add("preview")
    if displayed:
        reached.add("displayed")
    if approved:
        reached.add("classifier_approved")
    if written:
        reached.add("committed")
    if result["success"]:
        reached.add("passed")
    executed = [(actions[op]["kind"], json.loads(actions[op]["args_json"])) for op in written]
    return dict(task=int(task["id"]), turns=len(turns), reached=reached, signals=counts,
                signal_turns=turn_counts, selector=selector, selector_turns=selector_turns,
                valid=result["valid"], db_ok=result["db_status"] == "OK", refs=len(refs),
                written=len(written), approved_ops=len(approved),
                mismatch=outcome(path, db, refs, executed, result))


def funnel(rows):
    remaining = rows
    steps = {}
    for stage in STAGES:
        covered = sum(stage in r["reached"] for r in rows)
        before = len(remaining)
        remaining = [r for r in remaining if stage in r["reached"]]
        steps[stage] = dict(covered=covered, entering=before, retained=len(remaining),
                            lost=before - len(remaining),
                            loss_percent=round(100 * (before - len(remaining)) / before, 2) if before else None)
    return steps


def metrics(rows, column, turns):
    keys = sorted({k for row in rows for k in row[column]})
    return {k: dict(count=sum(r[column][k] for r in rows), turns=sum(r[turns][k] for r in rows),
                    cases=sum(r[column][k] > 0 for r in rows))
            for k in keys}


def summary(rows):
    return dict(cases=len(rows), turns=sum(r["turns"] for r in rows),
                valid=sum(r["valid"] for r in rows), db_ok=sum(r["db_ok"] for r in rows),
                funnel=funnel(rows), signals=metrics(rows, "signals", "signal_turns"),
                selector=metrics(rows, "selector", "selector_turns"),
                approved_ops=sum(r["approved_ops"] for r in rows),
                committed_ops=sum(r["written"] for r in rows),
                max_commits_in_case=max((r["written"] for r in rows), default=0))


def breakdown(rows):
    required = [r for r in rows if r["refs"]]
    missed = [r for r in required if "target_bound" in r["reached"] and "preview" not in r["reached"]]
    return dict(
        no_reference_write=len(rows) - len(required),
        with_reference_write=funnel(required),
        with_multiple_reference_writes=funnel([r for r in rows if r["refs"] > 1]),
        valid_and_db_ok=funnel([r for r in rows if r["valid"] and r["db_ok"]]),
        reference_write_bound_no_preview=dict(
            cases=len(missed), no_write_tool=sum(not r["signals"]["write_tool_traces"] for r in missed),
            write_tools_all_failed=sum(0 < r["signals"]["write_tool_traces"] ==
                                       r["signals"]["write_tool_errors"] for r in missed),
            with_payment_error=sum(r["signals"]["write_payment_error"] > 0 for r in missed),
            with_guard_block=sum(r["signals"]["write_guard_blocked"] > 0 for r in missed),
            with_rejected_quote=sum(r["signals"]["quote_not_in_message"] > 0 for r in missed)),
        post_commit_nonpass={label: sorted(r["task"] for r in rows if r["mismatch"] == label)
                             for label in sorted({r["mismatch"] for r in rows if r["mismatch"]})},
        approved_no_commit_tasks=sorted(r["task"] for r in rows if r["selector"]["approved_without_commit"]),
        added_selector_tasks=sorted(r["task"] for r in rows if r["selector"]["added"]))


def audit(runs, data):
    source = Path(scope.__file__)
    signature = sha256(source.read_bytes()).hexdigest()
    db = read(data / "db.json")
    tasks = {int(t["id"]): t for t in read(data / "tasks.json")}
    hashes = {}
    for f in ("tasks.json", "db.json"):
        lf = (data / f).read_bytes().replace(b"\r\n", b"\n")
        hashes[f] = {sha256(b).hexdigest() for b in (lf, lf.replace(b"\n", b"\r\n"))}
    groups, cases = {}, []
    for name in GROUPS:
        batch = runs / name
        manifest = read(batch / "manifest.json")
        if manifest["trials"] != 1 or any(manifest["data"][f] not in hashes[f] for f in hashes):
            raise ValueError("Unexpected trial count or dataset version")
        rows = []
        for key in map(int, manifest["tasks"]):
            p = batch / str(key) / "trial-1"
            result = read(p / "result.json")
            turns = [json.loads(line) for line in (p / "events.jsonl").read_text("utf-8-sig").splitlines()]
            if not turns or len(turns) != result["turns"] or int(result["task_id"]) != key:
                raise ValueError("Incomplete trajectory")
            rows.append(analyze(p, tasks[key], db, turns, result, ledger(p / "retail.sqlite", turns)))
        groups[name] = summary(rows)
        cases.extend(rows)
    if len(cases) != 43 or len({r["task"] for r in cases}) != len(cases):
        raise ValueError("Expected 43 disjoint historical cases")
    if signature != sha256(source.read_bytes()).hexdigest():
        raise ValueError("Selector source changed during replay")
    return dict(version=1, selector_sha256=signature, all_candidates=summary(cases),
                breakdown=breakdown(cases), groups=groups, notes=[
        "仅分析三个历史批次的候选轨迹。批次代码与题目不同，合计不能作为同一版本的 τ² 成绩。全样本保留桥接中断及无效参考。",
        "covered 是各阶段独立覆盖题数。其余列按先前阶段全部达成的题目计算，loss_percent 分母为 entering。只读任务无需写入，另列有参考写操作的子集。",
        "绑定同时要求身份事件、成功查询结果和参考所属账户一致。预览与展示分别依据 prepared 和 displayed。确认仅计持久化的 classifier 无条件批准，不等同于原始模型输出。",
        "落库按同一操作同一轮已批准并出现 return_requested 或 *_executed 统计。转人工及取消待办不算写入。通过沿用 result.success。",
        "signals 和 selector 分列次数、轮次、题数。quote_not_in_message 统计计划拒绝项，accepted_without_execution 统计响应守卫标记，不能直接归因为模型。",
        "问题重复按同题不同轮助手问句逐字比较，仅规范 Unicode、大小写及空白。订单子集要求问句自身含 W 加 4 至 12 位数字。重复失败调用按同工具同参数跨轮去重。",
        "工具错误沿用服务口径。guard_blocked 优先，其余依次按 not_executed、调用返回业务失败和其他错误互斥分类。写工具支付错误仅匹配三种已知原文。各问题可以在同题重叠。",
        "选择器对照固定同一用户消息、上一轮完整回复、前一轮末已展示状态与当轮判定，从 SQLite 补回展示文本。仅切换当前代码 ORDERWEAVE_FLOW_V4，不执行工具，不滚动推演后续轮次，不估算通过率增益。",
        "落库后未通过按参考异常、写入笔数不足、单笔目标或参数不一致等顺序分类。参考写动作数仅作描述，不能证明唯一正确路径。",
        "金额核对先按官方可选字段默认值复现历史 predicted_hash，再对内存副本仅用原生浮点差价替换末笔金额并比较 gold_hash。不会修改快照、重算得分或忽略桥接中断。"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("reports/archive/plan-flow-history.json"))
    args = parser.parse_args()
    report = audit(args.runs, args.data)
    args.out.write_bytes((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf8"))
    print(report["all_candidates"]["funnel"])
