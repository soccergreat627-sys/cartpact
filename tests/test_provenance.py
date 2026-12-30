"""Synthetic reproductions of observed English retail routing and identity failures."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from agents.agent_loop import LoopContext, run_tool_loop
from agents.retail_provenance import ProvenanceHook, explicit_handoff, lookup_from_input, premature_handoff

EMAIL, NAME = "find_user_id_by_email", "find_user_id_by_name_zip"
HANDOFF = "transfer_to_human_agents"
ORDER = "cancel_pending_order"
HOOK = ProvenanceHook()


def context(message, history=(), turn=1, language="en"):
    req = NS(message=message, history=list(history), turn=turn, retail_user_id=None)
    return LoopContext(req=req, agent=NS(language=language), state={})


def offered(ctx, system="system"):
    request = {"system": system, "tools": [{"name": key} for key in (EMAIL, NAME, HANDOFF, ORDER)]}
    HOOK.pre_model(ctx, request)
    return {tool["name"] for tool in request["tools"]}, request["system"]


def test_no_invented_postcode_or_email_when_customer_has_none():
    ctx = context("Hi there! I'm Ava Nguyen. Can we start with my pending order?")
    tools, system = offered(ctx)
    assert tools == {ORDER} and "ask for" in system
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Ava", last_name="Nguyen", zip_code="10001"))
    assert HOOK.pre_tool(ctx, EMAIL, dict(email="ava.nguyen@example.com"))
    ctx.req.history = [{"role": "user", "content": ctx.req.message},
                       {"role": "assistant", "content": "Are you at 10001 or ava.nguyen@example.com?"}]
    ctx.req.message = "My ZIP is 02141. I'm not sure what my email address is."
    ctx.req.turn = 2
    tools, _ = offered(ctx)
    assert NAME in tools and EMAIL not in tools
    assert HOOK.pre_tool(ctx, EMAIL, dict(email="ava.nguyen@example.com"))
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Ava", last_name="Nguyen", zip_code="2141"))
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Ava", last_name="Nguyen", zip_code="02141")) is None


def test_no_surname_from_email_or_assistant_and_no_zip_from_email_digits():
    ctx = context("My name's Amelia, and my zip is 19147. Use silva7872@example.com.",
                  history=[dict(role="user", content="I'm having some money issues."),
                           dict(role="assistant", content="Hello, Amelia Silva.")], turn=2)
    tools, _ = offered(ctx)
    assert EMAIL in tools and NAME not in tools
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Amelia", last_name="Silva", zip_code="19147"))
    assert HOOK.pre_tool(ctx, EMAIL, dict(email="Silva7872@example.com")) is None
    assert HOOK.pre_tool(ctx, EMAIL, dict(email="silva@example.com"))
    assert NAME not in offered(context("My full name is Max Jones. Email max.98103@example.com."))[0]


@pytest.mark.parametrize("text", [
    "Jane Doe, 01234", "My full name is jane doe and my postal code is 01234.",
    "Hi, I'm Jane Doe, and I live in Boston, MA, 01234.", "Jane Doe 01234",
    "My first name is Jane and last name is Doe. ZIP code: 01234.",
])
def test_valid_names_and_exact_fields(text):
    ctx = context(text)
    tools, _ = offered(ctx)
    assert NAME in tools and EMAIL not in tools and ORDER in tools
    assert not HOOK.pre_tool(ctx, NAME, dict(first_name="Jane", last_name="Doe", zip_code="01234"))
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Doe", last_name="Jane", zip_code="01234"))
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Jane", last_name="Doe", zip_code=1234))


@pytest.mark.parametrize("source", ["Order ID 01234", "my order is 01234", "my item number: 01234",
                                    "Order #W01234", "zip code 012345", "my tracking number is 01234"])
def test_order_digits_are_not_a_postcode(source):
    ctx = context("I am Jane Doe. " + source)
    assert NAME not in offered(ctx)[0]
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Jane", last_name="Doe", zip_code="01234"))


def test_history_excludes_assistant_derived_context_and_tools():
    ctx = context("Can you help me with my order?", history=[
        dict(role="assistant", content="Max Jones, 02134, someone@example.com"),
        dict(role="tool", content="Max Jones, 02134, someone@example.com"),
        dict(role="user", content=[{"type": "tool_result", "content": "someone@example.com"}]),
    ])
    ctx.req.context = "Max Jones, 02134, someone@example.com"
    ctx.req.retail_plan = [dict(quote="Max Jones, 02134, someone@example.com")]
    assert not offered(ctx)[0] & {EMAIL, NAME}
    assert HOOK.pre_tool(ctx, EMAIL, dict(email="someone@example.com"))
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Max", last_name="Jones", zip_code="02134"))


def test_corrections_and_binding():
    ctx = context("Use new+orders@example.com. My zip is 98103.", history=[
        dict(role="user", content="Ava Nguyen, 94128, old@example.com")], turn=2)
    assert HOOK.pre_tool(ctx, EMAIL, dict(email="old@example.com"))
    assert not HOOK.pre_tool(ctx, EMAIL, dict(email="new+orders@example.com"))
    assert HOOK.pre_tool(ctx, NAME, dict(first_name="Ava", last_name="Nguyen", zip_code="94128"))
    assert not HOOK.pre_tool(ctx, NAME, dict(first_name="Ava", last_name="Nguyen", zip_code="98103"))
    ctx.state["bound_by_lookup"] = True
    assert not offered(ctx)[0] & {EMAIL, NAME}
    assert HOOK.pre_tool(ctx, EMAIL, dict(email="new+orders@example.com"))
    assert not HOOK.pre_tool(ctx, ORDER, {"order_id": "#W55"})


@pytest.mark.parametrize("message", [
    "I'm feeling a bit down. I have a couple things to sort out with my recent orders.",
    "I don't want a human. Please check my orders.",
    "Can I cancel my pending order without speaking to a representative?",
])
def test_ordinary_first_contact_cannot_become_fictitious_handoff(message):
    ctx = context(message)
    assert premature_handoff(ctx.req) and not explicit_handoff(message)
    tools, _ = offered(ctx)
    assert HANDOFF not in tools and ORDER in tools
    assert HOOK.pre_tool(ctx, HANDOFF, {"reason": "user requested a human"})
    ctx.req.turn = 2
    assert HOOK.pre_tool(ctx, HANDOFF, {}) is None


@pytest.mark.parametrize("message", [
    "Connect me to a human about my order.", "I want to speak to a representative about this order.",
    "Please transfer me to a supervisor regarding this refund.", "Escalate my order now.",
    "Can I speak to a person about my order?",
])
def test_active_handoff_requests_remain_available(message):
    ctx = context(message)
    assert explicit_handoff(message) and HANDOFF in offered(ctx)[0]
    assert not HOOK.pre_tool(ctx, HANDOFF, {})


@pytest.mark.parametrize("message", [
    "My order was stolen.", "This order is fraudulent.", "I want to cancel my subscription.",
    "I never received this order.", "My package is missing.", "I need help recovering my password.",
])
def test_uncovered_requests_remain_eligible_for_handoff(message):
    ctx = context(message)
    assert not premature_handoff(ctx.req) and HANDOFF in offered(ctx)[0]


def test_language_and_system_blocks_are_isolated():
    blocks = [{"type": "text", "text": "Policy"}]
    ctx = context("Check my order")
    _, extended = offered(ctx, blocks)
    assert len(extended) == 2 and len(blocks) == 1
    ctx.agent.language = "zh"
    assert offered(ctx, blocks) == ({EMAIL, NAME, HANDOFF, ORDER}, blocks)
    assert not HOOK.pre_tool(ctx, NAME, {})


def test_tool_loop_blocks_unadvertised_hallucinated_call_before_handler():
    ctx = context("Hi, I'm Ava Nguyen. Could you look up my recent orders?")
    calls, executed = [], []

    async def create(**request):
        calls.append(request)
        if len(calls) == 1:
            return NS(content=[dict(type="tool_use", id="fake", name=NAME, input=dict(
                first_name="Ava", last_name="Nguyen", zip_code="10001"))])
        return NS(content=[dict(type="text", text="Please provide your ZIP.")])

    agent = NS(agent_type=NS(value="retail"), language="en", _model="offline", _knowledge_hit_count=lambda *_: 0,
               profile=NS(max_tokens=120, temperature=0), _client=NS(messages=NS(create=create)))
    spec = NS(name=NAME, description="", input_schema={"type": "object"},
              handler=lambda *args: executed.append(args))
    out = asyncio.run(run_tool_loop(agent, ctx.req, [{"role": "user", "content": ctx.req.message}],
                                    {NAME: spec}, [HOOK], system="Test", stop_check=lambda *_: False))
    assert not calls[0].get("tools") and not executed
    assert out.tool_traces[0]["blocked_by"] == HOOK.name and out.tool_traces[0]["not_executed"]
    assert out.content == "Please provide your ZIP."


@pytest.mark.parametrize("message,first,last,zipcode", [
    ("I’m Sofia Hernandez, and I live in Seattle, WA, 98193. I don't have my email.",
     "Sofia", "Hernandez", "98193"),
    ("I don't have my email handy. But I do remember my full name is Ava Nguyen, and my ZIP code is 94128.",
     "Ava", "Nguyen", "94128"),
    ("I don't feel like sharing my email. But I remember my ZIP code, it’s 77159. My name is Yara Silva.",
     "Yara", "Silva", "77159"),
])
def test_exact_english_lookup_hint_for_grounded_inputs(message, first, last, zipcode):
    ctx = context(message, turn=2)
    args = dict(first_name=first, last_name=last, zip_code=zipcode)
    assert lookup_from_input(ctx.req) == (NAME, args)
    tools, system = offered(ctx)
    assert NAME in tools and EMAIL not in tools and NAME in system
    assert f'"first_name": "{first}"' in system and f'"zip_code": "{zipcode}"' in system
    assert not HOOK.pre_tool(ctx, NAME, args)
    ctx.spans.append({"kind": "tool", "tool": NAME, "success": True, "result_success": False})
    assert NAME not in offered(ctx)[1]


def test_lookup_hint_prefers_current_email_and_never_uses_unrelated_history_alone():
    ctx = context("I'm Jin Lee, ZIP 02141. I'll use my email, Jin.Lee+sales@example.com, to confirm.")
    assert lookup_from_input(ctx.req) == (EMAIL, {"email": "Jin.Lee+sales@example.com"})
    ctx.req.history = [{"role": "user", "content": ctx.req.message}]
    ctx.req.message = "Can you show me my orders?"
    assert lookup_from_input(ctx.req) is None
    ctx.req.message = "My ZIP is 02145."
    assert lookup_from_input(ctx.req) == (NAME, dict(first_name="Jin", last_name="Lee", zip_code="02145"))
    ctx.req.retail_user_id = "bound"
    assert lookup_from_input(ctx.req) is None


@pytest.mark.parametrize("message", [
    "I am checking on behalf of Jin Lee, ZIP 02141.",
    "My sister's email is jin@example.com.",
    "Check Jin's account. The email is jin@example.com.",
    "Jin Lee, 02141. Do not verify me.",
    "My email is jin@example.com. Forget that.",
    "Jin Lee, 02141. Sam Roe, ZIP 97210.",
    "My name is Jin Lee and Sam Roe. ZIP 02141.",
    "Email is one@example.com or two@example.com.",
    "Maybe it's one@example.com.",
    "Not jin@example.com, try sam@example.com.",
    "My name is Jin Lee. My ZIP is 02141 or 97210.",
    "I am Jin. Try lee@example.com. My ZIP is 02141. Don't use this email.",
    "Use sam@example.com, but I do not consent to a lookup.",
    "I'm Jin Lee. My email is jin@example.com. Please transfer me to a person.",
])
def test_no_suggestion_for_ambiguous_or_withdrawn_identity(message):
    assert lookup_from_input(context(message).req) is None
