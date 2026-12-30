"""Credential-free checks for the CartPact comparison. No external transport."""
import asyncio
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from evaluation.harness import semantic_bench as bench


@pytest.fixture
def config(tmp_path):
    with closing(sqlite3.connect(tmp_path / "usage.sqlite")) as db, db:
        db.executescript("""
            CREATE TABLE settings (id, cap);
            INSERT INTO settings VALUES (1, 26000000);
            CREATE TABLE usage (label, status, input, output, reserved, done);
        """)
    return SimpleNamespace(
        panel="small", application="a" * 64, runs=tmp_path, experiment="check",
        service_model=bench.live.MODEL, against_model=None, route="semantic", index=0, retries=1,
    )


def charge(runs, label):
    with closing(sqlite3.connect(runs / "usage.sqlite")) as db, db:
        db.execute("INSERT INTO usage VALUES (?, 'ok', 10, 2, 12, 1)", (label,))


def failed(case):
    # A valid early stop for use in billing/aggregation tests. No private fixture data in the row.
    text = case["lead"] or case["phases"][0]["text"]
    turn = dict(event="lead" if case["staged"] else "ask", phase=int(not case["staged"]),
                text_sha256=sha256(text.encode()).hexdigest(), restart=False, verified=0)
    return dict(id=case["id"], group=case["group"], planned=case["planned"],
                status="identity", verified=0, model_calls={"planner": 1}, steps=1,
                clarifications=0, cold_starts=0, trace=[turn])


def test_balanced_fixed_panels_and_private_route_lookup():
    engine, data = bench.panel("small")
    cells = [(c["staged"], bool(c["restart"])) for c in data["cases"]]
    assert len(cells) == 8 and all(cells.count(cell) == 2 for cell in set(cells))
    assert sum(c["planned"] for c in data["cases"]) == 15
    assert [c["group"] for c in data["cases"]] == [
        "mixed", "mixed", "dependent", "dependent", "reference", "reference", "revision", "revision",
    ]
    assert engine.PATHS["semantic"] == "semantic"
    assert len(bench.panel("full")[1]["cases"]) == 24
    assert bench.live.protocol()[0].PATHS == {"v10": "v10", "v94": "v9"}


def test_pins_and_same_application(config):
    engine, data = bench.panel("small")
    a, b = [bench.manifest(engine, data, config, arm, bench.live.MODEL) for arm in bench.ARMS]
    assert a["application"] == b["application"]
    assert a["ids"] == b["ids"] == list(bench.SMALL)
    assert b["flags"] == dict(a["flags"], CARTPACT_PROFILE="semantic")
    assert a["label"] != b["label"]
    with pytest.raises(ValueError, match="service model"):
        bench.manifest(engine, data, config, "v10", "unapproved")
    config.experiment = "../other"
    with pytest.raises(ValueError, match="experiment"):
        bench.manifest(engine, data, config, "v10", bench.live.MODEL)


def test_transport_isolated_model_pin_and_fixed_origin(monkeypatch):
    from core import glm_chat

    with pytest.raises(ValueError):
        bench.service_transport(bench.ROOT, "other")
    # Exercise swapping a pin only in a mocked transport. No change to the app or other clients.
    monkeypatch.setattr(bench, "SERVICE_MODELS", (bench.live.MODEL, "fixture-pin"))
    module = bench.service_transport(bench.ROOT, "fixture-pin")
    assert glm_chat.MODEL == bench.live.MODEL != module.MODEL
    assert bench.service_transport(bench.ROOT, bench.live.MODEL).MODEL == bench.live.MODEL

    def handler(request):
        assert str(request.url) == glm_chat.BASE + "/chat/completions"
        assert json.loads(request.content)["model"] == "fixture-pin"
        return httpx.Response(200, json={
            "model": "wrong-model", "usage": {"prompt_tokens": 50, "completion_tokens": 3},
        })

    async def run():
        client = module.GLMChatClient("mock", transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(module.GLMError, match="Unexpected response model"):
                await client.create(model="fixture-pin", messages=[{"role": "user", "content": "{}"}],
                                    max_tokens=20, base_url="https://ignored.invalid/")
        finally:
            await client.close()

    asyncio.run(run())


def test_empty_planner_uses_only_literal_consent():
    async def call(arm, request):
        client = bench.EmptyPlanner(arm, "Yes, please proceed.")
        response = await client.create(messages=[{"content": json.dumps(request)}])
        return json.loads(response.content[0]["text"])

    assert asyncio.run(call("semantic", {})) == {"tasks": [], "intent": "clarify"}
    assert asyncio.run(call("v10", {}))["goals"] == []
    for message, approved in (("Yes, please proceed.", True), ("Yes, but only if...", False)):
        response = asyncio.run(call("semantic", {
            "pending_actions": [{"op_id": "test"}], "latest_customer_message": message,
        }))
        assert response["decisions"][0]["approved"] is approved


def test_service_roles_and_swallowed_transport_error(tmp_path):
    assert bench.request_role({"action": "return", "target": "A", "message": "No"}) == "classifier"
    assert bench.request_role({"pending_actions": []}) == "classifier"
    assert bench.request_role({"products": []}) == "picker"
    assert bench.request_role({"orders": {}, "customer_input": "Please help"}) == "planner"

    class FailingClient:
        async def create(self, **kwargs):
            raise TimeoutError("timeout")

    class Check:
        def __init__(self, *args):
            self.restart()

        def restart(self):
            self.service = SimpleNamespace()

        async def run(self, case):
            self.restart()
            assert self.service.plan_model == self.service.confirmation_model == bench.live.MODEL
            try:
                await self.model.create(model=self.service.plan_model, messages=[{"content": "{}"}])
            except TimeoutError:
                pass  # The controller recovered, but this is still a failed infrastructure attempt.
            return {"model_calls": {"planner": 1}}

    with pytest.raises(TimeoutError):
        asyncio.run(bench.trial(
            SimpleNamespace(Check=Check), {"seed": {}, "oracle": {}}, {},
            {"arm": "semantic", "model": bench.live.MODEL}, tmp_path, FailingClient(),
        ))


def test_paired_first_trials_with_meter_and_failed_attempt(config, monkeypatch):
    engine, data = bench.panel(config.panel)
    calls = []

    def fake(args, engine, data, meta, label):
        calls.append(label)
        charge(args.runs, label)
        if len(calls) == 1:
            raise TimeoutError("do not publish this")
        return failed(data["cases"][args.index])

    monkeypatch.setattr(bench, "run_one", fake)
    for arm in bench.ARMS:
        meta = bench.manifest(engine, data, config, arm, config.service_model)
        bench.live.target(config.runs, meta, create=True)
        for i in range(len(data["cases"])):
            config.index = i
            if not calls:
                assert bench.worker(config, engine, data, meta) == bench.live.TRANSIENT
            assert bench.worker(config, engine, data, meta) == 0
            assert bench.worker(config, engine, data, meta) == 0
    result = bench.paired(config, engine, data)
    assert result["paired"]["both_fail"] == list(bench.SMALL)
    assert result["model_requests_online"] == len(calls) == 17
    assert result["evidence"]["v10"]["unscored_usage"]["tokens"] == 12
    assert result["usage"]["v10"]["tokens"] == 96
    assert "do not publish" not in json.dumps(result)
    assert "@fixtures.invalid" not in json.dumps(result)
    with pytest.raises(ValueError, match="billing"):
        charge(config.runs, calls[-1])
        bench.paired(config, engine, data)


def test_comparison_rejects_missing_or_altered_trials(config):
    engine, data = bench.panel(config.panel)
    rows = [failed(case) for case in data["cases"]]
    one = dict(cases=rows, summary=engine.aggregate(rows), application=config.application)
    for bad in [dict(one, application="b" * 64), dict(one, cases=rows[:-1]), dict(one, summary={})]:
        with pytest.raises(ValueError):
            bench.compare(engine, data, {"v10": one, "semantic": bad}, online=False)
