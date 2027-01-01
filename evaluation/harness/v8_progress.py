"""Offline planning and progress diagnostics on the frozen full76 focus cases."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re

from . import plan_audit, service_report, v7_diagnose, v8_focus
from .plan_audit import require
from .plan_challenge import read
from .session import is_write_event


QUESTION = {"collect", "conflict"}
FULL = set(range(114))
COUNTERS = ("model_calls", "model_turns", "planner_turns", "replan_turns", "proposed",
            "model_accepted", "model_accepted_turns", "local_accepted", "accepted_turns",
            "new_tasks", "new_task_turns", "previews", "writes", "handoffs", "stalled_turns",
            "model_error_turns")
REPLIES = (*COUNTERS, "repeat_previous", "same_slot", "repeat_question")


def _count(value):
    require(service_report.integer(value) is not None, "Invalid instrumentation count")
    return value


def _step(turn, version, known):
    state = turn["response_guard"]["v7"]
    require(state["path"] == version and state["turn"] == turn["turn"], "Wrong controller")
    route = state["route"]
    if version == "v7":
        # One extract() call per proposed field, including an empty proposal.
        planner = "proposed" in state or route == "model_unavailable"
        calls, accepted, local = int(planner), state.get("added", 0), state.get("bound", 0)
        error = route == "model_unavailable"
    else:
        # V8 also uses semantic calls for parameter selection. Only the
        # dedicated replanned marker identifies a replan in an open slot.
        calls = _count(state.get("semantic_calls", 0))
        planner = "replanned" in state
        require(not planner or (type(state["replanned"]) is bool and calls > 0 and
                                "proposed" in state and "accepted" in state), "Missing planner counters")
        require(planner or not {"accepted", "proposed"}.intersection(state), "Missing replan marker")
        accepted, local = state.get("accepted", 0), state.get("fallback", 0)
        error = bool(state.get("semantic_error"))
    proposed = _count(state.get("proposed", 0))
    require(_count(accepted) <= proposed and _count(local) >= 0, "Invalid acceptance counts")
    tasks = state.get("tasks", [])
    keys = {t["id"] for t in tasks}
    require(len(tasks) == len(keys), "Duplicate task keys")
    new = len(keys - known)
    known.update(keys)
    events = [e["event_type"] for e in turn["store_events"]]
    return dict(model_calls=calls, model_turns=int(bool(calls)), planner_turns=int(planner),
                replan_turns=int(state.get("replanned", False)) if version == "v8" else 0,
                proposed=proposed, model_accepted=accepted, local_accepted=local,
                model_accepted_turns=int(accepted > 0), accepted_turns=int(accepted + local > 0),
                new_tasks=new, new_task_turns=int(new > 0), model_error_turns=int(error),
                previews=sum(e.endswith("_prepared") for e in events),
                writes=sum(is_write_event(e) for e in events), handoffs=events.count("handoff_requested"),
                stalled_turns=int(bool(state.get("stalled"))))


def _sum(rows, names):
    return {k: sum(row[k] for row in rows) for k in names}


def measure(turns, version):
    """The response unit is the immediately following customer turn. No forward search."""
    known, prompts = set(), set()
    all_steps, replies = [], []
    previous = None
    repeated = asked = 0
    for number, turn in enumerate(turns, 1):
        require(number == turn["turn"] and isinstance(turn["user_message"], str)
                and isinstance(turn["assistant_message"], str), "Invalid event sequence")
        state = turn["response_guard"]["v7"]
        step = _step(turn, version, known)
        route = state["route"]
        slot = None
        text = v7_diagnose.norm(turn["assistant_message"])
        if route in QUESTION:
            slot = "conflict" if route == "conflict" else state.get("slot")
            slot = slot if slot in v7_diagnose.SLOTS else "unknown"
            require(text, "Empty question")
            asked += 1
            repeated += int(text in prompts)
            prompts.add(text)
        if previous and turn["user_message"].strip():
            prev_slot, prev_text = previous
            if version == "v7":
                step["replan_turns"] = step["planner_turns"]
            replies.append(dict(prompt_turn=number-1, reply_turn=number, slot=prev_slot,
                                repeat_previous=int(text == prev_text), same_slot=int(slot == prev_slot),
                                repeat_question=int(bool(slot) and text == prev_text), **step))
        previous = (slot, text) if slot else None
        all_steps.append(step)
    after = all_steps[replies[0]["reply_turn"]-1:] if replies else []
    return dict(turns=len(turns), prompt_turns=asked, repeated_prompt_turns=repeated, reply_turns=len(replies),
                unanswered=asked-len(replies), replies=replies,
                writes_since_reply=sum(s["writes"] for s in after),
                handoffs_since_reply=sum(s["handoffs"] for s in after), **_sum(all_steps, COUNTERS))


def _case(root, name, task, version):
    directory = service_report.file_at(root, name, str(task), "trial-1")
    path = service_report.file_at(directory, "result.json")
    trace = service_report.file_at(directory, "events.jsonl")
    if not path.is_file():
        return dict(status="unfinished" if trace.is_file() else "missing")
    try:
        raw = read(path)
        require(str(raw["task_id"]) == str(task) and raw["trial"] == 1 and raw["suite"] == "tau-base"
                and raw["profile"] == "plan-multi" and type(raw["valid"]) is bool and type(raw["success"]) is bool,
                "Wrong result")
        turns = v7_diagnose.load_turns(path, task)
        require(all(r["run_id"] == name for r in turns), "Wrong batch")
        result = measure(turns, version)
        require(result["writes"] == raw["safety"]["writes"] == plan_audit.monitor(turns)["writes"],
                "Write counts differ")
        bound = next((t["turn"] for t in turns
                      if any(e["event_type"] == "identity_bound" for e in t["store_events"])), 0)
        actual = _count(raw["cost"]["stages"].get("plan", {}).get("requests", 0))
        result.update(status="complete", valid=raw["valid"], success=raw["success"], first_bound_turn=bound,
                      aborted=raw["termination"] != "USER_STOP",
                      reference_error=raw["db_status"] == "INVALID_REFERENCE" or bool(raw.get("reference_errors")),
                      transfer_end=raw["termination"] == "USER_STOP" and raw.get("termination_detail") == "TRANSFER",
                      plan_requests=actual, request_gap=actual != result["model_calls"])
        return result
    except (OSError, ValueError, AttributeError, IndexError, KeyError, TypeError):
        # Do not serialize raw exception messages, input values or private paths.
        return dict(status="unverifiable")


def _reply_summary(rows):
    return dict(turns=len(rows), **_sum(rows, REPLIES))


def summarize(rows):
    replies = [r for row in rows for r in row["replies"]]
    first = [r["replies"][0] for r in rows if r["replies"]]
    fields = ("turns", "prompt_turns", "repeated_prompt_turns", "reply_turns", "unanswered",
              "writes_since_reply", "handoffs_since_reply", "plan_requests", "success", "valid", "aborted",
              "reference_error", "transfer_end", "request_gap", *COUNTERS)
    return dict(cases=len(rows), invalid=sum(not r["valid"] for r in rows), **_sum(rows, fields),
                bound_cases=sum(bool(r["first_bound_turn"]) for r in rows),
                prompt_cases=sum(bool(r["prompt_turns"]) for r in rows), reply_cases=len(first),
                write_cases=sum(bool(r["writes"]) for r in rows), handoff_cases=sum(bool(r["handoffs"]) for r in rows),
                write_cases_since_reply=sum(bool(r["writes_since_reply"]) for r in rows),
                handoff_cases_since_reply=sum(bool(r["handoffs_since_reply"]) for r in rows),
                reply=_reply_summary(replies), first_reply=_reply_summary(first),
                by_slot={key: _reply_summary([r for r in replies if r["slot"] == key])
                         for key in sorted({r["slot"] for r in replies})})


def _plan(v7, runs, batch, partial):
    baseline = plan_audit._manifest(v7, "full76")
    require(set(baseline["tasks"]) == FULL and len(baseline["tasks"]) == len(FULL)
            and baseline["trials"] == 1 and baseline.get("v7") == "1" and baseline.get("v8", "0") == "0",
            "Invalid baseline plan")
    if not batch:
        return FULL
    require(runs and re.fullmatch(r"(?:pilot|full)8[0-9]+", batch), "Invalid V8 batch")
    candidate = plan_audit._manifest(runs, batch)
    keys = ("data", "transport", "amount_format", "model", "profile", "dialogue_limit", "guided_tools",
            "trials", "service_v2", "tasks_v3", "flow_v4", "compose_v5", "state_v6", "sequence_v62", "v7")
    require(candidate.get("v8") == "1" and all(candidate[k] == baseline[k] for k in keys),
            "Different evaluation settings")
    ids = set(candidate["tasks"])
    require(ids <= FULL and len(ids) == len(candidate["tasks"]) and (partial or ids == FULL), "Invalid subset")
    return ids


def analyze(v7, focus, *, runs=None, batch=None, partial=False):
    selected = _plan(v7, runs, batch, partial)
    frozen = read(focus)
    targets = v8_focus.index(frozen["cases"])
    require(frozen["version"] == 1 and len(targets) == v8_focus.COUNT
            and sorted(targets) == frozen["summary"]["task_ids"] and targets.keys() <= FULL, "Bad focus set")
    cases = []
    for task, expected in sorted(targets.items()):
        before = _case(v7, "full76", task, "v7")
        require(before["status"] == "complete" and before["previews"] == 0 and not before["request_gap"]
                and before["first_bound_turn"] == expected["first_bound_turn"] > 0
                and before["reference_error"] is expected["reference_error"]
                and before["turns"] == expected["turns_from_binding"]+expected["first_bound_turn"]-1,
                "Could not reproduce baseline")
        row = dict(task=task, before=before)
        if batch:
            row["after"] = (_case(runs, batch, task, "v8") if task in selected else dict(status="not_planned"))
        cases.append(row)
    planned = [row for row in cases if row["task"] in selected]
    require(planned, "No focus tasks in this batch")
    paired = [r for r in planned if not batch or r["after"]["status"] == "complete"]
    if not partial:
        require(len(paired) == len(planned), "Incomplete batch, select --partial to show coverage")
    sides = ("before", "after") if batch else ("before",)
    coverage = dict(focus=len(cases), planned=len(planned), paired=len(paired),
                    planned_ids=[r["task"] for r in planned],
                    not_planned_ids=[r["task"] for r in cases if r["task"] not in selected])
    if batch:
        for status in ("missing", "unfinished", "unverifiable"):
            coverage[status+"_ids"] = [r["task"] for r in planned if r["after"]["status"] == status]
        coverage["jointly_valid"] = sum(r["before"]["valid"] and r["after"]["valid"] for r in paired)
    for side in sides:
        coverage[side+"_invalid_ids"] = [r["task"] for r in paired if not r[side]["valid"]]
        coverage[side+"_request_gap_ids"] = [r["task"] for r in paired if r[side]["request_gap"]]
    summary = {side: summarize([r[side] for r in paired]) for side in sides}
    return dict(version=1, batch=batch or "full76", partial=partial, coverage=coverage,
                focus_sha256=sha256(focus.read_bytes()).hexdigest(), baseline=summarize([r["before"] for r in cases]),
                **summary, cases=cases, notes=[
        "baseline 固定为 full76 的全部焦点题。before 与 after 仅统计双方都有可核验事件的同题，保留无效和中止。",
        "bound_cases 按身份绑定事件计，不能单凭事件判断新批次绑定的是否为正确账户。",
        "prompt_turns 只计 collect 或 conflict 路由。reply 按其紧邻下一轮非空用户消息计，first_reply 每题仅第一条。",
        "repeat_previous 比较紧邻两轮助手发布的整条回复。repeat_question 另要求本轮也进入追问路由。仅规范 Unicode、大小写和空白。",
        "model_calls 只计规划及语义调用尝试，不含确认器、用户和裁判。plan_requests 来自会话费用记录，request_gap 为不一致题数。",
        "V7 以 proposed 字段存在或 model_unavailable 认定一次模型规划，追问紧邻轮再次规划计作重规划。",
        "V8 按 semantic_calls 计调用，以 replanned 字段存在识别规划轮，值为真才计重规划。额外参数选择不算重规划。",
        "model_accepted 取 V7 added 或 V8 accepted。V8 可含更新已有任务，两者不完全同义。local_accepted 为 V7 bound 或 V8 fallback。",
        "new_tasks 按会话首次出现的任务键去重。accepted_turns 计任一来源有采纳的轮数，不能证明目标正确。",
        "writes 仅计执行事件或退货请求，handoffs 计转人工请求事件，transfer_end 单列模拟器以转人工结束。since_reply 从首次回复轮起计。",
        "只诊断实际事件，不重算通过率。缺失、未完成及日志无法核验的题未计入配对统计。"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v7", type=Path, required=True)
    parser.add_argument("--focus", type=Path, default=Path("reports/archive/plan-v8-focus.json"))
    parser.add_argument("--runs", type=Path)
    parser.add_argument("--batch")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if bool(args.runs) != bool(args.batch) or (args.partial and not args.batch):
        parser.error("Use --runs and --batch together for a comparison")
    out = args.out.resolve()
    if out.exists() or out.suffix.lower() != ".json" or any(
            p and out.is_relative_to(p.resolve()) for p in (args.v7, args.runs)):
        parser.error("Choose a new JSON path outside input batches")
    try:
        result = analyze(args.v7.resolve(), args.focus.resolve(), runs=args.runs.resolve() if args.runs else None,
                         batch=args.batch, partial=args.partial)
        content = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        with out.open("x", encoding="utf8", newline="\n") as f:
            f.write(content)
    except (KeyError, TypeError, ValueError, IndexError, OSError, AttributeError):
        parser.error("Inconsistent manifest, focus evidence or events. Use --partial for a live or subset batch.")
    print("paired", result["coverage"]["paired"], "planned", result["coverage"]["planned"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
