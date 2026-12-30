from types import SimpleNamespace as NS

import pytest

from agents.retail_address_slots import address_slot
from agents.retail_compose import units
from agents.retail_provenance import _evidence
from agents.retail_service_v2 import finalize
from agents.retail_turns import reconcile_input
from test_address_slots import A, OWNER, DEST, EXPECTED


@pytest.fixture(autouse=True)
def flags(monkeypatch):
    for var in ("STATE_V6", "TASKS_V3", "FLOW_V4", "COMPOSE_V5", "SEQUENCE_V62", "EXPLICIT_V63"):
        monkeypatch.setenv("ORDERWEAVE_" + var, "1")


@pytest.mark.parametrize("prefix", [
    "Please set my default address for future orders to ",
    "My default address needs to be changed to ",
    "My account's new default address should be ",
    "My default address for future deliveries should be updated to ",
])
def test_independent_profile_scope(prefix):
    msg = prefix + DEST + "."
    board = NS(owner=OWNER, orders={A:dict(user_id=OWNER, order_id=A, items=[],status="pending")})
    profile = dict(user_id=OWNER, address=dict(EXPECTED,city="Boston"))
    assert address_slot(msg, board, profile) == ("modify_user_address", dict(user_id=OWNER, **EXPECTED))
    assert units(msg, board.orders)[0].kind == "modify_user_address"
    ops = reconcile_input(dict(goals=[]), {}, msg, "", 1, board)
    assert [a["kind"] for a in ops["add"]] == ["modify_user_address"]
    for m in ("Don't do that. " + msg, "Maybe " + msg, msg + " For " + A + " only."):
        assert not address_slot(m, board, profile)


@pytest.mark.parametrize("phrase", ["Your address is now set to the new value.",
                                     "Your profile has already been updated.",
                                     "The address change has been made."])
def test_no_fake_confirmation(phrase):
    record = dict(mode="checked")
    result = finalize(phrase,record,NS(),[],[],current=[])
    assert record.get("unsupported_completion_blocked") and "can't verify" in result


def test_identity_question_preserves_ambiguity():
    first = "This is Dana Harper, ZIP 02134."
    def names(m):
        return _evidence(NS(message=m,history=[],service_board=NS()))[1]
    assert names(first+" I'd like a medium bag. Still yellow, still cotton.") == {("dana","harper")}
    assert len(names(first+" My name is Alicia Xu.")) != 1
