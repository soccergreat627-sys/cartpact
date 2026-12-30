from copy import deepcopy

import pytest

from agents.retail_plan import reminder


@pytest.fixture
def sample(monkeypatch):
    for name in ("STATE_V6", "FLOW_V4", "COMPOSE_V5"):
        monkeypatch.setenv("ORDERWEAVE_" + name, "1")
    plan = {"goals": [dict(kind="return", status="open", order_id="#W2333333")]}
    pending = [dict(kind="cancel", status="displayed", order_id="#W1222222", prepared_turn=4, op_id="OP-1234")]
    return plan, pending


@pytest.mark.parametrize("english", [True, False])
@pytest.mark.parametrize("state", ["prepared", "displayed"])
def test_one_confirmation_question_and_later_resumption(sample, english, state):
    plan, pending = sample
    pending[0]["status"] = state
    old = deepcopy(sample)
    assert reminder(plan, english, 4, pending, reply="Details: OP-1234") == ""
    assert old == sample
    assert "#W2333333" in reminder(plan, english, 5, [])


def test_old_pending_does_not_seek_new_consent(sample):
    plan, pending = sample
    note = reminder(plan, True, 5, pending, reply="Please check the amount.")
    assert "pending" in note and "continue" not in note and "#W2333333" not in note
    assert not reminder({"goals":[]}, True, 5, pending)


def test_pending_is_scoped_to_live_operations(sample, monkeypatch):
    plan, pending = sample
    closed = [dict(pending[0], status="expired")]
    assert "#W2333333" in reminder(plan, True, 5, closed)
    monkeypatch.delenv("ORDERWEAVE_STATE_V6")
    assert "continue with them" in reminder(plan, True, 5, pending, reply="Details: OP-1234")
