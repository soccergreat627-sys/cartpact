"""OpenAI-compatible Chat Completions adapter for the existing Messages interface."""
from __future__ import annotations

import os

import httpx

from core import glm_chat as codec


def endpoint() -> str:
    raw = os.getenv("OPENAI_BASE_URL", "").strip()
    if not raw:
        raise ValueError("Set OPENAI_BASE_URL to the trusted Chat Completions API root")
    url = httpx.URL(raw)
    local = url.host in {"localhost", "127.0.0.1", "::1"}
    if (not url.host or url.userinfo or url.query or url.fragment or
            not (url.scheme == "https" or (url.scheme == "http" and local))):
        raise ValueError("OPENAI_BASE_URL requires HTTPS or loopback HTTP, without credentials/query")
    return str(url).rstrip("/")


class OpenAIChatClient:
    """Bind origin, credential and model set at startup. No implicit HTTP retries."""

    def __init__(self, models, *, transport=None):
        self._models = frozenset(models)
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key or not self._models or not all(self._models):
            raise ValueError("Set OPENAI_API_KEY and LLM_MODEL")
        self._url = endpoint() + "/chat/completions"
        self._client = httpx.AsyncClient(
            headers={"Authorization": "Bearer " + key}, transport=transport,
            timeout=httpx.Timeout(70, connect=12), trust_env=False, follow_redirects=False)
        self.messages = self

    async def create(self, **kwargs):
        model = kwargs.get("model")
        if model not in self._models:
            raise ValueError("Unconfigured request model")
        # Reuse just the frozen Messages <-> Chat block codec. Its public
        # functions expect a historical pin. Never change that global or let
        # the internal placeholder reach the wire, ledger or response.
        payload = codec.chat_request(**{**kwargs, "model": codec.MODEL})
        payload["model"] = model
        if (kwargs.get("extra_body") or {}).get("response_format") != {"type": "json_object"}:
            payload.pop("response_format", None)
        try:
            response = await self._client.post(self._url, json=payload)
        except httpx.HTTPError as exc:
            raise RuntimeError("Chat transport failure: " + type(exc).__name__) from None
        if not response.is_success:
            raise RuntimeError(f"Chat HTTP {response.status_code}")
        data = response.json()
        if not isinstance(data, dict) or data.get("model") != model:
            raise ValueError("Unexpected response model, use an exact deployment ID")
        result = codec.parse_response({**data, "model": codec.MODEL})
        result.model = model
        return result

    async def close(self):
        await self._client.aclose()
