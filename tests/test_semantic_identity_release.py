"""Identity progress must neither hard-stop new evidence nor grant account access."""
from types import SimpleNamespace

import pytest

from agents.semantic_controller import identify
from agents.core.identity.lookup import EMAIL_CHALLENGE
from agents.semantic_identity import challenged_email, identity_stalled
from test_semantic_candidates import Discovery
from test_semantic_controller import Desk
from test_v7_controller import A, EMAIL, OWNER, SESSION, shop


def history(*lines):
    return [dict(role="user", content=line) for line in lines]


def test_identity_stall_tracks_fields_across_restart_without_assistant_credit():
    rows = history("help", "My first name is Alexa", "I need help", "My last name is Frost")
    assert not identity_stalled(rows, "My ZIP code is 02110", 2, {}, {})
    rows += [dict(role="assistant", content=EMAIL), *history("My first name is Alexa")]
    previous = dict(unchanged=1, fields=["first", "last"])
    audit = {}
    assert identity_stalled(rows, "My last name is Frost", 2, previous, audit)
    assert not identity_stalled(rows, EMAIL, 2, previous, audit)
    assert set(audit["identity_progress"]["fields"]) == {"first", "last", "standalone", "email"}
    assert EMAIL not in str(audit)


def test_identity_progress_reaches_fifth_turn_in_direct_service(shop):
    desk = Desk(shop.store)
    for text, identity in [
        ("hello", {}),
        ("One moment", {}),
        ("My first name is Alexa", {"first_name": "Alexa"}),
        ("My last name is Frost", {"last_name": "Frost"}),
    ]:
        out = desk.turn(text, identity)
        assert out.response_guard["tx_audit"]["route"] == "identity"
        assert not shop.store.bound_user_id(*SESSION)
    fresh = Desk(shop.store)
    out = fresh.turn("My ZIP is 02110", dict(first_name="Alexa", last_name="Frost", zip_code="02110"),
                     dict(intent="read", query="orders"))
    assert A in out.response and shop.store.bound_user_id(*SESSION) == OWNER
    assert not fresh.receipts() and not shop.store.active_pending(*SESSION)


def test_account_email_reply_after_declining_zip_uses_only_the_same_mailbox(shop):
    desk = Discovery(shop.store)
    desk.say("Hi, I'm Alexa Frost. I have a couple of requests about my orders.")
    out = desk.say(f"I'm Alexa Frost and you can find my email at {EMAIL}. I don't want to share my ZIP.")
    assert EMAIL_CHALLENGE in out.response and not shop.store.bound_user_id(*SESSION)
    fresh = Discovery(shop.store)
    out = fresh.say(EMAIL)
    assert A in out.response and shop.store.bound_user_id(*SESSION) == OWNER
    assert not fresh.receipts() and not shop.store.active_pending(*SESSION)


@pytest.mark.parametrize("prior, answer, origin", [
    (f"My email at {EMAIL}", "different@example.test", "help"),
    (f"My email at {EMAIL}", EMAIL + " and cancel my order", "help"),
    (f"My email at {EMAIL}", EMAIL, "other@example.test"),
    (f"My email at {EMAIL}", EMAIL, "I'm acting on behalf of a customer"),
    (f"My email at {EMAIL}", EMAIL, "Do not use my email"),
    (f"My email at {EMAIL}. Do not use it.", EMAIL, "help"),
    (f"Forward to {EMAIL}", EMAIL, "help"),
    (f"My email at {EMAIL} or a@b.test", EMAIL, "help"),
    (f"I am Alexa Frost. My email at {EMAIL}", EMAIL, "My name is Morgan Lane"),
])
def test_retry_does_not_bypass_ownership_or_full_history(prior, answer, origin):
    req = SimpleNamespace(message=answer, turn=3)
    rows = [*history(origin, prior), dict(role="assistant", content=EMAIL_CHALLENGE)]
    assert challenged_email(req, SimpleNamespace(owner=None), rows, identify) is None


def test_identity_without_new_evidence_still_terminates(shop):
    desk = Discovery(shop.store)
    desk.say("I have a couple of requests about my orders.")
    for _ in range(desk.service.no_progress_limit):
        out = desk.say("not sure")
    assert out.response_guard["tx_audit"]["route"] == "handoff"
    assert not shop.store.bound_user_id(*SESSION) and not desk.receipts()
