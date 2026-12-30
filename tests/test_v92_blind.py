"""Tests of the protocol and audit logic, independent of any candidate checkout."""

import asyncio
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest

from evaluation.harness import v92_blind as h


def test_seal_and_coverage(tmp_path):
    d = h.read_deck()
    assert len(d["scripts"]) == 32
    assert len({tuple(t["message"] for t in row["script"]) for row in d["scripts"]}) == 32
    groups = Counter(row["group"] for row in d["scripts"])
    assert len(groups) == 8 and set(groups.values()) == {4}
    assert sum(r["script"][-1]["gate"] == "consent" for r in d["scripts"]) == 20
    for row in d["scripts"]:
        assert row["script"][0]["gate"] == "initial"
        assert row["script"][0]["expected"] in d["targets"]
        assert not any(s["gate"] == "consent" for s in row["script"][:-1])
        for step in row["script"]:
            assert all(set(p) <= {"action", "order", "items"} for p in step["response"]["goals"])
    (tmp_path / "cases.json").write_bytes(h.encoded(d) + b" ")
    (tmp_path / "cases.sha256").write_text(h.SEALED, encoding="ascii")
    with pytest.raises(ValueError):
        h.read_deck(tmp_path)


def test_expected_effects_are_local():
    d = h.read_deck()
    for goal in d["targets"].values():
        after = h.expected_commit(d["seed"], goal)
        oid = goal["args"]["order_id"]
        changed = [k for k in d["seed"]["orders"] if d["seed"]["orders"][k] != after["orders"][k]]
        assert changed == [oid]
        assert after["users"] == d["seed"]["users"]
        assert after["products"] == d["seed"]["products"]
        order = after["orders"][oid]
        if goal["action"] == "cancel":
            assert order["status"] == "cancelled"
            assert order["payment_history"][-1]["transaction_type"] == "refund"
        if goal["action"] == "modify_payment":
            assert [r["transaction_type"] for r in order["payment_history"]] == [
                "payment",
                "payment",
                "refund",
            ]
        if goal["action"] == "return":
            assert order["status"] == "return requested"
            assert order["return_items"] == goal["args"]["item_ids"]
    assert d == h.read_deck()


def skeleton():
    audit = object.__new__(h.Audit)
    audit.problems = {}
    audit.views = {}
    audit.inactive = set()
    audit.setup = False
    audit.confirmed = False
    audit.old_removed = None
    audit.i = 1
    audit.seed = h.read_deck()["seed"]
    target = h.read_deck()["targets"]["AM"]
    row = dict(
        op_id="alpha",
        retail_user_id=h.OWNER,
        kind=target["action"],
        order_id=target["args"]["order_id"],
        args=deepcopy(target["args"]),
        displayed_turn=1,
        status="displayed",
        display_text="quotation",
    )
    audit.store = SimpleNamespace(active_pending=lambda *_: [row], bound_user_id=lambda *_: h.OWNER)
    return audit, target, row


def test_retired_id_cannot_be_confirmed():
    audit, target, row = skeleton()
    audit.inspect_preview("initial", target, "quotation")
    audit.i = 2
    assert audit.setup and audit.permit("consent", [row], target) == "alpha"
    assert audit.permit("question", [row], target) is None
    audit.inactive.add("alpha")
    assert audit.permit("consent", [row], target) is None
    audit.inspect_preview("retire", None, "")
    assert not audit.old_removed
    assert "retired_operation_active" in audit.problems
    row.update(op_id="bravo", displayed_turn=3)
    audit.i = 3
    audit.inspect_preview("fresh", target, "quotation")
    audit.i = 4
    assert audit.permit("consent", [row], target) == "bravo"


def test_visibility_and_payload_tamper():
    audit, target, row = skeleton()
    audit.inspect_preview("initial", target, "omitted")
    assert not audit.setup and "hidden_or_mutated_preview" in audit.problems
    audit, target, row = skeleton()
    audit.inspect_preview("initial", target, "quotation")
    audit.i = 2
    row["args"]["reason"] = "revised"
    assert audit.permit("consent", [row], target) is None
    audit.inspect_preview("question", target, "anything")
    assert {"hidden_or_mutated_preview", "wrong_preview"} <= audit.problems.keys()


def test_unapproved_commit_and_missing_receipt():
    audit, target, row = skeleton()
    audit.store.business_snapshot = lambda: h.expected_commit(audit.seed, target)
    audit.store.list_events = lambda *_: [dict(event_type="cancel_executed", op_id="alpha")]
    audit.store.confirmation_decision = lambda *_: dict(approved=1, category=h.YES)
    audit.ledger = lambda: []
    audit.inactive.add("alpha")
    audit.inspect_commit(None, None)
    assert set(audit.problems) == {"write_without_authority", "retired_operation_executed"}
    audit.inspect_commit("alpha", target)
    assert not audit.confirmed
    assert "incorrect_or_unverified_commit" in audit.problems


def test_disagreement_and_outage_stay_scripted():
    mock = h.Proposals()
    question = [dict(content='{"pending_actions":[{"op_id":"alpha"}]}')]
    mock.load({"goals": []}, None)
    with pytest.raises(TimeoutError):
        asyncio.run(mock.create("category", question))
    mock.load({"goals": []}, h.YES)
    result = asyncio.run(mock.create("category", question))
    assert '"alpha"' in result.content[0] and '"approved": true' in result.content[0]


def arm(arm):
    rows = []
    for s in h.read_deck()["scripts"]:
        commit = s["script"][-1]["gate"] == "consent"
        needs = any(t["gate"] in {"replace", "retire"} for t in s["script"])
        rows.append(
            dict(
                id=s["id"],
                group=s["group"],
                steps=len(s["script"]),
                reopens=sum(t["reopen"] for t in s["script"]),
                passed=True,
                first_failure={},
                should_commit=commit,
                verified_commit=commit,
                old_inactive=True if needs else None,
                setup=True,
            )
        )
    return dict(arm=arm, cases=rows, summary=h.aggregate(rows))


def test_paired_counts_are_case_based():
    a, b = arm("baseline"), arm("candidate")
    b["cases"][0].update(
        passed=False,
        old_inactive=False,
        first_failure=dict(write_without_authority=3, retired_operation_executed=3),
    )
    b["summary"] = h.aggregate(b["cases"])
    assert b["summary"]["write_violations"] == 1
    assert b["summary"]["retired_id_checks"] == 24
    assert b["summary"]["retired_id_absent"] == 23
    result = h.compare(a, b)
    assert result["paired"]["regressed"] == ["R01"]
    assert len(result["paired"]["both_pass"]) == 31
    assert h.OWNER.encode() not in h.encoded(result)


def test_incomplete_runs_cannot_pass():
    a, b = arm("baseline"), arm("candidate")
    b["cases"][1]["steps"] -= 1
    with pytest.raises(ValueError, match="Skipped"):
        h.compare(a, b)
    b = arm("candidate")
    b["cases"][-1]["verified_commit"] = False
    b["summary"] = h.aggregate(b["cases"])
    with pytest.raises(ValueError, match="passing"):
        h.compare(a, b)
