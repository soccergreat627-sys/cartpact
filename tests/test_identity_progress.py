from types import SimpleNamespace as NS

import pytest
from agents.retail_guidance import account_index, can_reuse_plan, GuidedToolsHook
from agents.retail_identity import IdentityProgressHook


def context(verified=False):
    return NS(agent=NS(language="en"), state={}, spans=[], req=NS(
        message="I don't know which orders these are.", retail_user_id="user" if verified else None,
        retail_pending=[], publish_check=True, retail_guided=True, history=[],
        retail_skills=NS(bound_skills=lambda name: [name]),
        loaded_skills=[], skill_store=Fake(), user_id="client", conv_id="conv"))


class Fake:
    def bound_user_id(self, *session):
        return "user"

    def get_user_details(self, *session):
        return {"success": True, "user": {"user_id": "user", "orders": ["A", "B"],
                                          "email": "do-not-return@example.com"}}

    def get_order_details(self, client, conv, oid):
        return {"success": True, "order": {"user_id": "user", "order_id": oid, "status": "pending",
                "address": "sensitive", "items": [{"item_id": "one", "name": "T-shirt",
                    "options": {"material": "cotton" if oid == "A" else "polyester"}}]}}


def test_verified_once_with_name_zip_no_redundant_email_challenge():
    ctx = context()
    hook = IdentityProgressHook()
    draft = "I'm sorry, we need your email address to continue."
    assert not hook.pre_publish(ctx, draft, [])
    hook.post_tool(ctx, "find_user_id_by_name_zip", {}, {"success": False, "user_id": "user"})
    assert not hook.pre_publish(ctx, draft, [])
    hook.post_tool(ctx, "find_user_id_by_name_zip", {}, {"success": True, "user_id": "user"})
    assert "already authenticated" in hook.pre_publish(ctx, draft, [])
    msg = {"system": "stable prefix"}
    hook.pre_model(ctx, msg)
    assert msg["system"].startswith("stable prefix") and "VERIFIED" in msg["system"]
    assert not hook.pre_publish(ctx, "Please provide a new shipping address and ZIP code.", [])
    ctx.state["submitted"] = True
    assert not hook.pre_publish(ctx, draft, [])


def test_order_index_distinguishes_matching_products_and_limits_disclosure():
    text, n = account_index(Fake(), ("session", "one"))
    assert n == 2 and "cotton" in text and "polyester" in text
    assert "sensitive" not in text and "@" not in text
    assert account_index(Fake(), ("session", "one"), max_orders=1) == (None, 0)
    assert account_index(Fake(), ("session", "one"), max_chars=5) == (None, 2)


def test_index_never_shows_a_partial_result_or_another_account():
    store = Fake()
    original = store.get_order_details
    def fetch(c, v, oid):
        result = original(c, v, oid)
        if oid == "B":
            result["order"]["user_id"] = "another user"
        return result
    store.get_order_details = fetch
    assert account_index(store, ("c", "v")) == (None, 2)
    store.bound_user_id = lambda *a: None
    assert account_index(store, ("c", "v")) == (None, 0)


def test_skills_restrict_advertisement_and_index_stops_after_mutation():
    ctx = context(True)
    def prepare():
        names = ("get_order_details", "get_user_details", "load_skill", "find_user_id_by_email",
                 "cancel_pending_order")
        req = {"tools": [{"name": n} for n in names], "system": "policy"}
        GuidedToolsHook().pre_model(ctx, req)
        return [t["name"] for t in req["tools"]], req["system"]
    offered, system = prepare()
    assert "cancel_pending_order" in offered and "find_user_id_by_email" not in offered
    assert "load_skill" in system
    assert "cotton" in system and "polyester" in system
    ctx.state["loaded_skills"] = ["cancel_pending_order"]
    offered, system = prepare()
    assert "cancel_pending_order" in offered and len(ctx.spans) == 1
    ctx.state["submitted"] = True
    assert "cotton" not in prepare()[1]
    ctx.req.retail_guided = False
    assert prepare()[1] == "policy"


@pytest.mark.parametrize("message,allowed", [
    ("Please cancel order #W1234567.", True), ("I want to return item #W1234567", True),
    ("Don't cancel order #W1234567", False), ("Only cancel order #W1234567 if free", False),
    ("Cancel order #W1234567 and transfer to a human", False), ("Can I cancel order #W1234567?", False),
    ("Cancel order #W1234567 and #W1111111", False), ("Cancel order #W1234567; it was a mistake", False),
])
def test_intent_reuse_has_no_authorization_effect(message, allowed):
    kind = "return" if "return" in message.lower() else "cancel"
    goal = {"status": "open", "kind": kind, "turn": 3, "quote": kind}
    update = dict(accepted=["add"], rejected=[])
    assert can_reuse_plan(message, update, [goal], 3, []) == allowed
    assert not can_reuse_plan(message, update, [goal], 3, ["pending"])
    assert not can_reuse_plan(message, update, [goal], 4, [])
    assert not can_reuse_plan(message, update, [goal, goal], 3, [])
    assert goal["status"] == "open"


@pytest.mark.parametrize("message,block", [
    ("Could you check whether it has already been returned?", True),
    ("Can you confirm the change was processed?", True),
    ("Is the refund already issued?", True),
    ("订单是不是已经取消了？", True),
    ("Yes, go ahead and cancel. How will I know when it has been processed?", False),
    ("Please submit this return now", False),
])
def test_status_questions_are_not_new_permissions(message, block):
    from agents.retail_confirmation import _approval_conflict
    assert bool(_approval_conflict(message, "", 1)) is block


@pytest.mark.parametrize("message,expect", [
    ("Go ahead. I withdraw my approval.", {"p", "q"}),
    ("Yes to both. I retract that instruction for #W22222.", {"q"}),
    ("同意两笔。我撤回刚才的授权。", {"p", "q"}),
    ("Cancel both and explain the next steps.", set()),
])
def test_late_withdrawal_does_not_grant_permission(message, expect):
    from agents.retail_confirmation import _conflicting_actions
    assert _conflicting_actions(message, [{"op_id": "p", "order_id": "#W11111"},
                                          {"op_id": "q", "order_id": "#W22222"}]) == expect


def test_lookup_reuses_ordinary_tool_pipeline_only_after_verification_prompt():
    ctx = context()
    ctx.req.history = [{"role":"assistant","content":"Please provide your email or full name and ZIP code."}]
    ctx.req.message = "My name is Andre Smith and my zip code is 98193."
    offered = ["get_order_details", "get_user_details", "find_user_id_by_name_zip", "load_skill"]
    req = {"tools": [{"name": n} for n in offered], "system": "policy"}
    GuidedToolsHook().pre_model(ctx, req)
    name, args = ctx.state.pop("verified_lookup_step")
    assert name == "find_user_id_by_name_zip" and args == {"first_name":"Andre", "last_name":"Smith", "zip_code":"98193"}
    GuidedToolsHook().pre_model(ctx, req)
    assert "verified_lookup_step" not in ctx.state


def test_text_cannot_be_executed_as_a_tool():
    hook = GuidedToolsHook()
    pseudo = 'cancel_pending_order {"order_id": "#W0000001"}'
    assert hook.pre_publish(context(), pseudo, [])
    assert "cancel_pending_order" not in hook.final_text(pseudo)
