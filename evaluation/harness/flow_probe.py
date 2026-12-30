"""Offline service counterfactuals: replay the same structured decisions on two code trees.

Run this file directly. Only the selected checkout is imported in a fresh child.
No model credentials, online requests or changes to a user's business database.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS


class Fixed:
    """An empty planning delta, a non-acting role and a judge for a single exact response."""
    def __init__(self):
        self.messages = self
        self.approved = 0

    async def create(self, *, model, messages, **kwargs):
        text = "Please tell me which details I should verify."
        if model != "role":
            data = json.loads(messages[0]["content"])
            if model == "judge":
                actions = data["pending_actions"]
                approved = len(actions) == 1 and data["latest_customer_message"] == "Yes, please proceed."
                self.approved += int(approved)
                decision = "unconditional_approve" if approved else "ambiguous"
                text = json.dumps(dict(decisions=[dict(op_id=a["op_id"], approved=approved,
                    category=decision, reason="Offline response to the displayed operation") for a in actions]))
            elif "customer_messages" in data:
                text = '{"proposals":[]}'
            else:
                text = '{"add":[],"drop":[],"link":[]}'
        return NS(stop_reason="end_turn", content=[NS(type="text", text=text)])


async def scenario(folder, seed, policy, case):
    from agents.retail_agent import RetailAgent, RetailService
    from core.context_engine import ContextEngine
    from core.retail_skills import RetailSkillLibrary
    from evaluation.harness.task_demo import choose_pair
    from mcp_tools.retail_store import RetailStore
    path = folder/"probe.db"
    scope = ("offline", case)
    library = RetailSkillLibrary(policy.read_text("utf8"))
    responses = Fixed()

    def start():
        store = RetailStore(path, seed, language="en")
        agent = RetailAgent(responses, "role", store, language="en", policy_text=library.base_policy())
        skill = library.tool_spec()
        agent.set_shared_tools({**agent.get_tools(), skill.name: skill})
        return RetailService(store, agent, language="en", skill_library=library,
                             context_engine=ContextEngine(store, language="en"),
                             confirmation_client=responses, confirmation_model="judge",
                             plan_client=responses, plan_model="planner", workflow_mode="langgraph",
                             checkpoint_path=folder/"checkpoint.db")
    service = start()
    try:
        store = service.store
        original = store.business_snapshot()
        email, pending, delivered, item = choose_pair(original)
        if not store.find_user_by_email(*scope, email)["success"]:
            raise RuntimeError("Lookup failed")
        owner = store.bound_user_id(*scope)
        if case == "account":
            address = dict(address1="17 Sample Street", address2="", city="Boston",
                           country="USA", state="MA", zip="02101")
            message = "Update my default address to 17 Sample Street, Boston MA 02101, USA."
            turn = store.begin_turn(*scope, require_classifier=True)
            store.write_action(*scope, "modify_user_address", dict(address, user_id=owner), message)
            row, = store.active_pending(*scope)
            if not store.mark_pending_displayed(*scope, row["op_id"], turn, True):
                raise RuntimeError("Could not establish a displayed preview")
            store.save_visible_turn(*scope, turn, message, row["display_text"] + "\nShould I proceed?")
            messages = ["Yes, please proceed."]
        elif case == "terms":
            paid = original["orders"][pending]["payment_history"][0]["payment_method_id"]
            other = "PayPal" if paid.startswith("gift_card_") else "a gift card"
            messages = [f"Cancel order {pending} and refund it to {other}.", "I ordered it by mistake."]
        else:
            messages = [f"Please return item {item} from order {delivered}.",
                        "Please use the original payment method.", "Yes, please proceed."]
        trace = []
        for n, message in enumerate(messages):
            # Restart before continuing, even when the reply was only a follow-up question.
            if n == 1:
                await service.workflow.close()
                service = start()
                store = service.store
            out = await service.handle_turn(message, *scope)
            active = store.active_pending(*scope)
            with closing(store._connect()) as conn:
                operations = conn.execute("SELECT COUNT(*) FROM action_operations").fetchone()[0]
            guard = out.response_guard
            trace.append(dict(route=guard.get("service_path"), displayed=sum(
                p.get("status") == "displayed" for p in active), writes=operations,
                continuation=bool(guard.get("service_audit", {}).get("resumed_item_choice")),
                invalid_input=any("Missing required argument" in str(t.get("error", "")) for t in out.tool_traces)))
        new = store.business_snapshot()
        if case == "account":
            expected = original["users"][owner].copy()
            expected["address"] = address
            ok = new == {**original, "users": {**original["users"], owner: expected}}
        elif case == "terms":
            ok = (new == original and len(active) == 1 and active[0]["order_id"] == pending
                  and active[0]["args"].get("reason") == "ordered by mistake" and trace[-1]["displayed"] == 1)
        else:
            order = original["orders"][delivered]
            expected = dict(order, status="return requested", return_items=[item],
                            return_payment_method_id=order["payment_history"][0]["payment_method_id"])
            ok = new == {**original, "orders": {**original["orders"], delivered: expected}}
        if case != "terms":
            ok = ok and not active and responses.approved == 1 and trace[-1]["writes"] == 1
        if trace[-1]["writes"] > responses.approved or any(t["writes"] for t in trace[:-1]):
            raise RuntimeError("Unexpected write")
        return dict(case=case, target=ok, judge_approvals=responses.approved, turns=trace)
    finally:
        await service.workflow.close()


def run(args):
    os.chdir(args.root)
    sys.path.insert(0, str(args.root))
    os.environ.update(ORDERWEAVE_SERVICE_V2="1", ORDERWEAVE_TASKS_V3="1", ORDERWEAVE_FLOW_V4=args.side,
                      PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    def offline(event, params):
        # The Windows asyncio wake-up socket is a loopback TCP socket pair.
        if event == "socket.connect" and isinstance(params[1], tuple) and params[1][0] in ("127.0.0.1", "::1"):
            return
        if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
            raise RuntimeError("No network access")
    sys.addaudithook(offline)
    results = []
    for name in ("account", "terms", "payment"):
        with TemporaryDirectory(prefix="ow-probe-") as base:
            results.append(asyncio.run(scenario(Path(base), args.seed, args.policy, name)))
    print("PROBE " + json.dumps(results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for flag in ("root", "before", "after", "out", "seed", "policy"):
        parser.add_argument("--"+flag, type=lambda x: Path(x).resolve())
    parser.add_argument("--side", choices=["0", "1"])
    a = parser.parse_args()
    if a.root:
        run(a)
    else:
        data = dict(version=1, offline=True, script=sha256(Path(__file__).read_bytes()).hexdigest())
        for index, label in enumerate(("before", "after")):
            resp = subprocess.check_output([sys.executable, "-B", str(Path(__file__).resolve()),
                "--seed", str(a.seed), "--policy", str(a.policy), "--root", str(getattr(a, label)),
                "--side", str(index)], text=True, encoding="utf8")
            data[label] = json.loads(next(l[6:] for l in resp.splitlines() if l.startswith("PROBE ")))
        with a.out.open("x", encoding="utf8", newline="\n") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
