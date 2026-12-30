"""Offline checks on the retail V2 scheduler. No model APIs or external databases."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from agents.agent_loop import LoopError, LoopHook, run_tool_loop
from agents.retail_guidance import GuidedToolsHook
from agents.retail_hooks import role_hooks, single_agent_hooks
from agents.retail_tools import RETAIL_READ_ONLY_TOOLS, retail_tools
from agents.tools import make_tool
from core.retail_skills import RetailSkillLibrary
from evaluation.harness.config import POLICY_PATH, SEED_PATH
from mcp_tools.retail_store import RetailStore

CANCEL = "cancel_pending_order"
MODIFY = "modify_pending_order_items"
READ = "get_order_details"
A, B = "#W8770097", "#W5183325"


@pytest.fixture
def lib(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_SERVICE_V2", "1")
    path = POLICY_PATH if POLICY_PATH.exists() else (
        Path(__file__).resolve().parents[2] / "OrderWeave/evaluation/data/tau_retail/upstream_data/tau2/domains/retail/policy.md")
    if not path.exists():
        pytest.skip("Set HARNESS_TAU_DATA to the public tau retail seed.")
    return RetailSkillLibrary(path.read_text(encoding="utf-8"))


def call(tool, **args):
    return {"type": "tool_use", "name": tool, "input": args}


def cancel(oid):
    return call(CANCEL, order_id=oid, reason="no longer needed")


class Script:
    def __init__(self, library, *rounds):
        turns = [NS(content=[dict(block, id=f"r{i}-{j}") for j, block in enumerate(batch)])
                 for i, batch in enumerate(rounds)]
        turns.append(NS(content=[dict(type="text", text="done")]))
        self.create = AsyncMock(side_effect=turns)
        self.agent = NS(language="en", agent_type=NS(value="billing"), _model="offline",
                        _client=NS(messages=NS(create=self.create)), profile=NS(temperature=0, max_tokens=256),
                        max_tool_uses_per_response=1, serial_read_tools=RETAIL_READ_ONLY_TOOLS,
                        read_only_tools=(*RETAIL_READ_ONLY_TOOLS, "load_skill"), max_read_only_rounds=8,
                        max_total_rounds=12, max_write_rounds=4, max_repeat_same_call=2,
                        capture_tool_results=True, _knowledge_hit_count=lambda *_: 0)
        self.req = NS(retail_guard={}, transcript=[], spans=[], retail_skills=library, loaded_skills=[],
                      retail_pending=[], retail_user_id="verified", message="Please cancel the requested orders.",
                      user_id="local", conv_id="case", turn=1, history=[])
        self.hooks = single_agent_hooks()
        self.executed = []
        self.tools = {"load_skill": library.tool_spec()}
        for name in (CANCEL, MODIFY, READ, "get_user_details"):
            self.tools[name] = make_tool(name, "", {"order_id": {"type": "string"}, "reason": {"type": "string"}},
                                         self.handle, ["order_id"] if name != "get_user_details" else [])

    def handle(self, req, args):
        self.executed.append(args)
        return {"success": True, "action_status": "pending_confirmation"}

    def run(self):
        return asyncio.run(run_tool_loop(self.agent, self.req, [], self.tools, self.hooks,
                                         system="Retail", stop_check=lambda *_: False))


def test_feature_off_preserves_original_batch_and_skip(lib, monkeypatch):
    monkeypatch.delenv("ORDERWEAVE_SERVICE_V2")
    s = Script(lib, [call("load_skill", name=CANCEL), cancel(A)])
    answer = s.run()
    assert answer.tool_traces[-1]["skipped"] and not s.executed
    assert len(s.req.transcript[0]["assistant"]) == 2


def test_mixed_batch_reloads_policy_before_new_write_decision(lib):
    s = Script(lib, [call(READ, order_id=A), cancel(A)], [cancel(A)])
    out = s.run()
    assert out.tools_used == [READ, "load_skill", CANCEL]
    assert s.create.await_count == 3
    assert [entry["assistant"][0]["name"] for entry in s.req.transcript] == out.tools_used
    for step in s.req.transcript:
        assert len(step["assistant"]) == len(step["results"]) == 1
        assert step["assistant"][0]["id"] == step["results"][0]["tool_use_id"]
    context = s.create.await_args_list[1].kwargs
    assert "NOT executed" in context["system"]
    assert json.loads(context["messages"][-1]["content"][0]["content"])["policy_text"]
    assert not any(t.get("skipped") for t in out.tool_traces)


def test_proposed_write_is_not_replayed_after_skill_or_after_another_write(lib):
    s = Script(lib, [cancel(A), cancel(B)])
    assert s.run().tools_used == ["load_skill"]
    assert not s.executed
    s = Script(lib, [cancel(A), cancel(B)])
    s.req.loaded_skills = [CANCEL]
    assert s.run().tools_used == [CANCEL]
    assert s.executed == [cancel(A)["input"]]
    assert any(span.get("reason") == "needs_fresh_decision" for span in s.req.spans)


def test_wrong_skill_is_not_a_write_permit(lib):
    s = Script(lib, [call("load_skill", name="exchange_delivered_order")], [cancel(A)], [cancel(A)])
    out = s.run()
    assert out.tools_used == ["load_skill", "load_skill", CANCEL]
    assert out.tool_traces[1]["input"]["name"] == CANCEL
    assert len(s.executed) == 1


def test_tool_alias_and_guided_plan_use_declared_binding(lib):
    s = Script(lib, [call("load_skill", name=MODIFY)])
    assert s.run().tool_traces[0]["result"]["skill"] == "modify_pending_order"
    s = Script(lib)
    s.hooks.append(GuidedToolsHook())
    s.req.retail_guided = True
    s.req.retail_plan = [dict(kind="modify_items", status="open")]
    s.req.retail_pending = []
    s.req.message = "Please modify it."
    assert s.run().tool_traces[0]["input"]["name"] == "modify_pending_order"


@pytest.mark.parametrize("budget", ["max_read_only_rounds", "max_total_rounds"])
def test_each_read_is_a_budgeted_step(lib, budget):
    s = Script(lib, [call(READ, order_id=A), call(READ, order_id=B)])
    setattr(s.agent, budget, 1)
    with pytest.raises(LoopError, match=budget):
        s.run()
    assert s.executed == [{"order_id": A}] and len(s.req.transcript) == 1


def test_read_queue_stops_on_failure_and_rechecks_offered_tools(lib):
    class Hide(LoopHook):
        def pre_model(self, ctx, request):
            if ctx.req.transcript:
                request["tools"] = [s for s in request["tools"] if s["name"] != READ]
    s = Script(lib, [call(READ, order_id=A), call(READ, order_id=B)])
    s.hooks.append(Hide())
    assert s.run().tools_used == [READ] and s.executed == [{"order_id": A}]
    s = Script(lib, [call(READ), call(READ, order_id=B)])
    assert s.run().tool_traces[0]["not_executed"]
    assert not s.executed


def test_role_and_unknown_result_guards_remain_authoritative(lib):
    s = Script(lib, [cancel(A)])
    s.req.loaded_skills = [CANCEL]
    s.hooks = role_hooks()
    s.agent._is_primary = lambda req: False
    s.agent._supporting_read_only = lambda: {READ}
    assert s.run().tool_traces[0]["blocked_by"] == "primary_only"
    s = Script(lib, [cancel(A)], [cancel(B)])
    s.req.loaded_skills = [CANCEL]
    s.tools[CANCEL] = make_tool(CANCEL, "", s.tools[CANCEL].input_schema["properties"],
                                lambda *_: (_ for _ in ()).throw(TimeoutError("unknown commit")))
    assert s.run().tool_traces[-1]["blocked_by"] == "unknown_result"


def test_board_priority_and_legacy_hint_cannot_authorize_writes(lib, monkeypatch):
    class BadHint(LoopHook):
        def pre_model(self, ctx, request):
            ctx.state["verified_lookup_step"] = (CANCEL, cancel(B)["input"])
    s = Script(lib)
    s.req.service_board = {}
    s.hooks.append(BadHint())
    steps = iter([(READ, {"order_id": A}), None])
    monkeypatch.setitem(sys.modules, "agents.retail_service_v2", NS(next_verified_step=lambda *_: next(steps)))
    out = s.run()
    assert out.tools_used == [READ] and s.executed == [{"order_id": A}]
    assert sum(span["kind"] == "verified_action" for span in out.spans) == 1


def test_real_store_duplicate_preview_never_commits_same_turn(lib, tmp_path):
    if not SEED_PATH.exists():
        pytest.skip("Public seed required")
    store = RetailStore(tmp_path / "retail.db", SEED_PATH, language="en")
    session = ("local", "case")
    store.begin_turn(*session, require_classifier=True)
    snapshot = store.business_snapshot()
    uid = snapshot["orders"][A]["user_id"]
    assert store.find_user_by_email(*session, snapshot["users"][uid]["email"])["success"]
    s = Script(lib, [cancel(A), cancel(A)], [cancel(A)], [cancel(A)])
    s.req.skill_store = store
    s.req.retail_user_id = uid
    s.tools.update(retail_tools(store))
    out = s.run()
    assert out.tools_used[:2] == ["load_skill", CANCEL]
    assert store.business_snapshot() == snapshot
    pending, = store.active_pending(*session)
    assert pending["status"] == "prepared"
    assert not any(e["event_type"].endswith("_executed") for e in store.list_events(*session))


def test_serial_batch_drops_mixed_text_and_fills_every_result(lib):
    s = Script(lib, [dict(type="text", text="Already done."), call(READ, order_id=A), call(READ, order_id=B)])
    result = s.run()
    assert result.content == "done" and s.create.await_count == 2
    assert s.executed == [{"order_id": A}, {"order_id": B}]
    assert [step["assistant"][0]["id"] for step in s.req.transcript] == ["r0-1", "r0-2"]
    assert all(len(t["assistant"]) == len(t["results"]) == 1 for t in s.req.transcript)


def test_invalid_skill_result_cannot_unlock_write(lib):
    s = Script(lib, [cancel(A)], [cancel(A)])
    s.tools["load_skill"] = make_tool("load_skill", "", {"name": {"type": "string"}},
                                      lambda *_: {"success": True, "skill": "other", "playbook": "wrong"})
    result = s.run()
    assert result.tool_traces[-1]["blocked_by"] == "skill_gate"
    assert not s.executed and not s.req.retail_guard.get("loaded_skills")


def test_existing_confirmation_guard_survives_split_batch(lib):
    s = Script(lib, [cancel(A), cancel(B)], [cancel(B)])
    s.req.loaded_skills = [CANCEL]
    s.req.retail_pending = [dict(kind="cancel", args=cancel(B)["input"], status="displayed",
                                 confirmation_approved=True)]
    result = s.run()
    assert result.tool_traces[-1]["blocked_by"] == "same_turn_execution"
    assert s.executed == [cancel(A)["input"]]


def test_verified_action_cannot_skip_the_skill_gate(lib, monkeypatch):
    s = Script(lib)
    s.req.service_board = {}
    steps = iter([(CANCEL, cancel(A)["input"]), None])
    monkeypatch.setitem(sys.modules, "agents.retail_service_v2", NS(next_verified_step=lambda *_: next(steps)))
    result = s.run()
    assert result.tool_traces[0]["blocked_by"] == "skill_gate"
    assert not s.executed


def test_board_owner_replaces_legacy_order_index(lib, monkeypatch):
    from agents import retail_guidance
    s = Script(lib)
    s.req.retail_guided = True
    s.req.service_board = NS(owner="verified")
    s.req.message = "Which orders do I have?"
    monkeypatch.setattr(retail_guidance, "account_index", lambda *_: pytest.fail("duplicate account read"))
    request = {"tools": [{"name": name} for name in s.tools], "system": ""}
    ctx = NS(req=s.req, state={"account_index": "STALE-TEST-INDEX"}, spans=[])
    GuidedToolsHook().pre_model(ctx, request)
    assert "STALE-TEST-INDEX" not in request["system"] and not ctx.spans


def test_two_orders_independent_previews_then_confirmations(lib, tmp_path):
    if not SEED_PATH.exists():
        pytest.skip("Public seed required")
    from agents.retail_agent import RetailService
    from evaluation.harness.confirmation_demo import ApproveEverything
    store = RetailStore(tmp_path / "orders.db", SEED_PATH, language="en")
    scope = ("local", "case")
    turn = store.begin_turn(*scope, require_classifier=True)
    before = store.business_snapshot()
    uid = before["orders"][A]["user_id"]
    assert store.find_user_by_email(*scope, before["users"][uid]["email"])["success"]
    initial = Script(lib, [cancel(A), cancel(B)], [cancel(A)], [cancel(B)])
    initial.req.retail_user_id = uid
    initial.tools.update(retail_tools(store))
    out = initial.run()
    assert out.tools_used == ["load_skill", CANCEL, CANCEL]
    assert before == store.business_snapshot()
    pending = store.active_pending(*scope)
    assert {p["order_id"] for p in pending} == {A, B}
    for item in pending:
        assert store.mark_pending_displayed(*scope, item["op_id"], turn, False)
    store.save_visible_turn(*scope, turn, initial.req.message,
                            "\n".join([p["display_text"] for p in pending] + ["Please confirm both cancellations."]))
    reply = "Yes, please cancel both orders as shown."
    service = RetailService(store, agent=None, confirmation_client=ApproveEverything(), confirmation_model="offline")
    next_turn = asyncio.run(service._prepare_turn(reply, *scope))["turn"]
    follow = Script(lib, [cancel(A), cancel(B)], [cancel(B)])
    follow.req.retail_user_id = uid
    follow.req.loaded_skills = initial.req.retail_guard["loaded_skills"]
    follow.req.retail_pending = store.active_pending(*scope)
    follow.req.turn, follow.req.message = next_turn, reply
    follow.tools.update(retail_tools(store))
    assert follow.run().tools_used == [CANCEL, CANCEL]
    assert not store.active_pending(*scope)
    assert [e["order_id"] for e in store.list_events(*scope) if e["event_type"] == "cancel_executed"] == [A, B]
