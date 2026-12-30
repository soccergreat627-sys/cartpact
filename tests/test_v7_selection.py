"""Offline tests using an in-memory run ledger and HTTP mock transport only."""
import json
import sqlite3

import httpx
import pytest

from evaluation.harness import v7_model_probe as b
from evaluation.harness import v7_selection as s


@pytest.fixture
def db():
    with sqlite3.connect(":memory:") as conn:
        s.prepare(conn)
        yield conn
    conn.close()


class Clock:
    def __init__(self):
        self.now = 10000
        self.delays = []

    def sleep(self, delay):
        self.delays.append(delay)
        self.now += delay


def good(text):
    return httpx.Response(200, json={"usage": {"total_tokens": 100},
                                     "choices": [{"message": {"content": text}}]})


def test_prior_unchanged_and_no_label_in_construction(monkeypatch):
    monkeypatch.setattr(b, "GOLD", None)
    assert len(set(s.schedule())) == 96
    for i, model, view in s.schedule():
        payload = s.body(i, model, view)
        original = b.request_body(i, model, "state")
        if view == "state":
            assert original == payload
        else:
            direct = json.loads(original["messages"][1]["content"])
            menu = json.loads(payload["messages"][1]["content"])
            assert menu.pop("options") == s.menu(b.CASES[i])
            assert menu == direct
            assert all(k not in menu for k in ("category", "history", "gold"))


def test_selector_is_bounded_and_can_represent_synthetic_examples(db):
    rep = s.report(db)
    assert len(rep["audit"]) == 24
    for x in rep["audit"]:
        assert 0 < len(x["options"]) <= s.MAX_OPTIONS and x["reachable"]
        assert all(len(row) == 5 for row in x["options"].values())
    example = b.Example("", (), "open K57 return foil -", "Use B1 for it.")
    assert ["fill", "K57", "return", "foil", "B1"] in s.menu(example).values()
    with pytest.raises(ValueError):
        s.menu(b.Example("", (), example.prior, " ".join("A"+str(n) for n in range(10)) * 50 +
                         " ".join("x" + chr(65+i//26) + chr(65+i%26) for i in range(80))))


@pytest.mark.parametrize("text", ['{}', '{"selected":["C99"]}', '{"selected":["C01","C01"]}',
                                  '{"selected":[1]}', '{"selected":[],"changes":[]}', 'not json'])
def test_invalid_prediction_is_not_noop(text):
    with pytest.raises(ValueError):
        s.decode(text, s.body(0, b.MODELS[0], "selection"), "selection")


def test_exact_paired_accounting(db):
    schedule = iter(s.schedule())
    seen = []

    def mock(request):
        i, m, view = next(schedule)
        assert request.url == b.URL and json.loads(request.content) == s.body(i, m, view)
        seen.append((i, m, view))
        expected = b.rows(b.GOLD[i])
        if view == "state":
            return good(json.dumps({"changes": expected if i else []}))
        options = s.menu(b.CASES[i])
        ids = [k for k, row in options.items() if row in expected]
        return good(json.dumps({"selected": ids if i != 2 else []}))

    with httpx.Client(transport=httpx.MockTransport(mock)) as client:
        s.run(db, client, 20)
        assert not seen
        s.run(db, client, 200000)
        s.run(db, client, 200000)
    report = s.report(db)
    assert report["attempts"] == report["started"] == len(seen) == 96
    assert report["tokens"] == report["budget_used"] == 9600
    row = report["arms"][b.MODELS[0]+"/selection"]["cases"][0]
    assert row["prediction"] == b.rows(b.GOLD[0]) and json.loads(row["answer"])["selected"]
    assert report["comparisons"][0]["gains"] == [1]
    assert report["comparisons"][0]["losses"] == [3]


def test_delay_uses_header_and_dates():
    assert s.delay("17", 1, 0) == 17
    assert s.delay("Thu, 01 Jan 1970 00:00:30 GMT", 2, 10) == 20
    assert s.delay("malformed", 3, 0) == 60


def test_rate_limits_retries_and_errors(monkeypatch, db):
    clock = Clock()
    key = (0, b.MODELS[1], "selection")
    monkeypatch.setattr(s, "schedule", lambda: [key])
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429))) as client:
        for _ in range(2):
            s.run(db, client, 50000, sleep=clock.sleep, clock=lambda: clock.now)
    assert clock.delays == [15, 30, 60]
    rep = s.report(db)
    assert rep["attempts"] == 4 and rep["started"] == 1 and rep["tokens"] == 0
    assert rep["arms"][key[1]+"/selection"]["cases"][0]["status"] == "http_429"


def test_retry_after_persists_across_resume(monkeypatch, db):
    clock = Clock()
    key = (1, b.MODELS[1], "state")
    monkeypatch.setattr(s, "schedule", lambda: [key])
    cap = len(json.dumps(s.body(*key)).encode()) + 512
    replies = iter([httpx.Response(429, headers={"Retry-After": "37"}), good('{"changes":[]}')])
    with httpx.Client(transport=httpx.MockTransport(lambda r: next(replies))) as client:
        s.run(db, client, cap, sleep=clock.sleep, clock=lambda: clock.now)
        assert s.report(db)["attempts"] == 1 and not clock.delays
        clock.now += 10
        s.run(db, client, cap*2, sleep=clock.sleep, clock=lambda: clock.now)
    assert clock.delays == [27]
    assert s.report(db)["arms"][key[1]+"/state"]["cases"][1]["passed"]


def test_no_redirect_or_error_body(monkeypatch, db):
    monkeypatch.setattr(s, "schedule", lambda: [(0, b.MODELS[0], "state")])

    def mock(request):
        assert request.url == b.URL
        return httpx.Response(302, text="sensitive", headers={"Location": "https://invalid.example/"})

    with httpx.Client(transport=httpx.MockTransport(mock), follow_redirects=True) as client:
        s.run(db, client, 200000)
    report = json.dumps(s.report(db))
    assert "http_302" in report and "sensitive" not in report
