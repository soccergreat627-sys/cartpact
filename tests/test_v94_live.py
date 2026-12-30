"""Offline checks. No calls to a provider, customer simulator or credential service."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from evaluation.harness.v94_live import Language, bind_model, driver, totals, write


def test_proposal_and_classifier_do_not_get_fixtures():
    seen = []

    async def request(**kw):
        seen.append(kw)
        return "provider-response"

    live = Language(SimpleNamespace(create=request), "example")
    live.load({"picks": "secret", "model": "secret", "category": "secret", "consent": True})
    for body in ("{}", '{"products":[]}', '{"pending_actions":[]}'):
        messages = [{"role": "user", "content": body}]
        assert asyncio.run(live.create("example", messages, system="test")) == "provider-response"
        assert seen[-1] == dict(messages=messages, model="example", system="test")
    assert live.calls == {"planner": 1, "picker": 1, "classifier": 1}
    with pytest.raises(ValueError):
        asyncio.run(live.create("unknown", []))
    assert len(seen) == 3


def test_model_and_classifier_format_survive_restart():
    from agents.retail_confirmation import classify_confirmations
    from core.glm_chat import MODEL

    seen = []

    async def request(**kwargs):
        seen.append(kwargs)
        return SimpleNamespace(content=['{"decisions":[]}'])

    check = SimpleNamespace()

    def restart():
        check.service = SimpleNamespace(
            plan_model="planner", confirmation_model="classifier", confirmation_client=check.model
        )

    check.restart = restart
    bind_model(check, Language(SimpleNamespace(create=request), MODEL))
    for _ in range(2):
        s = check.service
        assert s.plan_model == s.confirmation_model == MODEL
        asyncio.run(
            classify_confirmations(
                s.confirmation_client,
                s.confirmation_model,
                "Yes.",
                "",
                [{"op_id": "p", "display_text": "Example"}],
            )
        )
        assert seen[-1]["extra_body"]["response_format"] == {"type": "json_object"}
        check.restart()
    assert len(seen) == 2


def test_offline_read_does_not_mix_cohorts_or_duplicate_output(tmp_path):
    path = tmp_path / "usage.sqlite"
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE usage (label, status, input, output)")
        db.executemany(
            "INSERT INTO usage VALUES (?,?,?,?)",
            [("a", "ok", 3, 7), ("a", "ok", 2, 9), ("b", "ok", 4, 2), ("a", "reserved", None, None)],
        )
        db.commit()
    finally:
        db.close()
    assert totals(path, "a") == {
        "ok": dict(inputs=5, outputs=16, requests=2),
        "reserved": dict(inputs=0, outputs=0, requests=1),
    }
    out = tmp_path / "candidate.json"
    write(out, {"a": 1})
    with pytest.raises(FileExistsError):
        write(out, {})
    assert "a" in out.read_text("utf8")


def test_modified_driver_is_not_imported(tmp_path):
    (tmp_path / "frozen_windows.py").write_text("raise RuntimeError", encoding="utf-8")
    with pytest.raises(ValueError):
        driver(tmp_path)
