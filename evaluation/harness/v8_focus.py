"""Post-run diagnosis of authenticated V7.6 cases that never reached a write preview.

The audience sees fixed labels and public task indices. Raw messages, arguments,
identities, order numbers and operation IDs are used only in memory.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
import json
import re
import sqlite3

from . import service_report, v7_diagnose
from .plan_audit import require
from .plan_challenge import KINDS, read

COUNT = 61
ROUTES = {"collect", "conflict", "clarify", "pause", "policy", "handoff", "information", "close"}
# A message with a payment choice can be an imperative rather than a question.
PROMPTS = {
    "which item and exact replacement": "replacement_details",
    "which items from": "select_items",
    "what is the new street address": "street_address",
    "this address is already on file": "address_unchanged",
    "which different payment method": "change_payment",
    "please choose the original": "return_payment",
    "did you order by mistake": "cancel_reason",
    "which should i keep": "choose_action",
    "which order and items would you like help with": "choose_order_items",
    "which request, if any, should i keep": "resume_choice",
}


def index(rows):
    by_id = {r["task"]: r for r in rows}
    require(len(rows) == len(by_id) and all(type(i) is int for i in by_id), "Duplicate or invalid task")
    return by_id


def cohort(verified, reports, v7, data):
    """Freeze membership exclusively from historical evidence, independent of any new batch."""
    scores = read(reports / "plan-v7-full.json")
    diagnosis = read(reports / "plan-v7-diagnose-76.json")
    old = index(scores["cases"])
    evidence = index(diagnosis["cases"])
    checked = index(verified["cases"])
    require(scores["version"] == diagnosis["version"] == 1 and diagnosis["complete"] is True
            and diagnosis["planned"] == diagnosis["paired"] == len(old)
            and checked.keys() == old.keys() == evidence.keys(), "Incomplete historical evidence")
    for name in ("full61", "full76"):
        require(verified["builds"][name] == scores["builds"][name], "Different historical build")
    tasks = {int(t["id"]): t for t in read(data / "tasks.json")}
    db = read(data / "db.json")
    focus = {}
    for key, case in checked.items():
        require(all(case[k] == old[key][k] for k in ("full61", "full76", "refs", "reference_error", "group")),
                "Historical outcome changed")
        folder = service_report.file_at(v7, "full76", str(key), "trial-1")
        turns = v7_diagnose.load_turns(folder / "result.json", key)
        target = v7_diagnose.reference_account(tasks[key], db)
        signals = v7_diagnose.summarize(turns, target, db["users"])
        require(signals == evidence[key]["after"], "Historical identity log changed")
        if not (case["full76"]["no_preview"] and signals["bound_reference"]):
            continue
        require(not signals["bound_other"] and signals["first_bound_turn"] >= 1, "Inconsistent target")
        refs = [a for a in tasks[key]["evaluation_criteria"]["actions"] if a["name"] in KINDS]
        require(len(refs) == case["refs"] > 0, "Inconsistent reference count")
        plan = _plan(service_report.file_at(folder, "retail.sqlite"))
        require(plan["owner"] == target, "Different plan owner")
        tail = turns[signals["first_bound_turn"] - 1:]
        focus[key] = diagnose(case, plan, tail, refs)
    require(len(focus) == COUNT, "Unexpected focus size")
    return focus


def _plan(path):
    wal = path.with_name(path.name + "-wal")
    require(not wal.exists() or wal.stat().st_size == 0, "Uncheckpointed ledger")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        rows = db.execute("SELECT payload_json FROM request_plan").fetchall()
    require(len(rows) == 1, "Missing or duplicate plan")
    return json.loads(rows[0][0])["v7"]


def _prompt(text):
    text = v7_diagnose.norm(text)
    for fragment, label in PROMPTS.items():
        if fragment in text:
            return label
    if re.search(r"which .+ would you like for", text):
        return "variant_attribute"
    return "other"


def _observations(turns, refs, slot):
    routes, questions, slots, visible = [], [], [], []
    proposals = added = 0
    reference_orders = {a["arguments"]["order_id"].casefold() for a in refs if "order_id" in a["arguments"]}
    reference_items = {s for a in refs for s in a["arguments"].get("item_ids", [])}
    customer = []
    for t in turns:
        state = t["response_guard"]["v7"]
        route = state["route"]
        require(route in ROUTES and state["turn"] == t["turn"], "Unexpected V7 route")
        routes.append(route)
        proposals += state.get("proposed", 0)
        added += state.get("added", 0) + state.get("bound", 0)
        customer.append(v7_diagnose.norm(t["user_message"]))
        if route in ("collect", "conflict"):
            field = "conflict" if route == "conflict" else state["slot"]
            require(field in v7_diagnose.SLOTS, "Unknown collection slot")
            slots.append(field)
        if route in ("collect", "conflict", "pause", "clarify"):
            text = v7_diagnose.norm(t["assistant_message"])
            questions.append(text)
            if (slot and route in ("collect", "conflict") and slots[-1] == slot
                    or not slot and route in ("clarify", "pause")):
                visible.append((len(customer), text))
    require(slot == (slots[-1] if slots else ""), "Plan and last question disagree")
    require(visible, "Missing customer-facing prompt")
    starts, last = visible[0][0], visible[-1][1]
    after = " ".join(customer[starts:])
    # Count only literal user references and phrases. Never infer whether a
    # requested option was available, safe to apply or independently sufficient.
    mentions = set(re.findall(r"(?<!\w)#?(w\d+)\b", " ".join(customer)))
    named = {"#" + s for s in mentions}
    return dict(first_bound_turn=turns[0]["turn"], turns_from_binding=len(turns),
                routes=dict(Counter(routes)), last_prompt=_prompt(last), slots=dict(Counter(slots)),
                same_prompt_count=questions.count(last), repeat_prompt=len(questions) > len(set(questions)),
                proposed_rows=proposals, added_tasks=added,
                named_reference_order=bool(named & reference_orders),
                named_reference_item=bool(set(re.findall(r"\b\d{10}\b", " ".join(customer))) & reference_items),
                post_prompt=dict(
                    replied=bool(after),
                    split_payment=bool(re.search(r"\bsplit\b", after) and re.search(r"\b(?:pay\w*|card)\b", after)),
                    privacy=bool(re.search(r"\b(?:privacy|private|confidential|security reasons)\b", after)),
                    zip_and_street=bool(re.search(r"\b\d{5}\b", after) and re.search(
                        r"\b\d+ [a-z ]+ (?:street|road|ave(?:nue)?|st|drive|lane|boulevard|way)\b", after)),
                    exact_item=bool(set(re.findall(r"\b\d{10}\b", after)) & reference_items),
                    exact_new_item=bool(set(re.findall(r"\b\d{10}\b", after)) &
                                        {s for a in refs for s in a["arguments"].get("new_item_ids", [])})))


def diagnose(case, plan, turns, refs):
    required = [(KINDS[a["name"]], a["arguments"].get("order_id") or "") for a in refs]
    actions = [kind for kind, _ in required]
    active = plan["tasks"]
    require(all(t["state"] in {"open", "blocked"} and t["action"] in KINDS.values() for t in active),
            "Unexpected pending state")
    scopes = [(t["action"], t["order"]) for t in active]
    matched_scopes = (Counter(scopes) & Counter(required)).total()
    slot = plan["slot"]
    observed = _observations(turns, refs, slot)
    focus = [t for t in active if t["key"] == plan["focus"]]
    if not active:
        require(not focus and not slot and not observed["added_tasks"], "Missing active tasks")
        bucket, kind = "no_task", None
        if set(observed["routes"]) == {"pause"}:
            detail = "pause_only"
        elif observed["proposed_rows"]:
            detail = "proposal_not_admitted"
        else:
            detail = "no_proposal"
    else:
        require(len(focus) == 1 and slot in v7_diagnose.SLOTS, "Missing active focus")
        kind = focus[0]["action"]
        if (kind, focus[0]["order"]) not in required:
            bucket = "off_scope"
            detail = "different_order" if kind in actions else "different_action"
        else:
            bucket, detail = "aligned", slot
    return dict(task=case["task"], group=case["group"], reference_error=case["reference_error"],
                reference_actions=actions, planned_actions=[k for k, _ in scopes],
                matching_scopes=matched_scopes, focus_action=kind, slot=slot or "none",
                bucket=bucket, detail=detail, **observed,
                prior_pass=case["full61"]["success"], prior_preview=not case["full61"]["no_preview"],
                prior_display=not case["full61"]["no_display"], prior_match=case["full61"]["matched"] > 0,
                stop=case["full76"]["stop"])


def _counts(rows):
    return dict(planned=len(rows), task_ids=[r["task"] for r in rows],
                multi=sum(r["group"] == "multi" for r in rows),
                reference_errors=sum(r["reference_error"] for r in rows),
                prior_pass=sum(r["prior_pass"] for r in rows), prior_preview=sum(r["prior_preview"] for r in rows),
                prior_pass_ids=[r["task"] for r in rows if r["prior_pass"]],
                prior_preview_ids=[r["task"] for r in rows if r["prior_preview"]],
                prior_display=sum(r["prior_display"] for r in rows), prior_match=sum(r["prior_match"] for r in rows),
                repeated=sum(r["repeat_prompt"] for r in rows),
                named_reference_order=sum(r["named_reference_order"] for r in rows),
                named_reference_item=sum(r["named_reference_item"] for r in rows),
                post_prompt={k: sum(r["post_prompt"][k] for r in rows)
                             for k in (rows[0]["post_prompt"] if rows else {})},
                any_matching_scope=sum(r["matching_scopes"] > 0 for r in rows))


def report(focus):
    rows = [focus[k] for k in sorted(focus)]
    def by(field):
        return {v: _counts([r for r in rows if r[field] == v]) for v in sorted({r[field] for r in rows})}
    return dict(version=1, summary=_counts(rows), by_bucket=by("bucket"), by_slot=by("slot"),
                by_detail=by("detail"), by_prompt=by("last_prompt"), by_stop=by("stop"), by_group=by("group"),
                by_action={action: _counts([r for r in rows if action in r["reference_actions"]])
                           for action in sorted(KINDS.values())}, cases=rows, notes=[
        "固定子集为 full76 已绑定参考账户且全程没有准备写操作的题。按 full76 选样，子集结果仅作诊断。",
        "从绑定当轮开始，slot 取最后一次 collect 或 conflict 路由，与会话末持久化的焦点交叉核对。",
        "no_task 表示未留下任务。off_scope 表示焦点动作或订单未命中参考。aligned 不保证参数正确或可执行。",
        "参考动作按涉及该类的题数分组，允许重叠。参考动作可能存在其他合理路径。",
        "prior 指 full61。preview 按准备事件计，display 按展示事件计，match 至少命中一笔参考写操作。",
        "last_prompt 来自实际发给顾客的追问。重复仅规范大小写、Unicode 和空白，不含转人工提示。",
        "post_prompt 只检查首次进入末尾槽位后顾客回复的字面线索，不能推断顾客已给足参数或作出授权。"])
