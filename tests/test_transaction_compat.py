"""Compatibility at the request and serialized audit boundaries."""
from copy import copy
import json

import pytest

from agents.agent_orchestrator import Request
from evaluation.harness.semantic_pilot_report import PilotError, verify_route
from test_semantic_controller import cancel, desk
from test_v7_controller import A, EMAIL, SESSION, YES, shop


@pytest.mark.parametrize("name,alias,value", [
    ("tx_enabled", "v7_enabled", True),
    ("tx_audit", "v7_audit", {"path": "v10"}),
    ("consent_decisions", "v7_decisions", {"op": {"approved": False}}),
    ("invalidated_ops", "v7_invalidated", [{"op_id": "op"}]),
    ("next_question", "v7_next_question", "Which order?"),
])
def test_request_alias_round_trip(name, alias, value):
    req = Request("test", *SESSION)
    other = Request("test", *SESSION)
    setattr(req, alias, value)
    assert getattr(req, name) is value and alias not in vars(req)
    assert getattr(other, name) != value
    scoped = copy(req)
    setattr(scoped, name, getattr(other, name))
    assert getattr(scoped, alias) == getattr(other, name)
    assert getattr(req, alias) is value


def test_preview_receipt_and_terminal_guard_dual_read(desk):
    first = desk.turn(f"{EMAIL} {A} 取消订单 no longer needed",
                      {"tasks": [cancel(reason="no longer needed")]})
    receipt = desk.turn(YES)
    transfer = desk.turn("human", {"intent": "handoff"})
    closed = desk.turn("more")
    for answer, route in ((first, "preview"), (receipt, "receipt"),
                          (transfer, "handoff"), (closed, "closed")):
        guard = answer.response_guard
        assert guard["tx_audit"] == guard["v7"]
        assert guard["tx_audit"]["route"] == route
    assert len(desk.receipts()) == 1 and not desk.store.active_pending(*SESSION)


def test_audit_accepts_legacy_and_current_logs_but_rejects_divergence(tmp_path):
    path = tmp_path / "events.jsonl"
    for keys in [("v7",), ("tx_audit",), ("tx_audit", "v7")]:
        guard = dict.fromkeys(keys, {"path":"semantic"})
        path.write_text(json.dumps(dict(turn=1, response_guard=guard)), encoding="utf8")
        assert verify_route(path, "fixture", 1) == 1
    guard["v7"] = {"path":"v10"}
    path.write_text(json.dumps(dict(turn=1, response_guard=guard)), encoding="utf8")
    with pytest.raises(PilotError, match="Inconsistent"):
        verify_route(path, "fixture", 1)
