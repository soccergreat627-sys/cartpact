"""Offline session creation and routing checks. No local credentials or τ² assets required."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from agents import retail_runtime
from api import web_console
from core.runtime_profile import V10_FLAGS, current_profile
from evaluation.harness import config


@pytest.fixture
def console(monkeypatch, tmp_path):
    for name in V10_FLAGS | {"PROFILE", "EXPLICIT_V63", "FRAMES_V64"}:
        for prefix in ("CARTPACT_", "ORDERWEAVE_"):
            monkeypatch.delenv(prefix + name, raising=False)
    monkeypatch.setenv("LLM_MODEL", "offline")
    monkeypatch.setattr(config, "load_env", lambda: None)
    monkeypatch.setattr(config, "model_settings",
                        lambda: dict(model="offline", base_url="", settlement_policy="legacy"))
    seed = tmp_path / "empty.sqlite"
    seed.touch()
    monkeypatch.setattr(web_console, "asset_paths", lambda: (seed, tmp_path / "policy"))
    monkeypatch.setattr(web_console.SessionManager, "template_for", lambda self, lang: seed)
    monkeypatch.setattr(web_console.WebSession, "read_snapshot",
                        lambda self: dict(bound_user=None, business={}, state={}))
    monkeypatch.setattr(web_console, "MAX_SESSIONS", 8)

    def build(conf):
        return SimpleNamespace(service=conf, ledger=None, start=AsyncMock(), close=AsyncMock())

    monkeypatch.setattr(retail_runtime, "build_retail_runtime", build)
    return web_console.SessionManager(tmp_path / "sessions")


@pytest.mark.parametrize(("settings", "name", "controller"), [
    ({}, "semantic", "semantic"),
    ({"CARTPACT_PROFILE": "classic"}, "classic", "classic"),
    ({"CARTPACT_PROFILE": "v10"}, "v10", "v10"),
    ({"ORDERWEAVE_V7": "1"}, "legacy", "v7"),
])
def test_default_and_overrides(console, monkeypatch, settings, name, controller):
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    before = current_profile()
    with TestClient(web_console.create_app(console)) as client:
        defaults = client.get("/api/web/scenarios").json()
        assert (defaults["default_profile"], defaults["default_controller"]) == (name, controller)
        sessions = []
        for choice in (None, "semantic", "v10", "classic", None):
            response = client.post("/api/web/sessions", json={"profile": choice} if choice else {})
            assert response.status_code == 200
            data = response.json()
            assert data["profile"] == (choice or name)
            assert data["controller"] == (choice or controller)
            session = console.get(data["id"])
            logged = json.loads(session.log_path.read_text(encoding="utf-8"))
            assert logged["profile"] == data["profile"]
            assert logged["controller"] == data["controller"]
            sessions.append(session)
        assert len({s.db_path for s in sessions}) == 5
        for session in sessions:
            assert session.runtime.service.runtime_profile == session.profile
        assert sessions[0].profile == sessions[-1].profile
        assert current_profile() == before
        for invalid in ("legacy", "v7", "", "other"):
            assert client.post("/api/web/sessions", json={"profile": invalid}).status_code == 422
        assert len(console.sessions) == 5


def test_injected_factory_keeps_three_arguments_and_scoped_profile(console, monkeypatch):
    monkeypatch.setenv("CARTPACT_PROFILE", "classic")
    seen = []

    async def factory(folder, mode, language):
        seen.append(current_profile().name)

        async def handle_turn(*args):
            seen.append(current_profile().name)
            return SimpleNamespace(response="ok", success=True, tools_used=[], escalated=False)

        return SimpleNamespace(service=SimpleNamespace(handle_turn=handle_turn), close=AsyncMock(),
                               ledger=SimpleNamespace(summary=lambda: {"spent_cny": 0}))

    manager = web_console.SessionManager(console.root, runtime_factory=factory)
    with TestClient(web_console.create_app(manager)) as client:
        endpoint = "/api/web/sessions"
        a = client.post(endpoint, json={"profile": "semantic"}).json()
        b = client.post(endpoint, json={}).json()
        for record in (b, a):
            response = client.post(f"{endpoint}/{record['id']}/turns", json={"message": "test"})
            assert '"type": "turn_end"' in response.text
        assert seen == ["semantic", "classic", "classic", "semantic"]
        assert current_profile().name == "classic"


def test_pinned_glm_defaults_to_v10_but_session_can_opt_in(console, monkeypatch):
    from core.glm_chat import MODEL

    monkeypatch.setenv("LLM_MODEL", MODEL)

    async def offline_runtime(folder, mode, language, *, profile=None):
        return SimpleNamespace(service=SimpleNamespace(runtime_profile=profile), close=AsyncMock())

    monkeypatch.setattr(web_console, "build_session_runtime", offline_runtime)
    with TestClient(web_console.create_app(console)) as client:
        defaults = client.get("/api/web/scenarios").json()
        assert defaults["default_controller"] == defaults["default_profile"] == "v10"
        live = client.post("/api/web/sessions", json={"profile": "semantic"}).json()
        assert live["controller"] == "semantic"
        assert client.post("/api/web/sessions", json={}).json()["controller"] == "v10"
