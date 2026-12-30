"""Strictly offline tests. No credentials or real clients are configured."""
import json
import sqlite3

import httpx
import pytest

from evaluation.harness import v7_model_probe as p


@pytest.fixture
def db():
    conn = sqlite3.connect(":memory:")
    p.prepare(conn)
    yield conn
    conn.close()


def good(changes=()):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"changes": changes})}}],
                                     "usage": {"total_tokens": 100}})


def test_design_and_last_turn_isolation(monkeypatch):
    assert len(p.CASES) == len(p.GOLD) == 24
    assert len(set(p.schedule())) == 96
    gold = p.GOLD
    monkeypatch.setattr(p, "GOLD", None)
    for i, example in enumerate(p.CASES):
        assert all(len(r) == 5 for r in p.rows(gold[i]))
        for view in p.VIEWS:
            a, b = [p.request_body(i, model, view) for model in p.MODELS]
            assert {**a, "model": b["model"]} == b
            system, content = a["messages"]
            assert system == {"role": "system", "content": p.SYSTEM}
            payload = json.loads(content["content"])
            assert payload["last_customer"] == example.last
            assert example.last not in json.dumps(payload["prior"])
            if view == "state":
                assert all(len(r) == 5 for r in payload["prior"]["tasks"])
                assert payload["prior"]["last_agent"] == example.history[-1][1]


def test_strict_scope_and_multiplicity():
    assert p.grade(0, p.decode(json.dumps({"changes": list(reversed(p.rows(p.GOLD[0])))})))
    assert not p.grade(0, p.rows(p.GOLD[0])[:1])
    assert not p.grade(0, p.rows(p.GOLD[0]) * 2)
    assert p.grade(14, [["approve", "J73", "cancel", "-", "-"]])
    assert not p.grade(14, p.rows(p.GOLD[14] + ";approve B81 cancel - -"))
    assert not p.grade(14, [["approve", "B81", "cancel", "-", "-"]])
    assert not p.grade(11, [["approve", "Z44", "pay", "-", "-"]])
    assert p.grade(1, [])


@pytest.mark.parametrize("content", [
    '{"changes":[],"more":true}', '{"changes":[],"changes":[]}', '{}', '[]', '{"changes":null}',
    '{"changes":[["approve", "B81", "cancel", "-", null]]}', '{"changes":[["x"]]}', 'not JSON',
])
def test_bad_format_is_never_an_empty_update(content):
    with pytest.raises(ValueError):
        p.decode(content)


def test_paired_report_retries_and_resume(db):
    calls, backoff = [], []
    plan = iter(p.schedule())

    def handle(req):
        assert req.url == p.URL
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(429)
        if len(calls) == 2:
            return httpx.Response(503)
        i, model, view = next(plan)
        assert json.loads(req.content) == p.request_body(i, model, view)
        miss = i == 0 and view == "history" or i == 3 and view == "state"
        return good([] if miss else p.rows(p.GOLD[i]))

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        p.run(db, client, 10, sleep=backoff.append)
        assert not calls and p.report(db)["started"] == 0
        p.run(db, client, 200000, sleep=backoff.append)
        p.run(db, client, 200000, sleep=backoff.append)
    rep = p.report(db)
    assert rep["started"] == 96 and rep["attempts"] == len(calls) == 98
    assert backoff == [2, 4]
    assert rep["tokens"] == 9600 < rep["budget_used"]
    assert all(a["passed"] == 23 and a["errors"] == 0 for a in rep["arms"].values())
    assert rep["comparisons"][0]["gains"] == [1] and rep["comparisons"][0]["losses"] == [4]
    assert not rep["comparisons"][2]["losses"]


def test_refuse_redirects_and_no_exception_or_response_details(db):
    requests = []

    def handler(req):
        requests.append(req)
        assert req.url == p.URL
        if len(requests) <= 3:
            raise httpx.ReadTimeout("private")
        if len(requests) == 4:
            return httpx.Response(200, text="private")
        return httpx.Response(302, headers={"Location": "https://invalid.example/test"})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        p.run(db, client, 24000, sleep=lambda delay: None)
    rep = p.report(db)
    assert 3 <= rep["started"] < 96
    assert rep["budget_used"] <= 24000
    assert all(arm["errors"] == arm["planned"] == 24 for arm in rep["arms"].values())
    raw = json.dumps(rep)
    assert "http_302" in raw and "invalid_response" in raw and "transport" in raw and "private" not in raw


def test_interrupted_request_retains_budget_and_does_not_double_bill(db):
    db.execute("INSERT INTO attempt VALUES (?,?,?,?, 'interrupted',0,3123,0)", (*next(p.schedule()), 1))
    with httpx.Client(transport=httpx.MockTransport(lambda _: good())) as client:
        p.run(db, client, 200000)
    rep = p.report(db)
    assert rep["attempts"] == rep["started"] == 96
    assert rep["tokens"] == 9500 and rep["budget_used"] == 12623
    assert rep["arms"][p.MODELS[0]+"/history"]["errors"] == 1
