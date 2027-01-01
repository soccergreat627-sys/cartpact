"""Resolve the retail controller and its capabilities once per runtime.

Explicit presets take precedence. Historical evaluation arms can still configure
individual flags without affecting other runtimes or writing process settings.
"""
from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from importlib import import_module

from core.cartpact_config import setting_key


# The eleven switches in the published V10 run. The two additional experimental
# parsers only belong to archived runs that enabled them explicitly.
V10_FLAGS = frozenset({
    "GUIDED_TOOLS", "SERVICE_V2", "TASKS_V3", "FLOW_V4", "COMPOSE_V5",
    "STATE_V6", "SEQUENCE_V62", "V7", "V8", "V9", "V10",
})
_KNOWN_FLAGS = V10_FLAGS | {"EXPLICIT_V63", "FRAMES_V64"}
# Preserve the original dependency checks, in prerequisite order.
_REQUIRES = (
    ("COMPOSE_V5", "FLOW_V4"),
    ("STATE_V6", "COMPOSE_V5"),
    ("SEQUENCE_V62", "STATE_V6"),
    ("EXPLICIT_V63", "SEQUENCE_V62"),
    ("FRAMES_V64", "EXPLICIT_V63"),
)


@dataclass(frozen=True, slots=True)
class RuntimeProfile:
    name: str
    flags: frozenset[str]

    @property
    def semantic(self) -> bool:
        return self.name == "semantic"

    @property
    def controller(self) -> str:
        if self.name != "legacy":
            return self.name
        if "V7" not in self.flags:
            return "classic"
        if {"V9", "V10"} <= self.flags:
            return "v10"
        return next((key.lower() for key in ("V9", "V8", "V7") if key in self.flags))


_PRESETS = {
    "classic": RuntimeProfile("classic", frozenset()),
    "v10": RuntimeProfile("v10", V10_FLAGS),
    "semantic": RuntimeProfile("semantic", frozenset()),
}
_active: ContextVar[RuntimeProfile | None] = ContextVar("cartpact_runtime_profile", default=None)


def resolve_profile(default: str = "classic", *, environ: Mapping[str, str] | None = None) -> RuntimeProfile:
    """Resolve a named preset, a historical flag set, or the entry point default."""
    env = os.environ if environ is None else environ
    name = env.get("CARTPACT_PROFILE", "").strip().lower()
    if not name:
        keys = {flag: setting_key(flag, env) for flag in _KNOWN_FLAGS}
        if any(key in env for key in keys.values()):
            flags = {flag for flag, key in keys.items() if env.get(key) == "1"}
            if env.get(keys["GUIDED_TOOLS"], "").lower() == "true":
                flags.add("GUIDED_TOOLS")
            for flag, prerequisite in _REQUIRES:
                if prerequisite not in flags:
                    flags.discard(flag)
            return RuntimeProfile("legacy", frozenset(flags))
        name = default
    if name not in _PRESETS:
        raise ValueError("CARTPACT_PROFILE must be semantic, v10 or classic")
    return _PRESETS[name]


def current_profile() -> RuntimeProfile:
    # Standalone helpers are used by legacy experiments that change flags at run time.
    return _active.get() or resolve_profile()


def feature_enabled(name: str) -> bool:
    return name in current_profile().flags


@contextmanager
def profile_scope(profile: RuntimeProfile) -> Iterator[RuntimeProfile]:
    token = _active.set(profile)
    try:
        yield profile
    finally:
        _active.reset(token)


def scoped_turn(method):
    """Bind one immutable profile through an async service turn and its child tasks."""
    @wraps(method)
    async def run(self, *args, **kwargs):
        profile = getattr(self, "runtime_profile", None) or current_profile()
        with profile_scope(profile):
            return await method(self, *args, **kwargs)

    return run


# Import only the selected controller. Classic requests go directly to the agent.
_CONTROLLERS = {
    "semantic": ("agents.semantic_controller", "SemanticController"),
    "v10": ("agents.legacy.v10_controller", "Conversation"),
    "v9": ("agents.legacy.v9_controller", "TransactionController"),
    "v8": ("agents.legacy.v8_controller", "SemanticController"),
    "v7": ("agents.legacy.v7_controller", "Controller"),
}


def controller_enabled(service) -> bool:
    """Select the transaction controller only when its runtime dependencies exist."""
    profile = getattr(service, "runtime_profile", None) or current_profile()
    if profile.controller == "classic":
        return False
    return bool((service.language == "en" or (profile.semantic and service.language == "zh"))
                and service.plan_client is not None and service.confirmation_client is not None
                and service.skill_library and not service.support_enabled)


def controller_class():
    module, name = _CONTROLLERS[current_profile().controller]
    return getattr(import_module(module), name)
