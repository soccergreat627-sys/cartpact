"""Offline contract tests for the GLM Messages transport and shared experiment meter."""
import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from unittest.mock import AsyncMock

import httpx
import pytest

from core.glm_chat import BASE, JSON_OUTPUT, MODEL, GLMChatClient, GLMError
from evaluation.harness.glm_meter import Meter


SENTINEL = "mock-only-never-a-real-credential"
LIMIT = Meter.RESERVE
DEFAULT = dict(model=MODEL, max_tokens=128, messages=[dict(role="user", content="hello")])


def call(name="read_order", ref="a", args='{"id":"W123","count":2}'):
    return dict(id=ref, type="function", function=dict(name=name, arguments=args))


def reply(text="Ready", *, finish="stop", calls=None, usage=None):
    message = dict(role="assistant", content=text)
    if calls is not None:
        message["tool_calls"] = calls
    return dict(id="test-response", model=MODEL, choices=[dict(message=message, finish_reason=finish)],
                usage=usage if usage is not None else dict(prompt_tokens=12, completion_tokens=5, total_tokens=17))


def send(handler, meter=None, **kwargs):
    async def run():
        client = GLMChatClient(SENTINEL, meter=meter, transport=httpx.MockTransport(handler))
        try:
            return await client.messages.create(**{**DEFAULT, **kwargs})
        finally:
            await client.close()
    return asyncio.run(run())


def rows(meter):
    with closing(sqlite3.connect(meter.path)) as db:
        return db.execute("SELECT label, status, input, output, reserved FROM usage ORDER BY id").fetchall()


@pytest.fixture
def book(tmp_path):
    return Meter(tmp_path / "usage.sqlite", "lab", token_cap=2 * LIMIT)


def test_messages_roundtrip_with_two_function_calls(book, caplog):
    schema = {"type": "object", "properties": {"id": {"type": "string"}}}
    tools = [dict(name="read_order", description="Read", input_schema=schema),
             dict(name="get_product", input_schema=schema)]
    messages = [
        dict(role="user", content="查两个对象"),
        dict(role="assistant", content=[
            dict(type="text", text="Checking"),
            dict(type="tool_use", id="old-a", name="read_order", input={"id": "订单1"}),
            dict(type="tool_use", id="old-b", name="get_product", input={"id": "2"}),
        ]),
        dict(role="user", content=[
            dict(type="tool_result", tool_use_id="old-b", content=[dict(type="text", text="item")]),
            dict(type="tool_result", tool_use_id="old-a", content="order"),
            dict(type="text", text="Please continue."),
        ]),
    ]

    def respond(request):
        assert request.method == "POST" and str(request.url) == BASE + "/chat/completions"
        assert request.headers["authorization"] == "Bearer " + SENTINEL
        assert SENTINEL.encode() not in request.content and SENTINEL not in str(request.url)
        body = json.loads(request.content)
        assert body["temperature"] == 0.25 and body["max_tokens"] == 128 and not body["stream"]
        assert body["model"] == MODEL and body["stop"] == ["END"]
        assert "response_format" not in body and "extra_body" not in body
        assert body["tool_choice"] == "auto"
        assert body["tools"] == [
            {"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                               "parameters": schema}} for t in tools]
        system, user, model, item, order, followup = body["messages"]
        assert system == {"role": "system", "content": "rules\npolicy"} and user == messages[0]
        assert model["content"] == "Checking" and model["role"] == "assistant"
        assert [(t["id"], t["function"]["name"], json.loads(t["function"]["arguments"]))
                for t in model["tool_calls"]] == [("old-a", "read_order", {"id": "订单1"}),
                                                  ("old-b", "get_product", {"id": "2"})]
        assert item == dict(role="tool", tool_call_id="old-b", content="item")
        assert order == dict(role="tool", tool_call_id="old-a", content="order")
        assert followup == dict(role="user", content="Please continue.")
        return httpx.Response(200, json=reply("Next", finish="tool_calls", calls=[
            call(), call("get_product", "b", '{"id":"灯","options":[1,true,null]}')]))

    result = send(respond, book, messages=messages, tools=tools, temperature=.25, stop_sequences=["END"],
                  system=[dict(type="text", text="rules"), dict(type="text", text="policy")],
                  extra_body={"thinking": {"type": "disabled"}})
    assert result.id == "test-response" and result.model == MODEL and result.stop_reason == "tool_use"
    assert result.content == [
        dict(type="text", text="Next"),
        dict(type="tool_use", name="read_order", id="a", input={"id": "W123", "count": 2}),
        dict(type="tool_use", name="get_product", id="b", input={"id": "灯", "options": [1, True, None]}),
    ]
    assert (result.usage.input_tokens, result.usage.output_tokens) == (12, 5)
    assert rows(book) == [("lab", "ok", 12, 5, 17)]
    assert SENTINEL not in caplog.text and SENTINEL.encode() not in book.path.read_bytes()


def test_json_mode_is_local_to_judge_context():
    seen = []

    def respond(request):
        seen.append(json.loads(request.content).get("response_format"))
        return httpx.Response(200, json=reply([dict(type="text", text="{}")]))

    token = JSON_OUTPUT.set(True)
    try:
        judge = send(respond)
    finally:
        JSON_OUTPUT.reset(token)
    normal = send(respond)
    assert seen == [{"type": "json_object"}, None]
    assert judge.content == normal.content == [dict(type="text", text="{}")]
    assert normal.stop_reason == "end_turn"


@pytest.mark.parametrize("payload", [
    {"model": "other"}, {"messages": [dict(role="tool", content="bad")]},
    {"messages": [dict(role="user", content=[{"type": "tool_use"}])]},
    {"messages": [dict(role="assistant", content=[{"type": "image"}])]},
])
def test_unsupported_input_is_rejected_before_reserving_or_sending(book, payload):
    with pytest.raises(GLMError):
        send(lambda _: pytest.fail("Unexpected request"), book, **payload)
    assert rows(book) == []


def test_text_truncation_and_tool_only_response():
    text = send(lambda _: httpx.Response(200, json=reply("partial", finish="length")))
    assert text.stop_reason == "max_tokens" and text.content == [dict(type="text", text="partial")]
    tool = send(lambda _: httpx.Response(200, json=reply(None, finish="tool_calls", calls=[call()])))
    assert tool.stop_reason == "tool_use" and len(tool.content) == 1


@pytest.mark.parametrize("data", [
    reply(None, finish="length", calls=[call()]), reply(None, finish="tool_calls", calls=[]),
    reply(None, finish="tool_calls", calls=[call(args="bad json")]),
    reply(None, finish="tool_calls", calls=[call(args="[]")]),
    reply(None, finish="tool_calls", calls=[call(args='{"amt":NaN}')]),
    reply(None, finish="tool_calls", calls=[call(args='{"amt":Infinity}')]),
    reply(None, finish="tool_calls", calls=[call(args='{"amt":1e800}')]),
    reply(None, finish="tool_calls", calls=[call(args='{"data":{"id":1,"id":2}}')]),
    dict(reply(), choices=[]), dict(reply(), choices=reply()["choices"] * 2),
    reply(None, finish="tool_calls", calls=[call(), call()]),
    reply(None, finish="tool_calls", calls=[call(ref="")]),
    reply(None, finish="tool_calls", calls=[call(name="")]),
    reply(None, finish="tool_calls", calls=[dict(call(), type="other")]),
    reply(""), reply("blocked", finish="content_filter"), dict(reply(), model="other"),
])
def test_do_not_return_invalid_calls_but_account_for_reported_usage(book, data):
    with pytest.raises(GLMError):
        send(lambda _: httpx.Response(200, json=data), book)
    assert rows(book) == [("lab", "ok", 12, 5, 17)]


@pytest.mark.parametrize("usage", [
    {}, dict(prompt_tokens=True, completion_tokens=2), dict(prompt_tokens=3, completion_tokens=False),
    dict(prompt_tokens=0, completion_tokens=1), dict(prompt_tokens=1, completion_tokens=-1),
    dict(prompt_tokens=4, completion_tokens=5, total_tokens=10),
    dict(prompt_tokens=LIMIT, completion_tokens=1),
])
def test_bad_usage_retains_the_full_global_reservation(book, usage):
    with pytest.raises(RuntimeError, match="Invalid GLM usage"):
        send(lambda _: httpx.Response(200, json=reply(usage=usage)), book)
    assert rows(book) == [("lab", "reserved", None, None, LIMIT)]


@pytest.mark.parametrize("status", [307, 401, 503, None])
def test_error_redaction_no_redirect_and_no_implicit_replay(book, status, caplog):
    urls = []

    def respond(request):
        urls.append(str(request.url))
        if status is None:
            raise httpx.ReadTimeout("synthetic failure " + SENTINEL, request=request)
        return httpx.Response(status, json={"error": {"message": SENTINEL, "code": SENTINEL}},
                              headers={"Location": "https://example.invalid/never-follow"})

    with pytest.raises(GLMError) as caught:
        send(respond, book)
    assert urls == [BASE + "/chat/completions"]
    assert SENTINEL not in repr(caught.value) + caplog.text
    assert SENTINEL.encode() not in book.path.read_bytes()
    assert rows(book)[0][-1] == LIMIT


@pytest.mark.parametrize("code,attempts", [("1302", 4), ("1305", 4), ("unknown", 1)])
def test_rate_limit_retries_are_bounded_and_metered(book, monkeypatch, code, attempts):
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(GLMError, match="429"):
        send(lambda _: httpx.Response(429, json={"error": {"code": code}}), book)
    assert rows(book) == [("lab", "429", 0, 0, 0)] * attempts
    assert [c.args[0] for c in sleep.await_args_list] == [1.5, 3., 6.][:attempts - 1]


def test_shared_limit_stops_before_send_and_settlement_cannot_be_replayed(book):
    control = Meter(book.path, "control", token_cap=2 * LIMIT)
    with pytest.raises(ValueError, match="mismatch"):
        Meter(book.path, "other", token_cap=3 * LIMIT)
    slot = book.reserve()
    control.reserve()
    with pytest.raises(RuntimeError, match="cap reached"):
        send(lambda _: pytest.fail("Request escaped the cap"), control)
    with pytest.raises(RuntimeError, match="Unknown or settled"):
        control.settle(slot, reply())
    book.settle(slot, reply())
    with pytest.raises(RuntimeError, match="Unknown or settled"):
        book.reject(slot, 429)
    with pytest.raises(RuntimeError, match="cap reached"):
        book.reserve()
    assert sum(row[-1] for row in rows(book)) == LIMIT + 17


def test_simulator_cycle_only_counts_repeated_pairs_without_activity():
    from evaluation.harness.glm_case import simulator_cycle
    pair = [("Thank you.", "You're welcome.", []), ("Bye.", "Goodbye.", [])]
    assert simulator_cycle(pair * 3) and simulator_cycle(pair[:1] * 6)
    assert not simulator_cycle(pair * 2)
    assert not simulator_cycle(pair * 3 + [("Bye.", "Goodbye.", ["lookup"])])
    assert not simulator_cycle(pair * 2 + [pair[0], ("New request.", "Which item?", [])])


@pytest.mark.parametrize("period", [2, 3, 4])
def test_cycles_need_three_full_repeats_and_no_state_change(period):
    from evaluation.harness.glm_case import exchange, simulator_cycle
    rows = [dict(user_message=str(i), assistant_message="Bye", tools_used=[]) for i in range(period)] * 3
    assert simulator_cycle(map(exchange, rows))
    assert not simulator_cycle(map(exchange, rows[1:]))
    for update in ({"store_events": ["written"]}, {"pending_after": ["new"]}, {"display_appended": True}):
        assert not simulator_cycle(map(exchange, [*rows[:-1], dict(rows[-1], **update)]))


def test_concurrent_workers_compete_for_the_same_two_slots(book):
    workers = [Meter(book.path, f"case-{i}", token_cap=2 * LIMIT) for i in range(8)]
    barrier = Barrier(len(workers), timeout=10)

    def reserve(meter):
        barrier.wait()
        try:
            return meter.reserve()
        except RuntimeError as exc:
            assert "cap reached" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        slots = list(pool.map(reserve, workers))
    assert slots.count(None) == 6 and len(set(slots) - {None}) == 2
    assert len(rows(book)) == 2 and sum(row[-1] for row in rows(book)) == 2 * LIMIT
