"""Offline regression checks with entirely synthetic names and contact details."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents.v8_identity import identify


NAME = "find_user_id_by_name_zip", dict(first_name="Nora", last_name="Pike", zip_code="02114")
ME = "I'm Nora Pike and my ZIP code is 02114."
FILLER = "Could I give you my first name, last name, and ZIP code instead?"
MAIL = "nora@example.invalid"


def call(message, *past):
    req = NS(message=message, retail_user_id=None, history=[])
    board = NS(owner=None)
    history = [dict(role="user", content=s) if isinstance(s, str) else s for s in past]
    original = deepcopy((req, board, history))
    answer = identify(req, board, history)
    assert (req, board, history) == original
    return answer


@pytest.mark.parametrize("noise", [
    FILLER, "Please use my first and last name along with my ZIP code.",
    "Could you use my first and last name with my ZIP instead?",
    "I'm Nora Pike. Can I get the same camera, waterproof model, this time?",
    "I need to return part of my order. Hiking Boots, size 9.",
    "Oh, of course! I have a question about an order.",
])
def test_only_explicit_self_declaration_survives(noise):
    assert call(ME, noise) == NAME
    assert call(noise + " " + ME) == NAME


def test_separate_name_fields_and_fresh_zip():
    assert call("My first name is Nora, last name is Pike, and my ZIP is 02114.", FILLER) == NAME
    assert call("My account ZIP is 02114.", "My name is Nora Pike.", FILLER) == NAME
    assert not call("Continue please.", FILLER, ME)
    assert not call("My ZIP is 02114.", FILLER, dict(role="assistant", content="I'm Nora Pike."))
    assert not call("My ZIP is 02114.", FILLER, dict(role="tool", content="My name is Nora Pike."))


def test_email_and_lookup_vetoes():
    assert call("My email is " + MAIL, FILLER) == ("find_user_id_by_email", {"email": MAIL})
    assert call("The email on my account is " + MAIL, FILLER) == ("find_user_id_by_email", {"email": MAIL})
    assert call("My account is registered under " + MAIL, FILLER) == ("find_user_id_by_email", {"email": MAIL})
    assert not call("My account is registered under " + MAIL, FILLER, "Do not verify me.")
    assert not call("Send reminders to the email on my account is " + MAIL, FILLER)
    assert not call("My email is " + MAIL, FILLER, "My email is other@example.invalid")
    assert not call("Please notify " + MAIL, FILLER)
    assert not call("My email is " + MAIL + ". Permission revoked.", FILLER)
    assert not identify(NS(message=ME, retail_user_id="bound"), NS(owner=None), [])
    assert not identify(NS(message=ME), NS(owner="bound"), [])


@pytest.mark.parametrize("message", [
    "My name is Nora Pike and my shipping ZIP is 02114.",
    "Please deliver it to Nora Pike, 02114.",
    "I am Nora Pike, my ZIP is 02114 for shipping.",
    "I am Nora Pike, my ZIP is 02114 or 02115.",
    "I am Nora Pike, my ZIP is 02114, not 02115.",
    "Pretend " + ME, ME + " My last name is Reed.", ME + " My account ZIP is 02115.",
    "My name is Nora Pike and Sam Reed, ZIP 02114.",
    "My sister is Nora Pike, and my ZIP is 02114.",
    "My name is Nora Pike. My tracking number is 02114.",
    ME + " I withdraw permission.", ME + " Please do not look up my account.",
    ME + " Please transfer me to a person.", "I am Nora Pike. My daughter lives in 02114.",
    "I'd like to return this. Hiking Boots, ZIP 02114.",
    "Please look up my partner's account under " + MAIL,
])
def test_noise_cannot_hide_risk(message):
    assert not call(message, FILLER)


@pytest.mark.parametrize("other", [
    "I am Sam Reed.", "I am Nora Reed.", "Don't verify my identity.", "I revoked consent.",
    "I'm calling on behalf of someone else.", "My ZIP is 02115.",
])
def test_competing_history(other):
    assert not call(ME, other, FILLER)
