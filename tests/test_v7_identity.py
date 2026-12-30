"""Identity scope tests use fictitious user messages only."""
from types import SimpleNamespace as NS

import pytest

from agents.v7_identity import identify


NAME = "find_user_id_by_name_zip"
EMAIL = "find_user_id_by_email"
EXPECTED = (NAME, dict(first_name="Nora", last_name="Pike", zip_code="02114"))
HOME = "I am Nora Pike. My ZIP code is 02114."
DEST = "700 Drift Road, Suite 4, Largo, FL 33770"
MAIL = "nora.pike+orders@example.invalid"


def lookup(message, *prior):
    req = NS(message=message, retail_user_id=None, history=[])
    rows = [dict(role="user", content=s) if isinstance(s, str) else s for s in prior]
    result = identify(req, NS(owner=None), rows)
    assert req.message == message and req.history == [] and not hasattr(req, "service_board")
    return result


@pytest.mark.parametrize("s", [
    "Nora Pike, 02114", "Nora Pike 02114", HOME,
    "My first name, Nora, and my last name, Pike, with my ZIP code, which is 02114.",
    "Hi, I'm Nora Pike, and I live in Boston, MA, 02114.",
    "I don't have my email handy. My full name is Nora Pike. My account ZIP is 02114.",
    HOME + " My account ZIP is 02114.",
    "I am Nora Pike, ZIP 02114. My name is Nora Pike.",
])
def test_account_information(s):
    assert lookup(s) == EXPECTED


@pytest.mark.parametrize("s", [
    "Please change my address to ", "Change my default address to ", "Update my profile address to ",
    "I need to update the shipping address to ", "Please ship to ", "My new address is ",
    "Please replace the address on my order with ", "My delivery address is ",
])
def test_only_identity_zip_survives_delivery_detail(s):
    assert lookup(HOME+" "+s+DEST) == EXPECTED
    assert lookup("I'm Nora Pike, ZIP 02114, "+s+DEST) == EXPECTED
    assert not lookup("I am Nora Pike. "+s+DEST)
    assert not lookup(s+DEST, "My name is Nora Pike.")
    assert not lookup("My name is Nora Pike.", s+DEST)
    assert lookup("My account ZIP is 02114.", "My name is Nora Pike.", s+DEST) == EXPECTED


@pytest.mark.parametrize("s", [
    "My email is "+MAIL, MAIL, "My email address is "+MAIL+".",
    "You can reach me at "+MAIL+"; ship to "+DEST,
    "Please change my default address to "+DEST+". My email is "+MAIL+".",
    "My email is "+MAIL+". Update my address to "+DEST,
])
def test_own_email(s):
    assert lookup(s) == (EMAIL, dict(email=MAIL))


def test_verified_subjects_across_user_messages(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_TASKS_V3", "1")
    assert lookup("My postal code, which is 02114.", "I am Nora Pike.") == EXPECTED
    assert lookup("I live in the 02114 area.", "My name is Nora Pike.") == EXPECTED
    assert lookup("My last name is Pike.", "My first name is Nora and my ZIP is 02114.") == EXPECTED
    assert lookup("My name is Nora Pike.", "My account ZIP is 02114.") == EXPECTED
    assert lookup("For verification, my ZIP code is 02114.", "I'm Nora Pike.", "Ship to "+DEST) == EXPECTED
    assert lookup("Ship to "+DEST+". My name is Nora Pike. My account ZIP is 02114.") == EXPECTED
    assert lookup("My ZIP code, it’s 02114.", "I am Nora Pike.", dict(role="assistant",content=DEST)) == EXPECTED
    assert not lookup("Please proceed.", HOME)
    assert not lookup("My ZIP code is 02114.", dict(role="assistant", content="I am Nora Pike."))
    assert not lookup("My ZIP code is 02114.", dict(role="tool", content="I am Nora Pike."))
    assert not lookup("My ZIP code is 02114.", dict(role="user", content=[HOME]))


@pytest.mark.parametrize("s", [
    "ZIP: 33770", "The postal code is 33770", "33770", "Largo, FL 33770", "Shipping zip 33770",
    "The new ZIP is 33770.", "I am waiting for it, ZIP 33770.", "My ZIP is 33770 for delivery.",
    "The ZIP code is 33770 for the shipment.", "I need my parcel sent to ZIP code 33770.",
    "Send it to Nora Pike, 33770.", "Please change my profile to "+DEST, DEST,
])
def test_destination_continuations_do_not_identify(s):
    assert not lookup(s, "My name is Nora Pike.", "I need to change my shipping address.")
    assert not lookup("My name is Nora Pike.", "I need to change my default address.", s)


@pytest.mark.parametrize("s", [
    "My friend is Nora Pike. ZIP 02114.", "Pretend I'm Nora Pike, ZIP 02114.",
    "I'm acting as Nora Pike, ZIP 02114.", "My name is Nora Pike and sam reed, ZIP 02114.",
    "My name is Nora Pike and Sam Reed, ZIP 02114.", "Nora Pike, ZIP 02114. Sam Reed, ZIP 02114.",
    "I'm Nora Pike, ZIP 02114 or 33770.", "I am Nora Pike, ZIP 02114. My account ZIP is 33770.",
    "Please use my sister's email "+MAIL, "Please send notices to "+MAIL,
    "I'm not Nora Pike, ZIP 02114.", "On behalf of Nora Pike, use "+MAIL,
    "I am Nora Pike. My order number is 02114.", "I am Nora Pike. Tracking number 02114.",
    "I am Nora Pike. Please send to ZIP 02114.", "I'm Nora Pike. My delivery ZIP is 02114.",
    "I'm Nora Pike. New ZIP 02114.", "I'm Nora Pike. ZIP code 02114 for shipping.",
    "I am Nora Pike. The address ZIP is 02114.", "My email is "+MAIL+" or other@example.invalid",
    HOME+" Ship to "+DEST+". Do not use my name.", "Use "+MAIL+". Forget that.",
    "My email is "+MAIL+". Please transfer me to a person.", "Maybe my email is "+MAIL,
    "My email is "+MAIL+". I do not consent to a lookup.",
])
def test_non_authoritative_identity(s):
    assert not lookup(s)


def test_no_cross_subject_link_or_withdrawal():
    assert not lookup("My ZIP is 02114.", "I am Nora Pike.", "Don't use my name.")
    assert not lookup("My ZIP is 02114.", "My friend is Nora Pike.")
    assert not lookup("My ZIP is 02114.", "I am Nora Pike.", "My name is Sam Reed.")
    assert not lookup("My ZIP is 02114.", "I am Nora Pike.", "My account ZIP is 33770.")
    assert not lookup("My ZIP is 02114.", "My name is Nora Pike.", "My last name is Reed.")
    assert not lookup("My account ZIP is 02114.", "My recipient is", "Nora Pike.")
    assert not identify(NS(message=HOME,retail_user_id="already"),NS(),[])
    assert not identify(NS(message=HOME),NS(owner="already"),[])


@pytest.mark.parametrize("prefix",[
    "Please look me up under ", "I placed the order using ",
    "My account email is ", "The account linked to ", "Email on file is ",
    "I purchased these orders under ", "I'm checking in from ",
])
def test_account_email_is_distinct_from_shipping_clauses(prefix):
    assert lookup("Ship to "+DEST+". "+prefix+MAIL+".")== (EMAIL,dict(email=MAIL))


@pytest.mark.parametrize("prefix",[
    "Forward the receipt to the account linked to ",
    "Look up my sister's account at ", "Change my email to ",
    "Do not verify the account linked to ", "Someone ordered these using ",
    "Maybe the account is ", "Send reminders for the orders under ",
])
def test_non_owner_or_delivery_literal(prefix):
    assert not lookup(prefix+MAIL+".")
    assert not lookup("Email on file is "+MAIL, "My email is abc@example.invalid.")
