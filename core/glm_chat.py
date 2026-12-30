"""Zhipu Chat Completions transport for OrderWeave's Messages interface.

Only text, function calls and function results are supported. Tool requests
are parsed as data. This transport has no tool execution or access authority.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import math
from types import SimpleNamespace
from typing import Any

import httpx

BASE = "https://open.bigmodel.cn/api/paas/v4"
MODEL = "glm-4-flashx-250414"
JSON_OUTPUT = contextvars.ContextVar("glm_json_output", default=False)


class GLMError(RuntimeError):
    pass


def _text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list) and all(isinstance(b, dict) and b.get("type") == "text" for b in value):
        return "\n".join(b["text"] for b in value)
    raise GLMError("Expected text or text blocks")


def chat_request(**kw) -> dict:
    if kw["model"] != MODEL:
        raise GLMError("Unexpected model")
    messages = []
    if kw.get("system"):
        messages.append({"role": "system", "content": _text(kw["system"])})
    for message in kw["messages"]:
        role = message["role"]
        if role not in {"user", "assistant"}:
            raise GLMError("Unsupported message role")
        content = message["content"]
        if isinstance(content, str):
            messages.append({"role": role, "content": content})
            continue
        texts, calls = [], []
        for block in content:
            kind = block["type"]
            if kind == "text":
                texts.append(block["text"])
            elif kind == "tool_use" and role == "assistant":
                calls.append({"type": "function", "id": block["id"], "function": {
                    "name": block["name"], "arguments": json.dumps(block["input"], ensure_ascii=False)}})
            elif kind == "tool_result" and role == "user":
                messages.append({"role": "tool", "tool_call_id": block["tool_use_id"],
                                 "content": _text(block["content"])})
            else:
                raise GLMError("Unsupported content block")
        if texts or calls:
            row = {"role": role, "content": "\n".join(texts)}
            if calls:
                row["tool_calls"] = calls
            messages.append(row)
    payload = {"model": MODEL, "messages": messages, "max_tokens": kw["max_tokens"],
               "temperature": float(kw.get("temperature", 0)), "stream": False}
    if JSON_OUTPUT.get() or (kw.get("extra_body") or {}).get("response_format") == {"type": "json_object"}:
        payload["response_format"] = {"type": "json_object"}
    if kw.get("tools"):
        payload["tools"] = [{"type": "function", "function": {
            "name": tool["name"], "description": tool.get("description", ""),
            "parameters": tool["input_schema"]}} for tool in kw["tools"]]
        payload["tool_choice"] = "auto"
    if kw.get("stop_sequences"):
        payload["stop"] = kw["stop_sequences"]
    return payload


def _object(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Duplicate tool argument")
    return result


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Non-finite tool argument")
    return value


def parse_response(data: dict) -> SimpleNamespace:
    try:
        return _parse(data)
    except (IndexError, KeyError, TypeError, AttributeError, RecursionError):
        raise GLMError("Malformed GLM response") from None


def _parse(data):
    if data.get("model") != MODEL:
        raise GLMError("Unexpected response model")
    raw_usage = data.get("usage") or {}
    p, c = raw_usage.get("prompt_tokens"), raw_usage.get("completion_tokens")
    if type(p) is not int or type(c) is not int or p <= 0 or c < 0:
        raise GLMError("Missing or malformed token usage")
    if not isinstance(data.get("choices"), list) or len(data["choices"]) != 1:
        raise GLMError("Expected exactly one completion")
    choice = data["choices"][0]
    finish = choice["finish_reason"]
    if finish not in {"stop", "length", "tool_calls"}:
        raise GLMError("Model did not finish normally")
    msg = choice["message"]
    blocks = []
    if msg.get("content"):
        blocks.append({"type": "text", "text": _text(msg["content"])})
    ids = set()
    calls = msg.get("tool_calls") or []
    if finish == "length" and calls:
        raise GLMError("Truncated tool request")
    if finish == "tool_calls" and not calls:
        raise GLMError("Missing function calls")
    for call in calls:
        fn = call["function"]
        try:
            values = json.loads(fn["arguments"], object_pairs_hook=_object, parse_constant=_finite, parse_float=_finite)
        except (ValueError, TypeError) as exc:
            raise GLMError("Invalid arguments in tool request") from exc
        if (call.get("type") != "function" or not isinstance(values, dict)
                or not isinstance(call.get("id"), str) or not call["id"].strip() or call["id"] in ids
                or not isinstance(fn.get("name"), str) or not fn["name"].strip()):
            raise GLMError("Invalid function call")
        ids.add(call["id"])
        blocks.append({"type": "tool_use", "name": fn["name"], "id": call["id"], "input": values})
    if not blocks:
        raise GLMError("Empty model output")
    reason = "tool_use" if calls else ("max_tokens" if finish == "length" else "end_turn")
    return SimpleNamespace(id=data.get("id"), content=blocks, model=MODEL, stop_reason=reason,
                           usage=SimpleNamespace(input_tokens=p, output_tokens=c))


class GLMChatClient:
    """Pin the origin and model. Never forward the key to worker processes."""

    def __init__(self, key: str, *, meter=None, transport=None):
        if not key.strip():
            raise ValueError("Empty GLM key")
        self.messages = self
        self._meter = meter
        self._client = httpx.AsyncClient(
            headers={"Authorization": "Bearer " + key.strip()}, timeout=httpx.Timeout(70, connect=12),
            trust_env=False, follow_redirects=False, transport=transport)

    async def create(self, **kwargs):
        payload = chat_request(**kwargs)
        for attempt in range(4):
            slot = self._meter.reserve() if self._meter else None
            try:
                response = await self._client.post(BASE + "/chat/completions", json=payload)
            except httpx.HTTPError as exc:
                raise GLMError("GLM transport failure: " + type(exc).__name__) from None
            if not response.is_success:
                try:
                    code = str(response.json().get("error", {}).get("code", ""))
                except (ValueError, AttributeError):
                    code = ""
                if self._meter:
                    self._meter.reject(slot, response.status_code)
                if response.status_code == 429 and code in {"1302", "1305"} and attempt < 3:
                    await asyncio.sleep(1.5 * 2**attempt)
                    continue
                raise GLMError(f"GLM HTTP {response.status_code} code {code if code.isdigit() else 'unknown'}")
            data = response.json()
            if self._meter:
                self._meter.settle(slot, data)
            return parse_response(data)
        raise GLMError("Retry limit reached")

    async def close(self):
        await self._client.aclose()
