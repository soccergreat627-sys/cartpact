"""Synthetic V3 identity checks. No account access or model calls."""
from types import SimpleNamespace as NS

import pytest

from agents.retail_provenance import ProvenanceHook, _evidence, lookup_from_input

NAME = "find_user_id_by_name_zip"
INTRO = "Hi, I'm Erin Vale."
LOCATION = "I'm in the Big Apple, specifically in 10108. Could we proceed with the ZIP code?"
ARGS = {"first_name": "Erin", "last_name": "Vale", "zip_code": "10108"}


def request(text, intro=INTRO):
    return NS(message=text, service_board=NS(), retail_user_id=None, turn=2, history=[
        {"role": "user", "content": intro},
        {"role": "assistant", "content": "Please provide your account ZIP."},
    ])


def test_zip_suggestion_and_call_agree_and_bound_account_will_not_repeat(monkeypatch):
    req = request(LOCATION)
    monkeypatch.delenv("ORDERWEAVE_TASKS_V3", raising=False)
    assert not lookup_from_input(req)
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "0")
    assert not _evidence(req)[2]
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    assert lookup_from_input(req) == (NAME, ARGS)
    ctx = NS(agent=NS(language="en"), req=req, state={})
    hook = ProvenanceHook()
    body = {"tools": [{"name": NAME}], "system": ""}
    hook.pre_model(ctx, body)
    assert body["tools"] and NAME in body["system"]
    assert hook.pre_tool(ctx, NAME, ARGS) is None
    assert hook.pre_tool(ctx, NAME, dict(ARGS, zip_code="10109"))
    ctx.state["bound_by_lookup"] = True
    hook.pre_model(ctx, body)
    assert not body["tools"] and hook.pre_tool(ctx, NAME, ARGS)
    req.retail_user_id = "already-bound"
    assert lookup_from_input(req) is None


@pytest.mark.parametrize("text", [
    "I live in 02141. Please use this ZIP for verification.",
    "I’m in Cambridge, more specifically in 02141. Can you use my postal code?",
    "I reside in 02141. Could we verify with that ZIP?",
])
def test_other_phrasings_preserve_leading_zero(monkeypatch, text):
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    assert lookup_from_input(request(text)) == (NAME, dict(ARGS, zip_code="02141"))


@pytest.mark.parametrize("text", [
    "I live in 10108.", "I live in 10108. Do not use that ZIP.",
    "She's in 10108. Please use her ZIP.", "I'm in my friend's town, specifically in 10108. Please use this ZIP.",
    "I live in 10108 or 10109. Please use this ZIP.", "I live in 10108-1234. Please use this ZIP.",
    "I live in 101081. Please use this ZIP.", "My order is in 10108. Could we proceed with the ZIP code?",
    "I'm in shipping, specifically in 10108. Please use the ZIP.",
    "Send the order to 10108. Please use this ZIP.", "I'm in 10108. Could you use her ZIP?",
    "Maybe I'm in 10108. Please use this ZIP.", "I'm not in 10108. Can you use this ZIP?",
    "I'm in the wrong city, specifically in 10108. Can we proceed with the ZIP code?",
    LOCATION + " Actually, that's not correct.", "Could we proceed with the ZIP code?",
])
def test_no_zip_inference_from_ambiguous_or_unrelated_digits(monkeypatch, text):
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    req = request(text)
    assert not lookup_from_input(req)
    assert not _evidence(req)[2]


@pytest.mark.parametrize("intro", [
    "I'm Erin Vale and Lou Cole.", "I am speaking for my sister, Erin Vale.",
    "I'm Erin Vale and lou cole.", "I'm Erin Vale, checking for Lou Cole.",
    "Erin Vale. Lou Cole.", "Erin Vale, ZIP 02141.", "My first name is Erin.",
])
def test_no_link_to_ambiguous_or_conflicting_history(monkeypatch, intro):
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    req = request(LOCATION, intro)
    assert not lookup_from_input(req)
    assert ProvenanceHook().pre_tool(NS(req=req, agent=NS(language="en"), state={}), NAME, ARGS)


def test_never_take_values_from_assistant_or_tool(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    req = request("Let's proceed.")
    req.history.extend({"role": role, "content": LOCATION} for role in ("assistant", "tool"))
    assert not lookup_from_input(req) and not _evidence(req)[2]
