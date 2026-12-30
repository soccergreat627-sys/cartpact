from collections import Counter
import pytest
from evaluation.harness.v10_ablation import prefix, proposals, summarize, MODES
from test_v7_controller import A, B, OWNER, seed


def turn(n, bound=True, preview=False):
    return dict(
        turn=n,
        pending_before=[],
        pending_after=[{}] if preview else [],
        prepared_op_ids=[],
        retail_user_id=OWNER if bound else None,
        user_message=str(n),
    )


def test_do_not_replay_later_confirmations():
    assert prefix([turn(1, False), turn(2, preview=True), turn(3)]) == (OWNER, 2, ["1", "2"])
    assert prefix([turn(1, False)]) == (None, None, ["1"])
    with pytest.raises(ValueError):
        prefix([turn(2)])


def test_never_use_orders_for_unbound_conversation():
    for mode in MODES:
        assert not proposals({}, None, None, ["cancel all orders"], mode)


def test_one_proposal_cannot_be_counted_twice():
    target = Counter({("cancel", A): 2})
    actual = Counter({("cancel", A): 1, ("cancel", B): 1})
    assert summarize(actual, target) == dict(proposed=2, matched=1, extra=1)


def test_simple_request_retained():
    for mode in MODES:
        found = proposals(seed(), OWNER, 1, [f"Cancel {A} because I ordered by mistake."], mode)
        assert found == Counter({("cancel", A): 1})
