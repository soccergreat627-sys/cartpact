"""Offline console integration checks with a local ledger and an in-memory GLM transport."""
import asyncio
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from agents import retail_runtime
from api import web_console
from core import glm_chat
from evaluation.retail_ledger import BudgetedClient, RetailLedger


@pytest.fixture
def offline(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_MODEL", glm_chat.MODEL)
    monkeypatch.setenv("ZHIPU_API_KEY", "offline-test-only")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://unused.invalid")
    monkeypatch.setattr(web_console, "asset_paths", lambda: (tmp_path / "seed", tmp_path / "policy"))
    clients = []
    original = glm_chat.GLMChatClient

    def reply(request):
        assert str(request.url) == glm_chat.BASE + "/chat/completions"
        assert request.headers["authorization"] == "Bearer offline-test-only"
        assert json.loads(request.content)["model"] == glm_chat.MODEL
        return httpx.Response(200, json={
            "model": glm_chat.MODEL,
            "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "OK"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 5},
        })

    def make_client(key, *, meter):
        client = original(key, meter=meter, transport=httpx.MockTransport(reply))
        client.close = AsyncMock(wraps=client.close)
        clients.append(client)
        return client

    monkeypatch.setattr(glm_chat, "GLMChatClient", make_client)
    return clients


def test_glm_is_metered_across_sessions_and_closed_in_start_task(offline, tmp_path, monkeypatch):
    owners = []

    def build(config, *, inner_client):
        assert config.model == glm_chat.MODEL and config.base_url == glm_chat.BASE
        assert config.ledger_settlement_policy == "legacy"
        assert config.input_price_cny_per_mtok == config.output_price_cny_per_mtok == 0.1
        assert "offline-test-only" not in repr(config)
        ledger = RetailLedger(
            config.ledger_path, config.budget_cny, config.input_price_cny_per_mtok,
            config.output_price_cny_per_mtok, run_id=config.run_id, model=config.model,
            pricing_table=config.pricing_table, settlement_policy=config.ledger_settlement_policy,
        )
        client = BudgetedClient(inner_client, ledger, "agent")

        async def start():
            owners.append(asyncio.current_task())

        async def close():
            assert asyncio.current_task() is owners[-1]
            await client.aclose()

        return SimpleNamespace(service=client, ledger=ledger, start=start, close=close)

    monkeypatch.setattr(retail_runtime, "build_retail_runtime", build)

    async def run():
        for name in ("first", "second"):
            folder = tmp_path / name
            folder.mkdir()
            runtime = await asyncio.create_task(web_console.build_session_runtime(folder, "multi", "en"))
            try:
                await runtime.service.messages.create(model=glm_chat.MODEL, max_tokens=64,
                                                      messages=[{"role": "user", "content": "Hello"}])
                assert runtime.ledger.summary()["spent_cny"] == pytest.approx(0.0000017)
            finally:
                await asyncio.create_task(runtime.close())
                await runtime.close()

    asyncio.run(run())
    assert len(offline) == 2
    for client in offline:
        client.close.assert_awaited_once()
    with closing(sqlite3.connect(tmp_path / "web-glm-usage.sqlite")) as db:
        assert db.execute("SELECT cap FROM settings").fetchone() == (web_console.GLM_WEB_TOKEN_CAP,)
        assert db.execute("SELECT label, status, reserved FROM usage ORDER BY id").fetchall() == [
            ("first", "ok", 17), ("second", "ok", 17)]


def test_glm_requires_its_own_key(offline, tmp_path, monkeypatch):
    monkeypatch.setenv("ZHIPU_API_KEY", " ")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unrelated-test-only")
    with pytest.raises(RuntimeError, match="ZHIPU_API_KEY"):
        asyncio.run(web_console.build_session_runtime(tmp_path, "multi", "en"))
    assert not offline


@pytest.mark.parametrize("failure", ["build", "start"])
def test_glm_closed_on_initialization_failure(offline, tmp_path, monkeypatch, failure):
    def build(config, *, inner_client):
        if failure == "build":
            raise RuntimeError("build error")
        return SimpleNamespace(service=None, ledger=None, start=AsyncMock(side_effect=RuntimeError("start error")),
                               close=inner_client.close)

    monkeypatch.setattr(retail_runtime, "build_retail_runtime", build)
    folder = tmp_path / "session"
    folder.mkdir()
    with pytest.raises(RuntimeError, match=f"{failure} error"):
        asyncio.run(web_console.build_session_runtime(folder, "single", "en"))
    offline[0].close.assert_awaited_once()


def test_other_models_still_use_existing_client(offline, tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_MODEL", "other-model")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only")
    monkeypatch.delenv("HARNESS_PRICING_TABLE", raising=False)
    fake = SimpleNamespace(service=None, ledger=None, start=AsyncMock(), close=AsyncMock())

    def build(config):
        assert config.model == "other-model" and config.base_url == "https://unused.invalid"
        return fake

    monkeypatch.setattr(retail_runtime, "build_retail_runtime", build)

    async def run():
        runtime = await web_console.build_session_runtime(tmp_path, "multi", "en")
        await runtime.close()

    asyncio.run(run())
    fake.start.assert_awaited_once()
    fake.close.assert_awaited_once()
    assert not offline
