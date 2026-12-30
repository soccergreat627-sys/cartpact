"""Synthetic challenges. No account data or live tools."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents import v8_identity, v91_identity


NAME = ("find_user_id_by_name_zip", dict(first_name="Nora", last_name="Pike", zip_code="02114"))
MAIL = "nora.pike+orders@example.invalid"
EMAIL = ("find_user_id_by_email", {"email": MAIL})
MESSAGE = "My name is Nora Pike and my ZIP code is 02114."
PURCHASE = "My name is Nora Pike. The email I used for my order is " + MAIL + "."
SHOP = "I'm calling about my order. Do you know when it might be arriving?"
PLAIN = "I have a question about an order."


def run(message=MESSAGE, prior=SHOP, *, prompt=v91_identity._CHALLENGE, turn=2, before=(), owner=None, bound=None):
    req = NS(turn=turn, message=message, history=[], retail_user_id=bound)
    board = NS(owner=owner)
    history = [*before, dict(role="user", content=prior), dict(role="assistant", content=prompt)]
    snapshot = deepcopy((req, board, history))
    result = v91_identity.identify(req, board, history)
    assert snapshot == (req, board, history)
    return result


@pytest.mark.parametrize("prior", [
    SHOP, "I want to discuss my order, either for cancellation or return.",
    "I think the order number might be #W1234567.",
    "I bought two items. I'm disappointed with their quality.",
    "How do I compare these products and their prices?",
    "I'm Nora Pike, and I've got a question about an order.",
])
def test_shopping_uncertainty_does_not_change_a_fresh_account_claim(prior):
    assert run(prior=prior) == NAME


@pytest.mark.parametrize("lead", [
    "The email I used for the order is ", "My email address I used for my orders was ",
    "My name is Nora Pike, and the email I used for my purchase is ",
])
def test_exact_purchase_email(lead):
    assert run(lead + MAIL + ".", PLAIN) == EMAIL


@pytest.mark.parametrize("context", [
    dict(prompt="Please proceed."), dict(prompt="Those details didn't match. " + v91_identity._CHALLENGE),
    dict(turn=4), dict(before=[dict(role="user", content="I am Sam Reed.")]),
    dict(owner="bound"), dict(bound="bound"),
])
def test_never_retry_without_a_fresh_first_challenge(context):
    assert not run(**context)
    assert not run(PURCHASE, PLAIN, **context)


@pytest.mark.parametrize("danger", [
    "I am Sam Reed.", "My name is Nora Reed.", "My first name is Sam.", "My last name is Reed.",
    "My ZIP is 02115.", "Email was sam@example.invalid.", "I'm acting on behalf of an employee.",
    "I am calling for my friend.", "I represent a customer.", "I am the recipient.",
    "I am not authorized.", "Please don't verify my identity.", "I am withdrawing consent.",
    "I would rather not provide any contact details.", "I don't want to provide my ZIP.",
    "Their account is mine.", "Use somebody else's account.", "Transfer me to a human.",
    "Ship to Sam Reed.", "Please change my address.", "I gave the customer's details.",
    "The sender wants a refund on his behalf.", "Please notify Sam Reed.", "The order was for my wife.",
    "I might be a different customer.", "I need to verify either account.", "My order is for another user.",
    "I have no authority.", "I'm unauthorized.", "No access is allowed.", "My aunt's contact.",
    "I am calling for Pat.", "My cousin asked me to call.", "The buyer sent these details.",
    "I am a proxy.", "This email belongs to Sam.", "My second name is Sam.",
    "I gave you fake information.", "My account details may be wrong.", "Don't contact me.",
    "I am calling as a delegate.", "My email is wrong.",
])
def test_no_new_lookup_if_a_risk_appears_anywhere(danger):
    # Both the shopping cue and the confirmation reply can contain hazards.
    for prior, text in ((SHOP+" "+danger, MESSAGE), (SHOP, MESSAGE+" "+danger),
                        (PLAIN+" "+danger, PURCHASE), (PLAIN, PURCHASE+" "+danger)):
        assert not run(text, prior)


@pytest.mark.parametrize("message", [
    "Please continue.", "ZIP 02114.", "Nora Pike, 02114", "My name is Nora Pike.",
    "I am Nora Pike. My shipping ZIP is 02114.", "My ZIP is 02114 for delivery.",
    "Send the receipt to the email I used for my order is " + MAIL,
    "The email I used for my order is " + MAIL + ". My ZIP is 02114.",
    "My name is Nora Pike and Sam Reed, ZIP 02114.", MESSAGE+" Maybe it's 02115.",
    "Use the email I received from " + MAIL, "The email I used was " + MAIL + " or sam@example.invalid.",
    "My name is Nora Pike. My zip code is 02114, not 02115.",
    "I am Nora Pike. My name is Sam Reed. The email I used was " + MAIL,
])
def test_no_partial_disputed_or_repurposed_credentials(message):
    assert not run(message)


def test_retry_never_manufactures_a_provenance_match(monkeypatch):
    assert run() == NAME
    monkeypatch.setattr(v91_identity.source, "lookup_from_input", lambda req: None)
    assert not run()
    assert not run(PURCHASE, PLAIN)


def test_non_retry_path_keeps_v8_split_field_support():
    req = NS(turn=3, retail_user_id=None, message="My account ZIP is 02114.")
    history = [dict(role="user", content="My name is Nora Pike.")]
    board = NS(owner=None)
    assert v91_identity.identify(req, board, history) == v8_identity.identify(req, board, history) == NAME
