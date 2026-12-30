"""Field substitutions are routing probes, not independent customer episodes."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents.agent_orchestrator import AgentOrchestrator, AgentType, Request
from core.intent_recognizer import IntentCategory, IntentRecognizer
from evaluation.harness import config


def _router(retail=True):
    router = object.__new__(AgentOrchestrator)
    router.retail_mode = retail
    router.retail_support_enabled = False
    router.language = "en"
    router._pool = {role: [object()] for role in AgentType}
    response = SimpleNamespace(content=[SimpleNamespace(type="text", text='{"intent":"refund","confidence":0.97}')])
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(return_value=response)))
    router._intent_recognizer = IntentRecognizer(client=client, model="offline", retail_mode=retail, language="en")
    return router


def _base():
    replay = config.ROOT / "web" / "replays" / "01-cancel-order.jsonl"
    return next(row["message"] for line in replay.read_text("utf-8").splitlines()
                if line and (row := json.loads(line))["type"] == "turn_start")


def test_fixed_intent_field_scan():
    seed = json.loads(config.SEED_PATH.read_text(encoding="utf-8"))
    base = _base()
    router = _router()
    extract = router._intent_recognizer._extract_entities
    cases = {
        "order": [base.replace("#W8770097", oid) for oid in seed["orders"]],
        "zip": [base.replace("75277", str(user["address"]["zip"])) for user in seed["users"].values()],
        "money": [base + " The item cost 500 USD."],
        "error": [base + suffix for suffix in (" I see HTTP 500.", " Login error 401.", " My app crashes.")],
        "negation": [base + " My login works fine."],
        "counterexample": [base + " The login was fine yesterday but today I see HTTP 500."],
    }
    assert "#W8770097" in base and "75277" in base

    async def check(message):
        req = Request(message=message, user_id="u", conv_id="c", intent=IntentCategory.REFUND,
                      intent_group="billing", intent_confidence=.97, entities=extract(message))
        decision = await router.prepare_route(req)
        assert req.message == message and decision.primary_agent == AgentType.BILLING
        return int(AgentType.TECHNICAL in decision.supporting_agents)

    async def scan():
        return {key: (len(messages), sum([await check(m) for m in messages])) for key, messages in cases.items()}

    counts = asyncio.run(scan())
    print("field count / Technical selected", counts)
    assert counts == dict(order=(1000, 0), zip=(500, 0), money=(1, 0), error=(3, 3),
                          negation=(1, 0), counterexample=(1, 1))


@pytest.mark.parametrize("suffix", [
    "My item was $500.", "401 USD", "Paid €500.00.", "USD 401", "退款金额为500元。", "邮编 40123",
    "The 500 units cost 401.", "Order #W5004010.", "No login issues.", "My login works fine.",
    "没有登录问题，登录正常。", "No errors, I can log in.", "Item 401500.",
])
def test_no_technical_score_or_candidate_for_non_error_context(suffix):
    router = _router()
    recognizer = router._intent_recognizer
    message = "Please cancel #W8799999. " + suffix
    req = Request(message=message, user_id="u", conv_id="c")
    decision = asyncio.run(router.prepare_route(req))
    assert req.intent == IntentCategory.REFUND
    assert decision.primary_agent == AgentType.BILLING and decision.supporting_agents == []
    expected_ids = ["W8799999", "W5004010"] if "#W5004010" in suffix else ["W8799999"]
    assert req.message == message and req.entities["order_id"] == expected_ids
    assert not req.entities["error_code"]
    assert not recognizer._pattern_recognize(message)["intent"].value.startswith("technical")
    assert router._domain_scores(req)[AgentType.TECHNICAL] == 0
    assert AgentType.TECHNICAL not in router._collaboration_targets(req)
    recognizer.client.messages.create.assert_awaited_once()


@pytest.mark.parametrize("message,codes", [
    ("I get HTTP 500 on checkout. It cost $401.", ["500"]), ("Can't log in", []),
    ("Login error 401", ["401"]), ("My app crashes", []), ("页面报500错误", ["500"]),
    ("My login is not working", []), ("登录报401，订单#W5004010", ["401"]),
    ("登录昨天正常，但今天报 401", ["401"]), ("订单#W5004010，登录失败", []),
    ("My login works fine, but I see HTTP 503.", ["503"]),
    ("What are the technical specifications?", []), ("请问商品技术规格？", []),
])
def test_positive_cues_survive_amounts_and_negation(message, codes):
    router = _router()
    req = Request(message=message, user_id="u", conv_id="c")
    decision = asyncio.run(router.prepare_route(req))
    assert req.entities["error_code"] == codes
    assert decision.primary_agent == AgentType.BILLING
    assert AgentType.TECHNICAL in decision.supporting_agents
    assert router._domain_scores(req)[AgentType.TECHNICAL] > 0


def test_non_retail_keeps_original_code_only_support():
    router = _router(retail=False)
    recognizer = router._intent_recognizer
    req = Request(message="401", user_id="u", conv_id="c", entities=recognizer._extract_entities("401"))
    assert recognizer._pattern_recognize("401")["intent"] == IntentCategory.TECHNICAL_LOGIN
    assert req.entities["error_code"] == ["401"]
    assert router._domain_scores(req)[AgentType.TECHNICAL] == 0.38
    assert AgentType.TECHNICAL in router._collaboration_targets(req)
