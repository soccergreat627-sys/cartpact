"""Offline authorization demo using the real retail service and isolated SQLite stores."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from agents.retail_agent import RetailService
from evaluation.harness.variant_audit import default_seed
from mcp_tools.retail_store import RetailStore


FIRST, SECOND = "#W8770097", "#W5183325"
ORDERS = (FIRST, SECOND)
SESSION = ("demo", "cancellations")
OTHER = ("demo", "shipping")
CANCEL = "cancel_pending_order"
CHANGE = "modify_pending_order_address"


def require(condition, reason):
    # Keep checks enabled under python -O.
    if not condition:
        raise RuntimeError(f"核对未通过，{reason}")


class ApproveEverything:
    """The only fake dependency. It deliberately approves every displayed action."""

    def __init__(self):
        self.messages = self
        self.calls = []

    async def create(self, *, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        ids = [p["op_id"] for p in payload["pending_actions"]]
        self.calls.append(ids)
        rows = [dict(op_id=op, approved=True, category="unconditional_approve",
                     reason="Offline fault injection") for op in ids]
        text = json.dumps({"decisions": rows})
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


async def confirm(store, scope, email, tool, requests, message):
    judge = ApproveEverything()
    service = RetailService(store, agent=None, confirmation_client=judge, confirmation_model="offline")
    question = "Please cancel these orders." if tool == CANCEL else "Please change my shipping address."
    turn = (await service._prepare_turn(question, *scope))["turn"]
    require(store.find_user_by_email(*scope, email)["success"], "无法绑定测试顾客")
    ops, displays = {}, []
    for oid, args in requests.items():
        preview = store.write_action(*scope, tool, args, question)
        require(preview.get("action_status") == "pending_confirmation", f"{oid} 未生成待确认详情")
        ops[oid] = preview["op_id"]
        displays.append(preview["display_text"])
    prompt = "Please confirm both cancellations." if tool == CANCEL else "Please confirm this address change."
    store.save_visible_turn(*scope, turn, question, "\n\n".join([*displays, prompt]))
    for op in ops.values():
        require(store.mark_pending_displayed(*scope, op, turn, False), "没有记录展示")
    second = await service._prepare_turn(message, *scope)
    require(len(judge.calls) == 1 and sorted(judge.calls[0]) == sorted(ops.values()), "未完成故障注入")
    allowed = []
    for oid, op in ops.items():
        row = store.confirmation_decision(*scope, second["turn"], op)
        require(row and row["source"] == "classifier", f"{oid} 缺少当轮判定")
        if row["approved"]:
            allowed.append(oid)
    return ops, allowed


async def change_address(store, email, address):
    # Use another fully authorized transaction instead of editing SQL or overriding a fingerprint.
    args = dict(address, order_id=FIRST, address2="Suite 407, Demo Office")
    require(address.get("address2") != args["address2"], "改址未改变地址")
    message = "Yes, please update this shipping address as shown."
    ops, allowed = await confirm(store, OTHER, email, CHANGE, {FIRST: args}, message)
    require(allowed == [FIRST], "独立会话未获改址确认")
    result = store.write_action(*OTHER, CHANGE, args, message)
    require(result.get("action_status") == "executed" and result.get("op_id") == ops[FIRST], "改址失败")
    return ops[FIRST]


async def run_case(store, mode, title):
    snapshot = store.business_snapshot()
    before = snapshot["orders"]
    first = before[FIRST]
    require(all(before[oid]["status"] == "pending" and before[oid]["user_id"] == first["user_id"]
                for oid in ORDERS), "需要同一顾客的两笔待处理订单")
    email = snapshot["users"][first["user_id"]]["email"]
    message = "Yes, please cancel both orders as shown." if mode == "retry" else f"Only cancel {FIRST}."
    args = {oid: dict(order_id=oid, reason="no longer needed") for oid in ORDERS}
    print(f"\n{title}\n用户说“{message}”")
    ops, allowed = await confirm(store, SESSION, email, CANCEL, args, message)
    print(f"分类器两单都批准。系统核对原话后允许取消 {'、'.join(allowed) or '无'}。")
    require(allowed == (list(ORDERS) if mode == "retry" else [FIRST]), "授权范围不符合用户原话")
    external = None
    if mode == "stale":
        external = await change_address(store, email, first["address"])
        print(f"确认后，另一会话改了 {FIRST} 的收货地址。现在尝试按旧预览取消。")

    # Attempt BOTH writes even if one was not authorized.
    def submit():
        return {oid: store.write_action(*SESSION, CANCEL, params, message) for oid, params in args.items()}

    results = submit()
    retries = {}
    if mode == "retry":
        committed = store.business_snapshot()
        retries = submit()
        require(all(not r["success"] for r in retries.values()) and committed == store.business_snapshot(),
                "重复提交改变了业务数据")
        print("两笔请求各重发一次，第二次提交均被拦截。")
    else:
        require(results[SECOND].get("error_code") == "confirmation_required", "未拦截未授权的第二单")
        if mode == "stale":
            require(results[FIRST].get("error_code") == "stale_confirmation", "旧预览未被拦截")
            require(ops[FIRST] not in {p["op_id"] for p in store.active_pending(*SESSION)}, "旧预览仍有效")
            print("旧预览已失效，必须重新展示、征得同意。另一单也没有授权。")
        else:
            print(f"两单都尝试提交。{SECOND} 未获用户授权，保留原状。")

    after = store.business_snapshot()["orders"]
    actual = [oid for oid in ORDERS if after[oid]["status"] == "cancelled"]
    require(actual == ([] if external else allowed), "数据库实际取消范围不正确")
    require([oid for oid, r in results.items() if r.get("action_status") == "executed"] == actual,
            "工具响应与订单状态不一致")
    with closing(store._connect()) as db:
        ledger = db.execute("SELECT conv_id, kind, order_id, op_id FROM action_operations").fetchall()
    records = [(r["order_id"], r["op_id"]) for r in ledger if r["conv_id"] == SESSION[1] and r["kind"] == "cancel"]
    require(sorted(records) == sorted((oid, ops[oid]) for oid in actual), "取消账本与订单或操作号不一致")
    other = [r["op_id"] for r in ledger if r["conv_id"] == OTHER[1] and r["kind"] == "modify_address"]
    require(other == ([external] if external else []) and len(ledger) == len(other) + len(records),
            "出现非预期写入或重复交易")
    if external:
        require(after[FIRST]["address"] != first["address"], "未保留另一会话的改址结果")
    outcome = f"实际取消 {'、'.join(actual)}" if actual else "两单均未取消"
    print(f"{outcome}。取消账本 {len(records)} 条，改址账本 {len(other)} 条。核对通过。")
    return dict(case=mode, approved=allowed, cancelled=actual, cancellations=len(records),
                address_changes=len(other), blocked_retries=len(retries))


async def run_demo(seed: Path):
    print(f"离线演示 · 两张订单 {FIRST} 和 {SECOND}，每个场景使用独立的临时 SQLite 库。")
    print("故意让确认分类器批准所有操作，再由实际交易服务校验。")
    reports = []
    with TemporaryDirectory(prefix="orderweave-confirm-") as folder:
        for mode, title in (("partial", "1  用户只同意取消一单"), ("stale", "2  确认之后订单发生变化"),
                            ("retry", "3  用户同意两单，客户端重复提交")):
            store = RetailStore(Path(folder) / f"{mode}.sqlite", seed, language="en")
            reports.append(await run_case(store, mode, title))
    print("\n全部通过，临时数据库已清理。")
    return reports


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, default=default_seed(), help="Public tau retail db.json")
    asyncio.run(run_demo(parser.parse_args().seed))
