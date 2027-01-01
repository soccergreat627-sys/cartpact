"""No external requests. Validate both wire behavior and experiment identity."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from agents.semantic_plan import Turn, parse
from core.model_io import capabilities, decode_object, json_options
from core.openai_chat import OpenAIChatClient
from evaluation.harness import config, run


@pytest.fixture
def chat(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "HARNESS_USER_MODEL", "HARNESS_JUDGE_MODEL",
                 "HARNESS_AUX_MODEL", "HARNESS_PRICING_TABLE", "CARTPACT_JSON_MODE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://chat.invalid/v1/")
    monkeypatch.setenv("CARTPACT_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "fixture-2026")


@pytest.mark.parametrize("wrap", ["{}", "Here is the result:\n{}\nDone.",
                                  "```json\n{}\n```", "answer\n```JSON\n{}\n```\nend"])
def test_decode_wrapped_one_object(wrap):
    result = {"nested": {"value": '}{ "quotes" [ and ]'}}
    assert decode_object(wrap.format(json.dumps(result))) == result


@pytest.mark.parametrize("bad", [
    '[{"intent":"approve"}]', '{"a":1} {"b":2}', '{"a":{"x":1,"x":2}}',
    'garbage', '{"bad":{"intent":"approve"}', '{"a": 1e999}', '{"a":NaN}',
    '{}\n```json\n{}\n```', '{}[]', '"{\\"intent\\": 1}"',
])
def test_no_ambiguous_or_nonfinite_output(bad):
    with pytest.raises(ValueError):
        decode_object(bad)


@pytest.mark.parametrize("mode, enabled", [("auto", True), ("off", False), ("on", True)])
def test_semantic_wire_contract(chat, monkeypatch, mode, enabled):
    monkeypatch.setenv("CARTPACT_JSON_MODE", mode)
    assert not capabilities("fixture-2026").scoped_cancellations

    def handler(request):
        assert str(request.url) == "https://chat.invalid/v1/chat/completions"
        assert request.headers["authorization"] == "Bearer fixture-only"
        body = json.loads(request.content)
        assert body["model"] == "fixture-2026"
        assert body.get("response_format") == ({"type":"json_object"} if enabled else None)
        assert "extra_body" not in body
        return httpx.Response(200, json=dict(model=body["model"],
            choices=[dict(finish_reason="stop", message=dict(content='Result:\n```json\n{"intent":"read"}\n```'))],
            usage=dict(prompt_tokens=25, completion_tokens=8)))

    async def check():
        client = OpenAIChatClient({"fixture-2026"}, transport=httpx.MockTransport(handler))
        try:
            result = await parse(client, "fixture-2026", "JSON only", {}, Turn)
            assert result.intent == "read" and result.tasks == []
            with pytest.raises(ValueError, match="Unconfigured"):
                await client.messages.create(model="other")
        finally:
            await client.close()

    asyncio.run(check())


def test_tool_calls_and_response_pin(chat):
    def handle(request):
        body = json.loads(request.content)
        assert "response_format" not in body
        assert body["tools"][0]["function"]["name"] == "lookup"
        call = dict(type="function", id="call-1", function=dict(name="lookup", arguments='{"sku":"12"}'))
        return httpx.Response(200, json=dict(model="fixture-2026",
            choices=[dict(finish_reason="tool_calls", message=dict(content=None, tool_calls=[call]))],
            usage=dict(prompt_tokens=20, completion_tokens=10)))

    async def check():
        client = OpenAIChatClient({"fixture-2026", "judge"}, transport=httpx.MockTransport(handle))
        payload = dict(messages=[dict(role="user", content="hello")], max_tokens=50,
                       tools=[dict(name="lookup", input_schema={"type":"object"})])
        try:
            response = await client.create(model="fixture-2026", **payload)
            assert response.stop_reason == "tool_use" and response.model == "fixture-2026"
            assert response.content[0]["input"] == {"sku":"12"} and response.usage.input_tokens == 20
            with pytest.raises(ValueError, match="Unexpected response model"):
                await client.create(model="judge", **payload)
        finally:
            await client.close()

    asyncio.run(check())


@pytest.mark.parametrize("profile", ["semantic", "classic", "v10"])
def test_run_metadata_and_no_cross_profile_resume(chat, monkeypatch, tmp_path, profile):
    monkeypatch.setenv("CARTPACT_PROFILE", profile)
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setattr(run, "load_suite", lambda _: SimpleNamespace(
        tasks_path=tmp_path / "cases", digest=lambda: "fixed", task_ids=["1"]))
    monkeypatch.setattr(run, "git_commit", lambda: "test")
    args = SimpleNamespace(run_id="offline", profile="plan-multi", trials=1, budget_cny=1,
                           limit=0, only="", suite="fixture")
    plan = run.make_plan(args, tmp_path)
    assert plan["controller"] == profile and plan["provider"] == "openai"
    assert plan["model"] == "fixture-2026" and plan["json_object"]
    assert "fixture-only" not in json.dumps(plan)
    monkeypatch.setenv("CARTPACT_PROFILE", "classic" if profile == "semantic" else "semantic")
    with pytest.raises(SystemExit, match="run-id"):
        run.make_plan(args, tmp_path)


@pytest.mark.parametrize("url", ["", "http://remote.invalid", "https://key@host.invalid/v1",
                                  "https://chat.invalid/v1?api_key=x"])
def test_never_forward_a_key_to_an_invalid_origin(chat, monkeypatch, url):
    monkeypatch.setenv("OPENAI_BASE_URL", url)
    with pytest.raises(ValueError):
        config.model_settings()


def test_separate_keys_models_and_explicit_modes(chat, monkeypatch):
    monkeypatch.setenv("HARNESS_JUDGE_MODEL", "judge")
    with pytest.raises(ValueError, match="HARNESS_PRICING_TABLE"):
        config.model_settings()
    monkeypatch.setenv("HARNESS_PRICING_TABLE", json.dumps({m:dict(input_cny_per_mtok=1,
        output_cny_per_mtok=2) for m in ("judge", "fixture-2026")}))
    assert config.model_settings()["judge_model"] == "judge"
    monkeypatch.setenv("CARTPACT_JSON_MODE", "wrong")
    with pytest.raises(ValueError, match="CARTPACT_JSON_MODE"):
        json_options("fixture-2026")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "wrong-provider")
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        config.model_settings()
