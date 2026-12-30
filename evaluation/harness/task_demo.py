"""离线展示同一次对话中的取消和退货、检查点恢复、逐项确认与交易核对。"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from agents.retail_agent import RetailAgent, RetailService
from core.context_engine import ContextEngine
from core.retail_skills import RetailSkillLibrary
from evaluation.harness.confirmation_demo import require
from evaluation.harness.service_demo import NoRoleTools
from evaluation.harness.variant_audit import default_seed
from mcp_tools.retail_store import RetailStore


SESSION = ("offline", "two-independent-actions")
CANCEL = "cancel_pending_order"
RETURN = "return_delivered_order_items"
WAITING = "awaiting_confirmation"
NODES = {"input": "接收消息", "prepare_state": "读取任务与授权", "route_agent": "选择处理路径",
         "run_agent": "运行客服", "update_result": "核验结果", "wait_user": "等待用户",
         "resume_input": "恢复对话", "reply": "回复", "recover_result": "恢复结果"}


def choose_pair(snapshot):
    """Prefer a unique return line and a single original payment on each order."""
    for customer in snapshot["users"].values():
        if not customer.get("email"):
            continue
        cancel = delivered = item = None
        for key in customer["orders"]:
            order = snapshot["orders"][key]
            payments = order["payment_history"]
            if (order["user_id"] != customer["user_id"] or len(payments) != 1
                    or payments[0]["transaction_type"] != "payment"
                    or payments[0]["payment_method_id"] not in customer["payment_methods"]):
                continue
            if order["status"] == "pending":
                cancel = key
            if order["status"] == "delivered":
                ids = [i["item_id"] for i in order["items"]]
                unique = next((v for v in ids if ids.count(v) == 1), None)
                if unique:
                    delivered, item = key, unique
            if cancel and delivered:
                return customer["email"], cancel, delivered, item
    raise ValueError("本地种子需要同一用户的一笔待发货订单和一笔含可单独退回商品的已送达订单。")


class OfflineReplies:
    """Model outputs only. The service derives tool args and executes its own guards."""
    def __init__(self, cancel, delivered, item):
        self.messages = self
        self.cancel, self.delivered = cancel, delivered
        self.first = f"Please cancel order {cancel} because I ordered it by mistake."
        self.second = f"Please return item {item} from order {delivered} to my original payment method."
        self.request = self.first + " " + self.second
        self.approve = f"Yes, please proceed with order {cancel}."
        self.decline = f"No, do not return the item from order {delivered}."
        self.judged = []

    async def create(self, *, model, messages, **kwargs):
        data = json.loads(messages[0]["content"])
        text = data.get("latest_customer_message")
        if model == "offline-judge":
            actions = data["pending_actions"]
            self.judged.append(len(actions))
            decisions = []
            for action in actions:
                yes = text == self.approve and self.cancel in action["details"]
                no = text == self.decline and self.delivered in action["details"]
                category = "unconditional_approve" if yes else "explicit_reject" if no else "ambiguous"
                decisions.append(dict(op_id=action["op_id"], approved=yes, category=category,
                                      reason="Offline customer decision"))
            answer = dict(decisions=decisions)
        elif "customer_messages" in data:
            # Leave proposal construction entirely to the application's local resolver.
            answer = dict(proposals=[])
        else:
            answer = dict(add=[], drop=[], link=[])
            if text == self.request:
                answer["add"] = [
                    dict(order_id=self.cancel, kind="cancel", quote=self.first, summary="Cancel order"),
                    dict(order_id=self.delivered, kind="return", quote=self.second, summary="Return one item"),
                ]
            elif text == self.decline:
                answer["drop"] = [dict(id=g["id"], quote=text) for g in data["checklist"]
                                  if g["kind"] == "return" and g["order_id"] == self.delivered]
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps(answer))])


@contextmanager
def task_mode():
    old = {name: os.environ.get(name) for name in ("ORDERWEAVE_SERVICE_V2", "ORDERWEAVE_TASKS_V3")}
    try:
        os.environ.update({name: "1" for name in old})
        yield
    finally:
        for name, value in old.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def statuses(store, cancel, delivered):
    plan, _ = store.request_plan(*SESSION)
    progress = plan.get("progress_v3") or {}
    require(progress.get("owner") == store.bound_user_id(*SESSION), "进度归属")
    tasks = {(x["order_id"], x["kind"]): x["state"] for x in progress.get("items", [])}
    require(len(tasks) == 2, "两项独立任务")
    return [tasks.get((cancel, "cancel")), tasks.get((delivered, "return"))]


async def demonstrate(seed: Path, policy: Path):
    with task_mode(), TemporaryDirectory(prefix="orderweave-task-demo-") as tmp:
        folder = Path(tmp)
        library = RetailSkillLibrary(policy.read_text(encoding="utf-8"))
        db = folder / "retail.sqlite"
        store = RetailStore(db, seed, language="en")
        before = store.business_snapshot()
        email, cancel, delivered, item = choose_pair(before)
        require(store.find_user_by_email(*SESSION, email)["success"], "本地身份绑定")
        model = OfflineReplies(cancel, delivered, item)

        def start(database):
            agent = RetailAgent(NoRoleTools(), "offline-role", database, language="en",
                                policy_text=library.base_policy())
            skill = library.tool_spec()
            agent.set_shared_tools({**agent.get_tools(), skill.name: skill})
            return RetailService(database, agent, language="en", skill_library=library,
                                 context_engine=ContextEngine(database, language="en"),
                                 confirmation_client=model, confirmation_model="offline-judge",
                                 plan_client=model, plan_model="offline-plan", workflow_mode="langgraph",
                                 checkpoint_path=folder / "workflow.sqlite")

        service = start(store)
        turns, ops = [], {}
        try:
            for n, message in enumerate((model.request, model.approve, model.decline), 1):
                if n == 2:
                    await service.workflow.close()
                    store = RetailStore(db, seed, language="en")
                    service = start(store)
                    require(statuses(store, cancel, delivered) == [WAITING, WAITING], "重启后恢复任务")
                    require({x["op_id"] for x in store.active_pending(*SESSION)} == set(ops.values()),
                            "重启后保留原预览")
                result = await service.handle_turn(message, *SESSION)
                require(result.success and (n == 1 or result.workflow["resumed"]), "工作流执行与恢复")
                pending = store.active_pending(*SESSION)
                require(all(p["status"] == "displayed" for p in pending), "预览已展示")
                require(len(pending) == 3 - n, "待确认的操作数")
                current = store.business_snapshot()
                changed = {k for k, row in current["orders"].items() if row != before["orders"][k]}
                require(changed == (set() if n == 1 else {cancel}), "只有获批订单可以变更")
                if n == 1:
                    require(current == before, "预览阶段不改业务数据")
                    require(result.response_guard.get("service_path") == "task_previews", "走多任务预览流程")
                    ops = {p["order_id"]: p["op_id"] for p in pending}
                    require(set(ops) == {cancel, delivered} and all(x in result.response for x in ops.values()),
                            "两个预览都有对应回执")
                    require(any(p["kind"] == "return" and p["order_id"] == delivered
                                and p["args"]["item_ids"] == [item] for p in pending), "只预览选中的商品")
                elif n == 2:
                    require(result.response_guard.get("service_path") == "submit_confirmed", "按本轮确认提交")
                    require(pending[0]["op_id"] == ops[delivered], "另一笔保留原预览")
                    order = current["orders"][cancel]
                    require(order["status"] == "cancelled" and
                            sum(p["transaction_type"] == "refund" for p in order["payment_history"]) == 1,
                            "仅登记一次取消退款")
                    committed = current
                else:
                    decision = store.confirmation_decision(*SESSION, result.turn, ops[delivered])
                    require(decision and decision["category"] == "explicit_reject", "退货已明确拒绝")
                    require(current == committed and result.workflow["phase"] == "complete", "拒绝后不再写入")
                with closing(store._connect()) as conn:
                    rows = conn.execute("SELECT kind, order_id, op_id FROM action_operations").fetchall()
                expected = [] if n == 1 else [("cancel", cancel, ops[cancel])]
                require([tuple(r) for r in rows] == expected, "真实账本与确认范围一致")
                state = statuses(store, cancel, delivered)
                require(state == [[WAITING, WAITING], ["done", WAITING], ["done", "dropped"]][n-1],
                        "逐项进度")
                calls = [t for t in result.tools_used if t in (CANCEL, RETURN)]
                require(sorted(calls) == [[CANCEL, RETURN], [CANCEL], []][n-1], "业务工具调用范围")
                turns.append(dict(turn=n, restarted=n == 2, resumed=bool(result.workflow.get("resumed")),
                                  path=[x for x in result.workflow["node_path"] if x in NODES],
                                  actions=calls, cancel=state[0], return_item=state[1], pending=len(pending),
                                  ledger=len(rows), changed_orders=len(changed)))
            require(model.judged == [2, 1], "每轮仅判断仍待确认的任务")
            return dict(offline=True, verified=True, turns=turns)
        finally:
            await service.workflow.close()


def render(report):
    titles = ["同时申请整单取消和另一单的单件退货", "重启服务后只批准取消", "拒绝剩余的退货申请"]
    labels = {WAITING: "待确认", "done": "已提交", "dropped": "已撤回"}
    tools = {CANCEL: "整单取消", RETURN: "单件退货"}
    print("离线演示｜模型回复由脚本提供，工作流、业务工具和临时数据库实际运行。")
    for row, title in zip(report["turns"], titles):
        print(f"\n第 {row['turn']} 轮  {title}")
        print("  " + " → ".join(NODES[x] for x in row["path"]))
        print("  业务工具  " + ("、".join(tools[t] for t in row["actions"]) or "无"))
        print(f"  A 取消 {labels[row['cancel']]}    B 退货 {labels[row['return_item']]}    "
              f"待确认 {row['pending']} 项    交易账本 {row['ledger']} 笔")
    print("\n核验通过。A 已取消，B 保持已送达。仅登记一笔取消交易，临时库已清理。")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, default=default_seed())
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--json", action="store_true", help="仅输出脱敏的 JSON 结果")
    args = parser.parse_args(argv)
    policy = args.policy or Path(os.environ.get("HARNESS_POLICY_PATH") or args.seed.with_name("policy.md"))
    if not args.seed.is_file() or not policy.is_file():
        parser.error("需要本地零售数据和规则文件。请指定 --seed 和 --policy。")
    report = asyncio.run(demonstrate(args.seed, policy))
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        render(report)


if __name__ == "__main__":
    main()
