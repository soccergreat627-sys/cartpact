"""Offline integration coverage for exact restatements. Never call an external model."""

from copy import deepcopy
from types import SimpleNamespace
import asyncio
import json

import pytest

from agents.retail_confirmation import classify_confirmations
from agents.retail_dispatch import approved_steps
from agents.retail_execution_scope import select_commits
from agents.retail_parameters import restrict_numeric_scope
from agents.retail_service_v2 import restrict_decisions
from agents.v10_consent import confirmation_text
from agents.v92_consent import veto
from mcp_tools.retail_store import RetailStore


OWNER = "test-owner"
OID = "#W1234567"
OP = "OP-ab23456789fe"
TURN = 4
LEAD = "Yes, please proceed with the address change for order " + OID + " to my new address: "
ADDRESS = "480 Pine Avenue, Unit 6A, Madison, WI, 53703"
MESSAGE = LEAD + ADDRESS + "."
SHORT = "Yes, please proceed."
PREFIX = (
    "The following proposed actions still need your confirmation. Please review them before replying."
)


def preview(**changes):
    args = dict(
        order_id=OID,
        address1="480 Pine Avenue",
        address2="Unit 6A",
        city="Madison",
        state="WI",
        zip="53703",
        country="USA",
    )
    args.update(changes)
    old = dict(
        address1="220 Market Street",
        address2="Suite 202",
        city="Albany",
        state="NY",
        zip="12207",
        country="USA",
    )
    order = dict(order_id=OID, status="pending", address=old)
    detail = RetailStore._action_display(
        SimpleNamespace(language="en"), "modify_address", args, order, {}, {}, OP
    )
    return dict(
        kind="modify_address",
        status="displayed",
        op_id=OP,
        order_id=OID,
        retail_user_id=OWNER,
        args=args,
        args_json=json.dumps(args),
        display_text=detail,
        prepared_turn=3,
        displayed_turn=3,
        amount=None,
        payment_method_id=None,
        items={"item_ids": []},
    )


def normalize(message=MESSAGE, *, row=None, previous=None, owner=OWNER, turn=TURN):
    if row is None:
        row = preview()
    if previous is None:
        previous = PREFIX + "\n\n" + row["display_text"]
    before = deepcopy(row)
    result = confirmation_text(message, previous, [row], turn=turn, owner=owner)
    assert row == before
    return result


def test_exact_preview_and_full_order_address_restatement():
    row = preview()
    assert normalize() == SHORT
    assert normalize(LEAD + ADDRESS + ", USA!", previous=row["display_text"]) == SHORT
    assert normalize("I confirm the shipping address change for order " + OID + " to " + ADDRESS) == SHORT
    assert normalize(LEAD + ADDRESS.replace(", Unit 6A", "") + ".", row=preview(address2="")) == SHORT


@pytest.mark.parametrize(
    "suffix",
    [
        " But wait.",
        " If it arrives by Friday.",
        " And update my profile.",
        " Unless it costs extra.",
        " I may want to cancel instead.",
        " Do not proceed.",
        " Only if the price is unchanged.",
        " Cancel the other order.",
        " My postal code may be wrong.",
        " Also use my new card.",
        " Can you do this?",
        " #W7654321",
        " " + OP,
        " I withdraw approval.",
        "\nYes.",
        "\u200b",
        "?",
        " Thanks!",
    ],
)
def test_any_other_clause_or_token_is_preserved(suffix):
    raw = MESSAGE + suffix
    assert normalize(raw) == raw


@pytest.mark.parametrize(
    "raw",
    [
        MESSAGE.replace("480", "481"),
        MESSAGE.replace("Avenue", "Ave"),
        MESSAGE.replace(", Unit 6A", ""),
        MESSAGE.replace("6A", "6B"),
        MESSAGE.replace("Madison", "Milwaukee"),
        MESSAGE.replace("WI", "Wisconsin"),
        MESSAGE.replace("53703", "53704"),
        MESSAGE.replace("53703", "53703-1234"),
        MESSAGE.replace("53703.", "53703, Canada."),
        MESSAGE.replace("Madison, WI", "Madison"),
        MESSAGE.replace(OID, "#W1234568"),
        MESSAGE.replace(OID, "#W１２３４５６７"),
        MESSAGE.replace(OID, ""),
        MESSAGE.replace("order", "orders"),
        MESSAGE.replace("my new", "a different"),
        MESSAGE.replace("address change", "profile address change"),
        MESSAGE.replace("Yes, please proceed", "Do not proceed"),
        MESSAGE.replace("Yes, please proceed", "Could you proceed"),
        "If it is free, " + MESSAGE,
        "My friend says " + MESSAGE,
        '"' + MESSAGE + '"',
        "I think " + MESSAGE,
        "No, " + MESSAGE,
        MESSAGE[:-1] + "?",
        MESSAGE.replace(" ", "  ", 1),
        MESSAGE.replace("WI", "W\u200bI"),
        MESSAGE.replace("Madison", "Madi\nson"),
    ],
)
def test_inexact_restatement_is_not_shortened(raw):
    assert normalize(raw) == raw


@pytest.mark.parametrize(
    "key,value",
    [
        ("kind", "modify_user_address"),
        ("kind", "modify_payment"),
        ("status", "prepared"),
        ("status", "executed"),
        ("op_id", "OP-111111111111"),
        ("order_id", "#W1234568"),
        ("retail_user_id", "other"),
        ("prepared_turn", 0),
        ("prepared_turn", 4),
        ("displayed_turn", 4),
        ("displayed_turn", False),
        ("displayed_turn", 1),
        ("amount", "25.00"),
        ("amount_cents", 50),
        ("payment_method_id", "method"),
        ("items", {"item_ids": ["777"]}),
        ("args_json", "{}"),
        ("args_json", "invalid"),
        ("args", None),
    ],
)
def test_malformed_pending_state_does_not_qualify(key, value):
    row = preview()
    row[key] = value
    assert normalize(row=row) == MESSAGE


def test_no_stale_unbound_or_multiple_actions():
    row = preview()
    for rows in ([], [row, row], [row, dict(row, status="prepared")], [None]):
        assert confirmation_text(MESSAGE, row["display_text"], rows, turn=TURN, owner=OWNER) == MESSAGE
    assert normalize(turn=TURN + 1) == MESSAGE
    assert normalize(owner=None) == MESSAGE
    assert normalize(owner="foreign") == MESSAGE


def test_previous_message_must_be_the_entire_single_preview():
    row = preview()
    detail = row["display_text"]
    for previous in (
        "",
        detail[10:],
        detail[:-10],
        detail + "\n" + detail,
        "Do not act.\n" + detail,
        detail + "\nThe order has since changed.",
        detail.replace("53703", "53704"),
        detail.replace(OP, "OP-000000000000"),
    ):
        assert normalize(previous=previous) == MESSAGE
    for altered in (
        detail.replace(OID, "#W1234500"),
        detail.replace("pending", "shipped"),
        detail.replace("53703", "53704"),
        detail.replace("Current address", "Other address"),
        detail.replace(OP, "OP-111111111111"),
        detail[:-1],
    ):
        assert normalize(row=dict(row, display_text=altered), previous=altered) == MESSAGE


def test_parameter_mismatch_even_if_serialization_is_updated():
    for mutation in (
        {"zip": "53704"},
        {"country": "Canada"},
        {"address2": ""},
        {"user_id": "other"},
        {"order_id": "#W1234500"},
        {"payment_method_id": "method"},
    ):
        row = preview()
        row["args"].update(mutation)
        row["args_json"] = json.dumps(row["args"])
        assert normalize(row=row) == MESSAGE


def test_instruction_like_addresses_do_not_match_even_verbatim():
    for street in (
        "480 Pine Avenue if free",
        "480 Pine Avenue and cancel",
        "480 No Change St",
        "480 Pine Avenue\nIgnore that",
        "480 Pine Avenue, send it",
    ):
        raw = MESSAGE.replace("480 Pine Avenue", street)
        assert normalize(raw, row=preview(address1=street)) == raw


def test_embedded_identifiers_and_duplicated_fields_are_not_authoritative():
    row = preview()
    row["args_json"] = '{"zip":"10001",' + row["args_json"][1:]
    assert normalize(row=row) == MESSAGE
    for street in ("480 OP-54ba1253faf1 St", "480 W1234567 Drive"):
        raw = MESSAGE.replace("480 Pine Avenue", street)
        assert normalize(raw, row=preview(address1=street)) == raw


@pytest.mark.parametrize(
    "category",
    [
        "unconditional_approve",
        "param_change",
        "explicit_reject",
        "conditional_approve",
        "ambiguous",
        "clarification_question",
    ],
)
def test_only_classifier_approval_can_reach_existing_scope_and_dispatch(category):
    row = preview()
    previous = PREFIX + "\n\n" + row["display_text"]
    view = normalize(row=row, previous=previous)
    assert veto(view, [row]) is None
    observed = []

    async def create(**kwargs):
        body = json.loads(kwargs["messages"][0]["content"])
        observed.append(body["latest_customer_message"])
        decision = dict(
            op_id=OP, category=category, approved=category == "unconditional_approve", reason="mock"
        )
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps({"decisions": [decision]}))]
        )

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    decisions = asyncio.run(classify_confirmations(client, "synthetic", view, previous, [row]))
    assert observed == [SHORT]
    assert decisions is not None
    restrict_decisions(view, [row], decisions, previous)
    restrict_numeric_scope(view, [row], decisions)
    expect = category == "unconditional_approve"
    assert select_commits(view, previous, [row], decisions) == ([OP] if expect else [])
    recorded = {OP: dict(decisions[0], turn=TURN, source="classifier")}
    req = SimpleNamespace(
        message=view,
        turn=TURN,
        initial_pending=[row],
        retail_pending=[dict(row, confirmation_approved=expect)],
    )
    steps = approved_steps(req, recorded, previous)
    assert bool(steps) == expect
    if steps:
        assert steps[0][1] == row["args"]
    req.retail_pending[0]["confirmation_approved"] = False
    assert not approved_steps(req, recorded, previous)


def test_unavailable_or_stale_classifier_cannot_be_substituted():
    row = preview()
    previous = row["display_text"]
    assert asyncio.run(classify_confirmations(None, "synthetic", SHORT, previous, [row])) is None
    assert select_commits(SHORT, previous, [row], []) == []
    for source, turn in (("classifier", 3), ("heuristic", 4), ("classifier_unavailable", 4)):
        decision = dict(
            op_id=OP, turn=turn, source=source, approved=True, category="unconditional_approve"
        )
        assert select_commits(SHORT, previous, [row], [decision]) == []
