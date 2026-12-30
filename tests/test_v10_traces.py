import json
import pytest
from evaluation.harness.v10_traces import compact


def turn(i=1):
    return dict(
        turn=i,
        user_message="private input",
        assistant_message="private answer",
        response_guard={"v7": {"route": "preview", "slot": "private slot", "tasks": [{"state": "open"}]}},
        pending_after=[
            dict(
                displayed_turn=i,
                order_id="private order",
                kind="exchange",
                args={"field": "private args"},
            )
        ],
        store_events=[
            dict(
                event_type="cancel_executed",
                op_id="private id",
                order_id="private order",
                payload={"customer": "private name"},
            )
        ],
    )


def test_public_trace_has_no_unbounded_strings():
    t = compact([turn()], {"private order": "A"})
    assert t == [["preview", "", 1, [["exchange", "A"]], [["cancel", "A"]]]]
    assert "private" not in json.dumps(t)


def test_duplicate_receipt_and_missing_turn_rejected():
    with pytest.raises(ValueError, match="Duplicate"):
        compact([turn(), turn(2)], {})
    with pytest.raises(ValueError, match="Gap"):
        compact([turn(3)], {})


def test_handoff_is_not_a_write():
    row = turn()
    row["store_events"][0]["event_type"] = "handoff_requested"
    row["pending_after"][0]["displayed_turn"] = 0
    assert compact([row], {})[0][3:] == [[], []]
