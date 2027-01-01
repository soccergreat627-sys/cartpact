"""Offline checks for preset selection, archived flags and per-turn isolation."""
import asyncio
import os
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.runtime_profile import (
    V10_FLAGS, controller_class, current_profile, feature_enabled, profile_scope,
    resolve_profile,
)


def preset(name):
    return resolve_profile(environ={"CARTPACT_PROFILE": name})


def test_named_presets_override_experiments_without_changing_environment():
    frozen = {
        "GUIDED_TOOLS", "SERVICE_V2", "TASKS_V3", "FLOW_V4", "COMPOSE_V5", "STATE_V6",
        "SEQUENCE_V62", "V7", "V8", "V9", "V10",
    }
    assert V10_FLAGS == frozen
    assert resolve_profile(environ={}) == preset("classic")
    assert resolve_profile("semantic", environ={}) == preset("semantic")
    assert not preset("semantic").flags
    assert preset("v10").flags == frozen
    assert not preset("classic").flags
    env = {"CARTPACT_PROFILE": " V10 ", "CARTPACT_V9": "0", "ORDERWEAVE_EXPLICIT_V63": "1"}
    before = env.copy()
    profile = resolve_profile(environ=env)
    assert env == before
    assert profile == preset("v10") and not profile.semantic
    with pytest.raises(FrozenInstanceError):
        profile.name = "semantic"
    with pytest.raises(ValueError, match="CARTPACT_PROFILE"):
        preset("typo")


@pytest.mark.parametrize(("flags", "controller"), [
    ({"V10"}, "classic"),
    ({"V7"}, "v7"),
    ({"V7", "V8", "V10"}, "v8"),
    ({"V7", "V9"}, "v9"),
    ({"V7", "V9", "V10"}, "v10"),
])
def test_archived_controller_combinations(flags, controller):
    env = {"ORDERWEAVE_" + flag: "1" for flag in flags}
    profile = resolve_profile("semantic", environ=env)
    assert profile.controller == controller
    assert not profile.semantic


def test_explicit_legacy_disables_and_prerequisites():
    env = {"ORDERWEAVE_" + flag: "1" for flag in V10_FLAGS | {"EXPLICIT_V63", "FRAMES_V64"}}
    env.update(CARTPACT_V10="0", CARTPACT_COMPOSE_V5="", ORDERWEAVE_GUIDED_TOOLS="TRUE")
    profile = resolve_profile("semantic", environ=env)
    assert profile.controller == "v9"
    assert profile.flags == {"GUIDED_TOOLS", "SERVICE_V2", "TASKS_V3", "FLOW_V4", "V7", "V8", "V9"}
    assert not resolve_profile("semantic", environ={"ORDERWEAVE_V10": "0"}).flags


@pytest.mark.parametrize(("name", "module", "cls"), [
    ("semantic", "agents.semantic_controller", "SemanticController"),
    ("v10", "agents.legacy.v10_controller", "Conversation"),
])
def test_controller_lookup_and_language(name, module, cls):
    from agents.core.planning.tasks import enabled

    service = SimpleNamespace(language="en", plan_client=object(), confirmation_client=object(),
                              skill_library=True, support_enabled=False)
    with profile_scope(preset(name)):
        controller = controller_class()
        assert (controller.__module__, controller.__name__) == (module, cls)
        assert enabled(service)
        service.language = "zh"
        assert enabled(service) is (name == "semantic")
        service.support_enabled = True
        assert not enabled(service)


def test_concurrent_turns_do_not_share_flags_or_leak_on_error():
    from agents.retail_agent import RetailService

    def service(name, callback):
        store = SimpleNamespace(last_response_guard=lambda *_: {})
        instance = RetailService(store, object(), runtime_profile=preset(name))
        instance.workflow = SimpleNamespace(handle_turn=callback)
        return instance

    async def check():
        barrier = asyncio.Barrier(3)

        async def observe(_, name, __):
            await barrier.wait()
            assert current_profile() == preset(name)
            assert await asyncio.to_thread(current_profile) == preset(name)
            return current_profile().semantic, feature_enabled("V10")

        async def fail(*_):
            assert current_profile().semantic
            raise RuntimeError("interrupted")

        with pytest.raises(RuntimeError, match="interrupted"):
            await service("semantic", fail).handle_turn("test", "user", "conv")
        assert current_profile().name == "classic"
        return await asyncio.gather(*(
            service(name, observe).handle_turn("test", name, "conv")
            for name in ("semantic", "classic", "v10")
        ))

    before = os.environ.get("CARTPACT_PROFILE")
    with profile_scope(preset("classic")):
        assert asyncio.run(check()) == [(True, False), (False, False), (False, True)]
        assert current_profile().name == "classic"
    assert os.environ.get("CARTPACT_PROFILE") == before


def test_standalone_flags_follow_harness_changes(monkeypatch):
    monkeypatch.delenv("CARTPACT_PROFILE", raising=False)
    monkeypatch.setenv("ORDERWEAVE_SERVICE_V2", "1")
    monkeypatch.delenv("CARTPACT_SERVICE_V2", raising=False)
    assert feature_enabled("SERVICE_V2")
    monkeypatch.setenv("CARTPACT_SERVICE_V2", "0")
    assert not feature_enabled("SERVICE_V2")


@pytest.mark.parametrize(("settings", "expected"), [
    ({}, "semantic"),
    ({"CARTPACT_PROFILE": "classic"}, "classic"),
    ({"ORDERWEAVE_V7": "1"}, "v7"),
    ({"CARTPACT_PROFILE": "v10"}, "v10"),
])
def test_web_config_selects_and_freezes_profile(monkeypatch, tmp_path, settings, expected):
    from agents import retail_runtime
    from api import web_console
    from evaluation.harness import config

    for flag in V10_FLAGS | {"EXPLICIT_V63", "FRAMES_V64", "PROFILE"}:
        for prefix in ("CARTPACT_", "ORDERWEAVE_"):
            monkeypatch.delenv(prefix + flag, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("LLM_MODEL", "offline")
    monkeypatch.setattr(config, "model_settings", lambda: dict(model="offline", base_url="", settlement_policy="legacy"))
    monkeypatch.setattr(web_console, "asset_paths", lambda: (tmp_path / "seed", tmp_path / "policy"))

    def build(conf):
        return SimpleNamespace(service=conf, ledger=None, start=AsyncMock(), close=AsyncMock())

    monkeypatch.setattr(retail_runtime, "build_retail_runtime", build)

    async def check():
        web = await web_console.build_session_runtime(tmp_path, "multi", "en")
        try:
            monkeypatch.setenv("CARTPACT_PROFILE", "v10" if expected != "v10" else "classic")
            assert web.service.runtime_profile.controller == expected
        finally:
            await web.close()

    asyncio.run(check())
