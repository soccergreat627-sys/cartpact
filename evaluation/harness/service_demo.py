"""Offline trace through the real English retail service, isolated from any running database."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from agents.retail_agent import RetailAgent, RetailService
from core.context_engine import ContextEngine
from core.retail_skills import RetailSkillLibrary
from evaluation.harness.confirmation_demo import ApproveEverything, require
from evaluation.harness.variant_audit import default_seed
from mcp_tools.retail_store import RetailStore


class NoRoleTools:
    def __init__(self):
        self.messages = self
        self.calls = 0

    async def create(self, **_):
        self.calls += 1
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="Let me check.")], stop_reason="end_turn")


async def demonstrate(seed: Path, policy: Path):
    with TemporaryDirectory(prefix="orderweave-service-demo-") as tmp:
        folder = Path(tmp)
        library = RetailSkillLibrary(policy.read_text(encoding="utf-8"))
        judge, role = ApproveEverything(), NoRoleTools()
        session = ("demo", "split-authorization")

        def start():
            store = RetailStore(folder / "sandbox.sqlite", seed, language="en")
            agent = RetailAgent(role, "offline-role", store, language="en", policy_text=library.base_policy())
            skill = library.tool_spec()
            agent.set_shared_tools({**agent.get_tools(), skill.name: skill})
            return RetailService(store, agent, language="en", skill_library=library, context_engine=ContextEngine(store),
                                 confirmation_client=judge, confirmation_model="offline-fault-injection",
                                 workflow_mode="langgraph", checkpoint_path=folder / "workflow.sqlite")

        service = start()
        rows = []
        try:
            snapshot = service.store.business_snapshot()
            for account in snapshot["users"].values():
                owned = [key for key in account["orders"] if snapshot["orders"][key]["status"] == "pending"]
                if len(owned) == 2:
                    break
            else:
                raise ValueError("This demo requires a public synthetic customer with two pending orders.")
            require(service.store.find_user_by_email(*session, account["email"])["success"], "身份绑定")
            for i, msg in enumerate(("Please cancel all my pending orders.", "Both were ordered by mistake.",
                                     f"Yes, please proceed with order {owned[0]}.", "No."), 1):
                restarted = i == 3
                if restarted:
                    await service.workflow.close()
                    service = start()
                result = await service.handle_turn(msg, *session)
                require(result.success, "服务执行")
                pending = service.store.active_pending(*session)
                require(all(p["status"] == "displayed" for p in pending), "所有待批操作都已展示")
                orders = service.store.business_snapshot()["orders"]
                changed = {k for k, o in orders.items() if snapshot["orders"][k] != o}
                require(changed == ({owned[0]} if i >= 3 else set()), "仅允许指定订单发生变化")
                require(len(pending) == (0, 2, 1, 0)[i-1], "待确认操作数")
                rows.append(dict(turn=i, restarted=restarted, path=result.workflow["node_path"],
                                 route=result.response_guard["service_path"], tools=result.tools_used,
                                 pending=len(pending), status=[orders[k]["status"] for k in owned],
                                 committed=len(changed), guard=result.response_guard["mode"]))
            require([len(batch) for batch in judge.calls] == [2, 1], "故障分类器收到两次判定请求")
            return dict(offline=True, injected_approvals=3, role_calls=role.calls, turns=rows)
        finally:
            await service.workflow.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=Path, default=default_seed())
    parser.add_argument("--policy", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    os.environ["ORDERWEAVE_SERVICE_V2"] = "1"
    policy = args.policy or Path(os.getenv("HARNESS_POLICY_PATH") or args.seed.with_name("policy.md"))
    result = asyncio.run(demonstrate(args.seed, policy))
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return
    print("本地隔离演示｜真实图与数据库，离线角色，确认分类器故意对所有操作投赞成票")
    titles = ("要求取消全部待发货单，先问原因", "顾客给出原因，生成两张预览",
              "重启后只确认订单 A", "拒绝余下的订单 B")
    for r, title in zip(result["turns"], titles):
        print(f"\nT{r['turn']}  {title}\n  " + " → ".join(r["path"]))
        print("  处理路径", r["route"], "  工具", ", ".join(r["tools"]) or "无")
        print(f"  待确认 {r['pending']}    已变更 {r['committed']}    A / B  " + " / ".join(r["status"]))
    print("\n已核验，分类器共给出三次同意，只有 A 实际取消。演示库在退出时清理。")


if __name__ == "__main__":
    main()
