"""Structured output capabilities shared by the retail controllers."""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass


def provider() -> str:
    name = os.getenv("CARTPACT_PROVIDER", "anthropic").strip().lower()
    if name not in {"openai", "anthropic"}:
        raise ValueError("CARTPACT_PROVIDER must be openai or anthropic")
    return name


@dataclass(frozen=True)
class Capabilities:
    json_object: bool
    pinned_glm: bool = False

    @property
    def scoped_cancellations(self):
        return self.pinned_glm


def capabilities(model: str) -> Capabilities:
    from core.glm_chat import MODEL

    mode = os.getenv("CARTPACT_JSON_MODE", "auto").strip().lower()
    if mode not in {"auto", "on", "off"}:
        raise ValueError("CARTPACT_JSON_MODE must be auto, on or off")
    chat = provider() == "openai"
    # Historical multi-order classification was evaluated only on the pinned
    # transport. Supporting JSON alone does not qualify a new model for it.
    legacy = not chat and model == MODEL
    enabled = (chat or legacy) if mode == "auto" else mode == "on"
    return Capabilities(enabled, pinned_glm=legacy)


def json_options(model: str) -> dict:
    if capabilities(model).json_object:
        return {"extra_body": {"response_format": {"type": "json_object"}}}
    return {}


class InvalidObject(ValueError):
    """One unambiguous, finite JSON object was required."""


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidObject("Duplicate key in model response")
    return result


def _finite(token):
    value = float(token)
    if not math.isfinite(value):
        raise InvalidObject("Non-finite JSON number")
    return value


def decode_object(text: str, *, pairs_hook=unique_fields) -> dict:
    """Allow prose and Markdown wrapping, never pick among competing objects.

    Decode from the first opening brace only. A malformed envelope must not
    expose an embedded task or a subsequent, attacker-chosen object.
    """
    if not isinstance(text, str) or len(text) > 65536:
        raise InvalidObject("Expected bounded JSON text")
    start = text.find("{")
    if start < 0 or any(c in text[:start] for c in '[]}"'):
        raise InvalidObject("Expected one JSON object")
    decoder = json.JSONDecoder(object_pairs_hook=pairs_hook, parse_constant=_finite, parse_float=_finite)
    try:
        obj, end = decoder.raw_decode(text, start)
    except RecursionError as exc:
        raise InvalidObject("Excessive JSON nesting") from exc
    if not isinstance(obj, dict) or any(c in text[end:] for c in '{}[]"'):
        raise InvalidObject("Expected one JSON object")
    return obj
