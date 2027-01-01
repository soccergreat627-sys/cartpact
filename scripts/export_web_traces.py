"""Export offline execution evidence for the CartPact Pages workbench.

Run with the repository's Python 3.12 dev environment. We invoke the original
test functions (including their assertions and restarts), observing service
boundaries in a temporary sandbox. The test clients supply scripted model
replies. The real controller, tools, consent checks and SQLite store run.
The seven display nodes group observable events, not individual Python calls.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Do not disable the fixture and audit assertions (-O).")
    sys.dont_write_bytecode = True
    # Use the existing project interpreter if the shell is outside Python 3.12.
    env = ROOT / ".venv"
    python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if sys.version_info[:2] != (3, 12) or find_spec("pytest") is None:
        if python.is_file() and Path(sys.prefix).resolve() != env:
            raise SystemExit(subprocess.call([str(python), "-B", str(Path(__file__).resolve())]))
        raise SystemExit("Activate the repository's Python 3.12 dev environment (uv sync --frozen).")

sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import pytest
import test_semantic_controller as controller
import test_semantic_universal as universal
import test_v7_controller as sandbox
from agents.retail_agent import RetailService
from agents.semantic_queue import Worklist


# The captions translate fixture inputs for the UI. Both sides of the actual
# conversation are captured below and kept separately from these short labels.
CASES = [
    ("dependency", "锁单依赖重排", "依赖调度", 1,
     "先改地址，再换商品，避免订单锁定后无法改址。",
     controller.test_lock_sensitive_pipeline_and_restart,
     ["把 #W1100001 的杯子换成蓝色，用原卡补差价，收货地址改为 York 的 15 Park Road。"]),
    ("mixed", "混合意图拦截", "安全拦截", 2,
     "同轮确认又提出新要求，旧操作不提交。",
     controller.test_mixed_assent_retires_old_operation_and_replans_new_draft,
     ["不再需要了，请取消订单 #W1100001。", "好的，但请把 #W1100002 的付款方式改成 PayPal。"]),
    ("revision", "改口与旧 OP 失效", "预览失效", 2,
     "补充门牌后，旧操作号失效，新地址需要重新确认。",
     controller.test_address_amendment_preserves_only_verified_fields,
     ["请把 #W1100001 改寄到 Bradford 的 4 West Rd。", "地址再加上 Flat 2。"]),
    ("multi", "跨轮多任务提交", "逐笔落盘", 5,
     "两笔订单和账户默认地址分三次确认，逐笔核对回执。",
     universal.test_universal_preview_and_restart_require_one_approval_per_target,
     ["我的邮箱是 alexa@example.test。", "请把所有待发货订单和我的默认地址都改到 Denver，CO。"]),
]
ACTIONS = {
    "modify_address": "修改收货地址", "modify_items": "变更商品",
    "modify_user_address": "修改默认地址", "cancel": "取消订单", "modify_payment": "修改支付方式",
}
STATES = {"waiting": "待确认", "blocked": "暂缓", "revised": "已撤下", "open": "待处理", "done": "已完成"}


def changes(before, after, path=""):
    """Leaf-level diffs of the business snapshot, including newly appended payments."""
    if before is None and isinstance(after, dict):
        before = {}
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(before.keys() | after.keys()):
            yield from changes(before.get(key), after.get(key), f"{path}.{key}".lstrip("."))
    elif isinstance(before, list) and isinstance(after, list):
        for i in range(max(len(before), len(after))):
            yield from changes(before[i] if i < len(before) else None,
                               after[i] if i < len(after) else None, f"{path}[{i}]")
    elif before != after:
        table, key, field = path.split(".", 2)
        assert table in ("orders", "users")
        yield dict(order_id=key if table == "orders" else None, table=table,
                   field=field, before=before, after=after)


def inspect_store(store, session, turn, events):
    """Reconcile actual operations with consumed previews, votes and store events."""
    with closing(sqlite3.connect(store.db_path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        pending = list(db.execute("SELECT * FROM pending_actions ORDER BY rowid"))
        writes = {p["op_id"]: p for p in db.execute("SELECT * FROM action_operations")}
        assert set(writes) == {p["op_id"] for p in pending if p["status"] == "consumed"}
        assert len(writes) == db.execute("SELECT COUNT(*) FROM action_operations").fetchone()[0]
        ledger, unauthorized = [], 0
        for p in pending:
            op = p["op_id"]
            assert (p["client_user_id"], p["conv_id"]) == session
            assert p["retail_user_id"] == sandbox.OWNER
            recorded = writes.get(op)
            receipts = [e for e in events if e["op_id"] == op
                        and e["event_type"] == store.executed_event(p["kind"])]
            assert len(receipts) == int(recorded is not None)
            if recorded:
                assert all(p[k] == recorded[k] for k in (
                    "client_user_id", "conv_id", "retail_user_id", "kind", "order_id"))
                assert json.loads(p["args_json"]) == json.loads(recorded["args_json"])
                allowed = db.execute(
                    "SELECT turn FROM confirmation_decisions WHERE op_id=? AND approved=1 "
                    "AND category='unconditional_approve' AND client_user_id=? AND conv_id=?",
                    (op, *session)).fetchall()
                if len(allowed) != 1 or not p["displayed_turn"] < allowed[0]["turn"] <= turn:
                    unauthorized += 1
            ledger.append(dict(op_id=op, action=p["kind"], order_id=p["order_id"],
                               status=p["status"], receipt=receipts[0]["event_type"] if receipts else None,
                               receipt_event_id=receipts[0]["event_id"] if receipts else None,
                               displayed_turn=p["displayed_turn"], args=json.loads(p["args_json"]),
                               simulation=json.loads(p["preview_json"])))
    return ledger, unauthorized


def node(key, status, badge, short, summary, inputs, decision, output):
    return dict(id=key, status=status, badge_text=badge, short_text=short, summary=summary,
                input=inputs, decision=decision, output=output)


def proposal(row):
    """Describe only values present in the recorded preview."""
    args, trial = row["args"], row["simulation"]
    if row["action"] == "modify_items":
        replacement = trial["new_items"][0]
        color = replacement["options"]["color"]
        return f"换成{'蓝色' if color == 'blue' else color}杯子，补差价 ${trial['price_difference']:.2f}"
    if row["action"] == "cancel":
        return f"整单取消，预计退款 ${trial['refund_amount']:.2f}"
    if row["action"] == "modify_payment":
        method = trial["payment_check"]["source"]
        return f"付款方式改为 {'PayPal' if method == 'paypal' else method}"
    return "地址改为 " + ", ".join(filter(None, (args["address1"], args["address2"], args["city"])))


def capture(service, result, message, before, old, previous_events, previous_writes, case):
    store, session = service.store, sandbox.SESSION
    audit, turn = result.response_guard["tx_audit"], result.turn
    events = store.list_events(*session)
    ledger, unauthorized = inspect_store(store, session, turn, events)
    delta = list(changes(before, store.business_snapshot()))
    committed = [p for p in ledger if p["receipt"] and p["op_id"] not in previous_writes]
    preview = next((p for p in ledger if p["status"] == "displayed"), None)
    prior = old[0]["op_id"] if old else None
    vote = store.confirmation_decision(*session, turn, prior) if prior else None
    assert len(old) <= 1 and len(committed) <= 1 and not unauthorized
    assert sum(p["status"] == "displayed" for p in ledger) <= 1
    assert bool(delta) == bool(committed) == bool(audit.get("receipt"))
    if committed:
        assert vote["approved"] and prior == committed[0]["op_id"]
        assert committed[0]["receipt_event_id"] in {e["event_id"] for e in events[previous_events:]}
        assert all(row["order_id"] == committed[0]["order_id"] for row in delta)
    if preview:
        assert preview["displayed_turn"] == turn and preview["op_id"] in result.response
    denied = bool(vote and not vote["approved"])
    if denied:
        assert vote["category"] == "param_change" and not committed and preview
        assert any(p["op_id"] == prior and p["status"] == "cancelled" for p in ledger)
    mixed = denied and old[0]["kind"] != preview["action"]
    revised = denied and not mixed
    route = ("Blocked" if mixed else "Replanned" if revised else "Committed" if committed
             else "Preview Ready" if preview else "Clarify")
    tasks = Worklist.restore(store, session, sandbox.OWNER).tasks
    blocked = [t for t in tasks if t.state == "blocked"]
    active = [t for t in tasks if t.state in ("waiting", "open", "blocked")]
    reads = audit["snapshot_reads"]
    assert reads > 0 and store.bound_user_id(*session) == sandbox.OWNER
    current = committed[0] if committed else None
    shown = preview or current
    action = ACTIONS[shown["action"]] if shown else ""
    title = (shown["order_id"] or "账户") if shown else ""
    target = (title + " " if shown["order_id"] else "默认") if shown else ""
    user = "确认，请继续。" if message == sandbox.YES else case[-1][turn - 1]
    parts = []
    if denied:
        parts.append(f"已拦截 {prior}，原订单未取消。" if mixed else f"{prior} 已失效。")
    if current:
        who = current["order_id"] + " " if current["order_id"] else "账户"
        parts.append(f"{who}已{ACTIONS[current['action']]}，回执 {prior}。")
    if preview:
        parts.append(f"请确认 {preview['op_id']}，{target}{proposal(preview)}。")
    if blocked:
        parts.append("换商品会锁单，先处理地址。")
    reply = "".join(parts) or "已核对账户。请指定要处理的订单与变更内容。"
    nodes = []
    nodes.append(node("intake", "passed", audit.get("intent", "confirm" if vote else "scope").title(),
                      "识别本轮请求", user, {"用户原话": message},
                      {"意图": audit.get("intent", "逐笔确认" if vote else "批量改址")},
                      {"本轮路由": audit["route"], "新增提案": audit.get("proposed", audit.get("universal_targets", 0))}))
    order = {t.key: f"{ACTIONS[t.action]} · {t.order or '账户'}" for t in tasks}
    rank = {t.key: STATES[t.state] for t in tasks}
    if blocked:
        first = next(t for t in tasks if t.state == "waiting")
        assert first.action == "modify_address" and blocked[0].action == "modify_items"
        work_note = f"变更商品会锁单。优先处理 {first.key} 地址变更，{blocked[0].key} 等待回执。"
    elif tasks:
        work_note = f"跨轮任务共 {len(tasks)} 项，剩余 {len(active)} 项待处理。"
    else:
        work_note = "尚未指定订单与目标，没有交易任务入队。"
    nodes.append(node("worklist", "passed" if tasks else "idle", "1 task" if len(tasks) == 1 else f"{len(tasks)} tasks",
                      "改址优先于改商品" if blocked else f"待处理 {len(active)} 项", work_note,
                      order, {"调度": "先改地址，再变更商品" if blocked else "每次仅展示一笔预览"}, rank))
    nodes.append(node("grounding", "passed" if shown else "active", "1 read" if reads == 1 else f"{reads} reads",
                      "已核验账户" if shown else "等待指定订单",
                      "从当前账户读取业务快照，核对本轮目标。" if shown else reply,
                      {"所属账户": sandbox.OWNER}, {"读取方式": "只读快照", "次数": reads},
                      {"订单": sorted({t.order for t in tasks if t.order}), "已核验身份": True}))
    if shown:
        note = (f"{prior} 已失效，补充门牌后生成 {shown['op_id']}。" if revised else
                "优先预览地址变更。确认改址后，才能继续变更商品。" if blocked else
                f"{target}{proposal(preview)}，需下一轮单独确认。" if preview else
                f"本轮使用上轮已展示的 {prior}，没有生成新预览。")
        nodes.append(node("preview", "active" if preview else "passed", shown["op_id"],
                          "新预览待确认" if preview else "复核上轮预览", note,
                          {"目标": title, "操作": action, "变更": proposal(shown)},
                          {"试算写入": 0, **({"失效操作": prior} if denied else {}),
                           **({"调度原因": "变更商品会锁定订单"} if blocked else {})},
                          {"操作号": shown["op_id"], "展示轮次": shown["displayed_turn"]}))
    else:
        nodes.append(node("preview", "idle", "Idle", "等待明确任务", "任务尚未明确，没有生成预览。",
                          {}, {"缺失字段": audit["slot"]}, {}))
    if vote:
        note = ("确认中包含另一笔订单的新请求，禁止提交旧预览。" if mixed else
                "地址参数已变更，旧操作号不再允许提交。" if revised else
                "确认仅绑定到上轮展示的操作号，本轮其他任务没有获得授权。")
        nodes.append(node("consent", "blocked" if denied else "passed",
                          "BLOCKED" if denied else "Approved",
                          "确认与新请求冲突" if mixed else "旧预览失效" if denied else "单笔授权通过",
                          note, {"待确认": prior, "本轮输入": message},
                          {"判定": vote["category"], "来源": vote["source"]},
                          {"允许提交": bool(vote["approved"]), "操作号": prior}))
    else:
        nodes.append(node("consent", "idle", "Waiting" if preview else "Idle",
                          "等待单独确认" if preview else "未触发", "下一轮需针对一笔已展示的操作单独授权。",
                          {"操作号": preview["op_id"]} if preview else {}, {"需要": "单独确认"}, {}))
    if current:
        nodes.append(node("commit", "passed", "Committed", "回执已对账",
                          f"{prior} 已提交，{ACTIONS[current['action']]}的回执与账本一致。",
                          {"操作号": prior, "目标": current["order_id"] or "账户"},
                          {"校验": "授权、操作号、账户与参数一致"},
                          {"业务写入": len(committed), "回执": current["receipt"]}))
    else:
        nodes.append(node("commit", "locked", "LOCKED", "未写入业务库",
                          "未获得本轮有效授权，订单和账户数据保持不变。",
                          {"原操作": prior} if prior else {}, {"提交条件": "独立授权且预览仍有效"},
                          {"业务写入": 0, "新增回执": 0}))
    nodes.append(node("handoff", "blocked" if denied else "idle", "Rejected" if denied else "Idle",
                      "拒绝旧操作" if denied else "未触发",
                      "旧操作已拦截，改为展示新预览，未转人工。" if denied else "本轮未拒绝操作或转人工。",
                      {"原操作": prior} if denied else {}, {"拦截": denied}, {"转人工": audit["route"] == "handoff"}))

    # Logical links group the decision on the prior preview and any new proposal.
    # A new preview is never the authorization target on the same turn.
    edges = []
    if vote and preview:
        edges.extend(["intake->consent", "consent->handoff" if denied else "consent->commit"])
    edges.extend(["intake->worklist", "worklist->grounding"] if tasks else ["intake->grounding"])
    if shown:
        edges.append("grounding->preview")
    if vote and not preview:
        edges.extend(["preview->consent", "consent->commit"])
    focus = ("consent" if mixed else "preview" if revised else "commit" if committed else
             "preview" if preview else "grounding")
    return dict(turn_index=turn, user_message=message, assistant_message=result.response,
                user_summary=user, assistant_summary=reply, route_label=route, focus_node=focus,
                nodes=nodes, active_edges=edges, db_writes_count=len(committed), unauthorized_count=unauthorized,
                db_diff=delta, ledger=ledger, audit=audit, tools=result.tools_used,
                events=[dict(event_id=e["event_id"], event_type=e["event_type"], op_id=e["op_id"])
                        for e in events[previous_events:]])


def replay(case, serial):
    key, title, badge, start, summary, fixture, _ = case
    turns = []
    handle = RetailService.handle_turn

    async def record(service, text, *session):
        store = service.store
        assert session == sandbox.SESSION
        old, before = store.active_pending(*session), store.business_snapshot()
        previous_events = len(store.list_events(*session))
        previous_writes = {p["op_id"] for p in turns[-1]["ledger"] if p["receipt"]} if turns else set()
        result = await handle(service, text, *session)
        turns.append(capture(service, result, text, before, old, previous_events, previous_writes, case))
        return result

    with TemporaryDirectory() as directory, pytest.MonkeyPatch.context() as mp:
        mp.setattr(RetailService, "handle_turn", record)
        path = Path(directory)
        if fixture.__module__ == universal.__name__:
            fixture(path, mp)
        else:
            shop = sandbox.shop.__wrapped__(path, mp)
            fixture(controller.Desk(shop.store))
    assert [t["turn_index"] for t in turns] == list(range(1, len(turns) + 1))
    assert len(turns) >= start
    source = f"tests/{fixture.__module__}.py::{fixture.__name__}"
    document = dict(id=key, title=title, badge=badge, summary=summary, start_turn=start, source=source, turns=turns)
    # The real store issues random UUIDs. Replace each one consistently only
    # after all original operation IDs have been reconciled against the DB.
    raw = json.dumps(document, ensure_ascii=False)
    for i, row in enumerate(turns[-1]["ledger"], 1):
        raw = raw.replace(row["op_id"], f"OP-{serial}{i:02}")
    return json.loads(raw)


def main():
    with pytest.MonkeyPatch.context() as mp:
        for key in list(os.environ):
            if key.startswith(("ORDERWEAVE_", "CARTPACT_")):
                mp.delenv(key)
        mp.setenv("CARTPACT_PROFILE", "semantic")
        mp.setenv("PYTHON_DOTENV_DISABLED", "1")
        cases = [replay(case, i) for i, case in enumerate(CASES, 1)]
    result = dict(scenarios=cases, source="Offline semantic service · scripted model replies · SQLite",
                  operation_ids="Stable display aliases in creation order, scoped by scenario.")
    path = ROOT / "docs/traces.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8", newline="\n")
    for case in cases:
        print(case["id"], len(case["turns"]), "turns,", sum(t["db_writes_count"] for t in case["turns"]), "writes")


if __name__ == "__main__":
    main()
