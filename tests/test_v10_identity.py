"""Only synthetic identity data. A proposal never authorizes a retail action."""

import asyncio
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agents import v10_identity as auth
from agents import v91_identity
from mcp_tools import retail_store


MAIL = "casey.river+orders@example.invalid"
ORDER = "I want to return two orders. Can you help me?"
CLAIM = f"I used {MAIL} for my purchases."
FULL = f"Sure, my name is Casey River. The ZIP code for my account is 53988. I used {MAIL} for the orders."
EXPECTED = ("find_user_id_by_email", {"email": MAIL})
HISTORY = [dict(role="user", content=ORDER), dict(role="assistant", content=v91_identity._CHALLENGE)]


def propose(message, *, turn=2, history=HISTORY, owner=None, bound=None):
    req = NS(turn=turn, message=message, history=[], retail_user_id=bound)
    board = NS(owner=owner)
    before = deepcopy((req, board, history))
    result = auth.identify(req, board, history)
    assert before == (req, board, history)
    return result


@pytest.mark.parametrize(
    "message",
    [
        CLAIM,
        FULL,
        f"Yes, I used {MAIL} for the order.",
        f"My full name is Casey River. I used {MAIL} when placing my order.",
        f"My account postal code is 53988. I used {MAIL} for my purchase.",
    ],
)
def test_purchase_address_must_be_an_exact_current_literal(message):
    assert propose(message) == EXPECTED


@pytest.mark.parametrize(
    "message",
    [
        "I could have used " + MAIL + " for my order.",
        f"I used {MAIL} for my orders, but not this one.",
        f"I used {MAIL} for the order, do not look up my account.",
        f"I used {MAIL} for my orders. I also use someone@example.invalid.",
        f"My friend used {MAIL} for my order.",
        f"Do not use {MAIL} for my account.",
        f"Please notify me at {MAIL} regarding the order.",
        f"Send a receipt to {MAIL} for my order.",
        f"I used {MAIL} for my mother's order.",
        f'The note said "I used {MAIL} for my order."',
        f"I used {MAIL} for my order?",
        f"My name is Casey River or Alex Snow. {CLAIM}",
        f"The ZIP code for my account is 53988 or 48309. {CLAIM}",
    ],
)
def test_no_new_route_for_ambiguous_or_unsupported_mail(message):
    assert propose(message) is None


@pytest.mark.parametrize(
    "prior",
    [
        "Please help me with my friend's order.",
        "I am not allowed to access these orders.",
        "My email is mock@example.invalid. I am returning the order.",
        "I could have used either robin@example.invalid or tori@example.invalid for my orders.",
        "I am unsure about the ZIP on this order.",
        "I don't consent to account access for these orders.",
        "Change the shipping address of my order.",
        "My name is Robin Gary. I have questions about my orders.",
        "I will not give permission to look up my order.",
    ],
)
def test_reject_unsafe_context_without_stitching_prior_fields(prior):
    history = [dict(role="user", content=prior), HISTORY[-1]]
    assert propose(FULL, history=history) is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"owner": "someone"},
        {"bound": "someone"},
        {"history": []},
        {"turn": 3},
        {"history": [HISTORY[0], dict(role="assistant", content="Please give your email.")]},
        {"history": [dict(role="user", content="Please begin."), *HISTORY]},
    ],
)
def test_only_the_first_dedicated_challenge_can_unlock_the_new_path(kwargs):
    assert propose(FULL, **kwargs) is None


def test_raw_provenance_must_approve_both_views(monkeypatch):
    guard = auth.source.lookup_from_input

    def reject_history(req):
        return None if req.history else guard(req)

    monkeypatch.setattr(auth.source, "lookup_from_input", reject_history)
    assert propose(FULL) is None


def test_failed_mailbox_does_not_trigger_another_lookup_or_account_enumeration():
    history = [
        dict(role="user", content=f"My email is {MAIL}."),
        dict(role="assistant", content="Those details didn't match. Please check your spelling."),
    ]
    for reply in [MAIL, "second@example.invalid", f"My email is {MAIL}.", FULL]:
        assert propose(reply, turn=3, history=history) is None
        message = auth.clarification(NS(message=reply), history)
        assert message and "@" not in message and MAIL not in message
    assert auth.clarification(NS(message=FULL), HISTORY) is None
    assert auth.clarification(NS(message=f"{MAIL} or b@example.invalid"), HISTORY)
    assert auth.clarification(NS(message="I'm not comfortable sharing that."), HISTORY)


def test_regular_v91_lookup_still_supported():
    assert propose(f"My email is {MAIL}.") == EXPECTED
    details = "My name is Casey River and my ZIP code is 53988."
    assert propose(details) == (
        "find_user_id_by_name_zip",
        dict(first_name="Casey", last_name="River", zip_code="53988"),
    )


@pytest.fixture
def shop(tmp_path, monkeypatch):
    owner = "casey_river_6612"
    other = "toni_grove_1827"

    def person(uid, first, last, email):
        return dict(
            user_id=uid,
            name=dict(first_name=first, last_name=last),
            email=email,
            address=dict(
                address1="9 Clover Avenue", address2="", city="Dublin", state="OH", zip="53988", country="USA"
            ),
            payment_methods={},
            orders=[],
        )

    users = {
        owner: person(owner, "Casey", "River", MAIL),
        other: person(other, "Toni", "Grove", "another@example.invalid"),
    }
    records = dict(users=users, orders={}, products={})
    source = tmp_path / "seed.json"
    payload = json.dumps(records, sort_keys=True).encode()
    source.write_bytes(payload)
    monkeypatch.setattr(retail_store, "EXPECTED_SEED_COUNTS", {k: len(v) for k, v in records.items()})
    store = retail_store.RetailStore(
        tmp_path / "evidence.sqlite", source, expected_seed_sha256=sha256(payload).hexdigest(), language="en"
    )
    return store, owner


def test_real_store_binds_exactly_one_account_only_after_tool_call(shop):
    store, owner = shop
    session = ("buyer", "single")
    store.begin_turn(*session)
    lookup = Mock(wraps=store.find_user_by_email)
    initial = store.business_snapshot()
    assert not propose(f"I used either {MAIL} or another@example.invalid for the order.")
    lookup.assert_not_called()
    method, args = propose(FULL)
    assert method == "find_user_id_by_email" and not store.bound_user_id(*session)
    assert lookup(*session, **args)["success"]
    lookup.assert_called_once_with(*session, email=MAIL)
    assert store.bound_user_id(*session) == owner
    assert propose(FULL, owner=owner) is None
    assert store.business_snapshot() == initial and not store.active_pending(*session)
    assert [row["event_type"] for row in store.list_events(*session)] == ["identity_bound"]


@pytest.mark.parametrize("known", [True, False])
def test_controller_uses_one_lookup_even_if_mail_is_repeated(shop, monkeypatch, known):
    from agents.retail_agent import RetailService

    class Scripted:
        def __init__(self):
            self.messages = self

        async def create(self, **kwargs):
            return NS(content=['{"goals":[]}'], stop_reason="end_turn")

    for flag in (
        "GUIDED_TOOLS",
        "SERVICE_V2",
        "TASKS_V3",
        "FLOW_V4",
        "COMPOSE_V5",
        "STATE_V6",
        "SEQUENCE_V62",
        "V7",
        "V8",
        "V9",
        "V10",
    ):
        monkeypatch.setenv("ORDERWEAVE_" + flag, "1")
    store, owner = shop
    provider = Scripted()
    service = RetailService(
        store,
        agent=object(),
        language="en",
        skill_library=object(),
        plan_client=provider,
        plan_model="planner",
        confirmation_client=provider,
        confirmation_model="classifier",
    )
    lookup = Mock(wraps=store.find_user_by_email)
    monkeypatch.setattr(store, "find_user_by_email", lookup)
    session = ("client", "chat")
    mailbox = MAIL if known else "unknown@example.invalid"
    initial = store.business_snapshot()

    async def simulate():
        first = await service.handle_turn(ORDER, *session)
        assert first.success and first.response == v91_identity._CHALLENGE
        lookup.assert_not_called()
        second = await service.handle_turn(FULL.replace(MAIL, mailbox), *session)
        assert second.success and second.response_guard["v7"]["path"] == "v10"
        if not known:
            for reply in (mailbox, "another@example.invalid"):
                response = await service.handle_turn(reply, *session)
                assert response.success and mailbox not in response.response
                assert not store.bound_user_id(*session)
        else:
            assert store.bound_user_id(*session) == owner
        lookup.assert_called_once()
        assert store.business_snapshot() == initial and not store.active_pending(*session)

    asyncio.run(simulate())
