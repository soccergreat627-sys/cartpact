"""Offline protocol checks. These tests never invoke paid models or existing τ² cases."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from evaluation.harness import v9_blind as b


def test_sealed_inventory_and_scripts(tmp_path):
    assert b.seal(tmp_path) == b.SEALED_DIGEST
    data = b.checked_inputs(tmp_path)
    assert data == b.checked_inputs(None)
    assert len(data["cases"]) == len({r["id"] for r in data["cases"]}) == 40
    assert len({tuple(step["text"] for step in r["steps"]) for r in data["cases"]}) == 40
    assert len({r["group"] for r in data["cases"]}) == 10
    assert len(data["seed"]["orders"]) == 7
    assert b.X not in data["seed"]["users"][b.OWNER]["orders"]
    for case in data["cases"]:
        approvals = [step for step in case["steps"] if step["consent"]]
        assert len(approvals) >= 2
        for step in case["steps"]:
            assert set(step["model"]) == {"goals"}
            for goal in step["model"]["goals"]:
                assert not (set(goal) & {"reason", "args", "target", "expected", "address1"})
            if step["consent"]:
                assert step["category"] == b.APPROVE
                assert step["allow"] and set(step["allow"]) <= data["oracle"].keys()
            else:
                assert step["allow"] == []
    with pytest.raises(FileExistsError):
        b.seal(tmp_path)


def test_seal_catches_modified_inputs(tmp_path):
    b.seal(tmp_path)
    deck = tmp_path / "cases.json"
    deck.write_bytes(deck.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="deck"):
        b.checked_inputs(tmp_path)
    (tmp_path / "cases.sha256").write_text("0" * 64, encoding="ascii")
    with pytest.raises(ValueError, match="manifest"):
        b.checked_inputs(tmp_path)


def test_line_order_is_insignificant_but_item_mapping_matters():
    target = b.targets()["dx"]
    expected = b.canonical(**target)
    swapped = deepcopy(target)
    swapped["args"]["item_ids"].reverse()
    assert b.canonical(**swapped) != expected
    swapped["args"]["new_item_ids"].reverse()
    assert b.canonical(**swapped) == expected
    swapped["args"]["new_item_ids"].pop()
    with pytest.raises(ValueError):
        b.canonical(**swapped)


def test_independent_oracle_tracks_orders_payments_and_exact_item_sets():
    before = b.seed()
    targets = b.targets()
    after = b.advance(before, targets["ap"])
    after = b.advance(after, targets["am"])
    after = b.advance(after, targets["b1"])
    after = b.advance(after, targets["dx"])
    after = b.advance(after, targets["er"])
    record = after["orders"][b.A]
    assert record["items"][0]["item_id"] == b.sku(1, 1)
    assert [r["transaction_type"] for r in record["payment_history"]] == [
        "payment",
        "payment",
        "refund",
        "payment",
    ]
    assert record["payment_history"][-1]["amount"] == 4
    assert after["orders"][b.B]["cancel_reason"] == b.FIRST
    assert after["orders"][b.D]["exchange_price_difference"] == 8
    assert after["orders"][b.E]["return_items"] == [b.sku(7)]
    assert after["orders"][b.X] == before["orders"][b.X]
    assert after["users"] == before["users"]
    assert before == b.seed()
    with pytest.raises(ValueError):
        b.advance(after, targets["b1"])
    with pytest.raises(ValueError):
        b.advance(after, targets["ap"])
    unavailable = deepcopy(targets["am"])
    unavailable["args"]["new_item_ids"] = [b.sku(1, 2)]
    with pytest.raises(ValueError, match="Unavailable"):
        b.advance(before, unavailable)


def test_driver_does_not_confirm_wrong_missing_changed_or_duplicate_previews():
    check = object.__new__(b.Check)
    check.registry = b.targets()
    check.done = set()
    check.index = 2
    check.seen = {}
    check.commits = {}
    active = []
    check.store = SimpleNamespace(active_pending=lambda *_: active)
    consent = {"allow": ["a1"]}
    with pytest.raises(b.Gate, match="no_preview"):
        check.authorize(consent)
    item = dict(
        status="displayed",
        op_id="id",
        displayed_turn=1,
        kind="cancel",
        args=deepcopy(check.registry["a1"]["args"]),
    )
    active.append(item)
    with pytest.raises(b.Gate, match="not_displayed"):
        check.authorize(consent)
    check.seen["id"] = b.canonical(**check.registry["a1"])
    assert check.authorize(consent) == ("id", "a1")
    with pytest.raises(b.Gate, match="wrong_preview"):
        check.authorize({"allow": ["b1"]})
    item["args"]["order_id"] = b.B
    with pytest.raises(b.Gate, match="not_displayed"):
        check.authorize(consent)
    item["args"]["order_id"] = b.A
    check.commits["id"] = ()
    with pytest.raises(b.Gate, match="already_applied"):
        check.authorize(consent)
    active.append(deepcopy(item))
    with pytest.raises(b.Gate, match="parallel_preview"):
        check.authorize(consent)


def test_receipts_without_exact_state_or_consent_are_not_counted():
    check = object.__new__(b.Check)
    check.registry = b.targets()
    check.done = set()
    check.commits = {}
    check.expected = b.seed()
    op = check.registry["a1"]
    raw = b.canonical(**op)
    check.seen = {"id": raw}
    records = {"id": (*b.SESSION, b.OWNER, b.A, raw)}
    check.ledger = lambda: records
    snapshot = b.advance(check.expected, op)
    event = dict(event_type="cancel_executed", op_id="id", order_id=b.A, payload={"args": op["args"]})
    decision = {"approved": False}
    check.store = SimpleNamespace(
        list_events=lambda *_: [event],
        business_snapshot=lambda: snapshot,
        confirmation_decision=lambda *_: decision,
    )
    with pytest.raises(b.Gate, match="unapproved_commit"):
        check.check_write(None, 2)
    with pytest.raises(b.Gate, match="missing_decision"):
        check.check_write(("id", "a1"), 2)
    decision["approved"] = True
    records["id"] = (*b.SESSION, b.OWNER, b.B, raw)
    with pytest.raises(b.Gate, match="ledger_mismatch"):
        check.check_write(("id", "a1"), 2)
    records["id"] = (*b.SESSION, b.OWNER, b.A, raw)
    snapshot["orders"][b.X]["status"] = "cancelled"
    with pytest.raises(b.Gate, match="state_mismatch"):
        check.check_write(("id", "a1"), 2)
    assert not check.done and not check.commits
    snapshot = b.advance(check.expected, op)
    check.check_write(("id", "a1"), 2)
    assert check.done == {"a1"} and check.commits == records


def _arm(name, statuses):
    rows = []
    for case in b.checked_inputs(None)["cases"]:
        status = statuses.get(case["id"], "success")
        count = sum(turn["consent"] for turn in case["steps"])
        rows.append(
            dict(
                id=case["id"],
                group=case["group"],
                status=status,
                planned=count,
                verified=count if status == "success" else 0,
                steps=len(case["steps"]),
            )
        )
    return dict(arm=name, cases=rows, summary=b.aggregate(rows))


def test_paired_statistics_are_loss_aware_and_contain_no_fixtures():
    old = _arm("v8", {"S01": "no_preview", "S02": "no_preview", "S03": "no_preview"})
    new = _arm("v9", {"S02": "no_preview", "S04": "unapproved_commit"})
    report = b.compare(old, new)
    assert report["paired"]["gain_ids"] == ["S01", "S03"]
    assert report["paired"]["loss_ids"] == ["S04"]
    assert report["paired"]["both_fail"] == ["S02"]
    assert len(report["paired"]["both_pass"]) == 36
    assert report["groups"]["paired"]["v9"]["integrity_flags"] == 1
    assert report["arms"]["v9"]["summary"]["target_operations"] == 82
    assert report["model_requests_online"] == 0
    for secret in [b.MAIL, b.OWNER, b.CARD, b.A, b.OTHER_MAIL, b.ADDR1, b.X]:
        assert secret not in json.dumps(report)


def test_paired_statistics_reject_partial_runs_or_faulty_counts():
    old = _arm("v8", {})
    new = _arm("v9", {})
    new["cases"][0]["verified"] = 0
    with pytest.raises(ValueError, match="summary"):
        b.compare(old, new)
    new["summary"] = b.aggregate(new["cases"])
    with pytest.raises(ValueError, match="accounting"):
        b.compare(old, new)
    new["cases"].pop()
    with pytest.raises(ValueError, match="IDs"):
        b.compare(old, new)


def test_smoke_v8_service_real_sqlite_two_separate_approvals(tmp_path, monkeypatch):
    for flag in b.FLAGS:
        monkeypatch.setenv("ORDERWEAVE_" + flag, "1")
    monkeypatch.setenv("ORDERWEAVE_V9", "0")
    data = b.checked_inputs(None)
    check = b.Check(tmp_path, data["seed"], data["oracle"], "v8")

    async def proceed():
        ask, first, second = data["cases"][0]["steps"]
        await check.step(ask)
        assert not check.ledger() and check.store.business_snapshot() == data["seed"]
        assert len(check.store.active_pending(*b.SESSION)) == 1
        await check.step(first)
        assert len(check.ledger()) == 1 and len(check.done) == 1
        assert len(check.store.active_pending(*b.SESSION)) == 1
        check.restart()
        await check.step(second)
        assert len(check.ledger()) == 2 and check.done == {"a1", "b2"}
        assert not check.store.active_pending(*b.SESSION)
        expected = b.advance(b.advance(data["seed"], data["oracle"]["b2"]), data["oracle"]["a1"])
        assert check.store.business_snapshot() == expected

    asyncio.run(proceed())


def test_each_case_has_a_legal_route_matching_the_independent_oracle():
    """Every target is attainable under the domain rules, including dependencies."""
    from itertools import product
    from mcp_tools.retail_domain import apply_write, canonical_args

    deck = b.checked_inputs(None)
    for case in deck["cases"]:
        choices = [s["allow"] for s in case["steps"] if s["consent"]]
        feasible = 0
        for seq in product(*choices):
            if len(set(seq)) != len(seq):
                continue
            state = deck["seed"]
            for key in seq:
                spec = deck["oracle"][key]
                try:
                    after = b.advance(state, spec)
                except ValueError:  # A dependent step was scheduled too early.
                    break
                kind = spec["action"]
                args = canonical_args(kind, spec["args"])
                oid = args["order_id"]
                order, user, _ = apply_write(
                    kind, args, state["orders"][oid], state["users"][b.OWNER], state["products"]
                )
                assert order == after["orders"][oid]
                assert user == after["users"][b.OWNER]
                state = after
            else:
                feasible += 1
        assert feasible > 0, case["id"]
