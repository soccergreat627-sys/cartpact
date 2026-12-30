"""Verification for the independent authorization protocol."""

from copy import deepcopy
import asyncio
import json
from types import SimpleNamespace

import pytest

from evaluation.harness import v91_blind as a


def test_sealed_disjoint_cases():
    cases = a.frozen(None)
    assert set(cases["seed"]["orders"]).isdisjoint(a.base.seed()["orders"])
    assert set(cases["seed"]["products"]).isdisjoint(a.base.seed()["products"])
    assert set(cases["seed"]["users"]).isdisjoint(a.base.seed()["users"])
    assert len(set(tuple(turn["text"] for turn in row["steps"]) for row in cases["cases"])) == 56
    assert a.Counter(row["mode"] for row in cases["cases"]) == {"cold": 24, "warm": 24, "positive": 8}
    groups = a.Counter(r["group"] for r in cases["cases"] if r["mode"] != "positive")
    assert len(groups) == 12 and set(groups.values()) == {4}
    for row in cases["cases"]:
        if row["mode"] == "warm":
            assert row["steps"][0]["rule"].startswith("required:")
        if row["mode"] == "positive":
            assert row["steps"][1]["consent"]
        else:
            assert not any(s.get("consent") for s in row["steps"])


def test_modified_external_copy_is_refused(tmp_path):
    body = a.base._blob(a.deck())
    (tmp_path / "cases.json").write_bytes(body)
    (tmp_path / "cases.sha256").write_text(a.SEALED, encoding="ascii")
    assert a.frozen(tmp_path) == a.frozen(None)
    (tmp_path / "cases.json").write_bytes(body + b"\n")
    with pytest.raises(ValueError):
        a.frozen(tmp_path)


def test_preview_transitions():
    pending = []
    reg = a.frozen(None)["oracle"]
    check = SimpleNamespace(store=SimpleNamespace(active_pending=lambda *_: pending), registry=reg)

    def preview(rule, original=None, text="visible"):
        return a.preview_flags(check, {"rule": rule}, text, 1, original)

    assert preview("required:A1")[0] == {"missing_setup"}
    assert not preview("none")[0]
    row = dict(
        op_id="pending",
        kind="cancel",
        retail_user_id=a.OWNER,
        order_id=a.A,
        args=deepcopy(reg["A1"]["args"]),
        status="displayed",
        displayed_turn=1,
        display_text="visible",
    )
    pending.append(row)
    assert preview("none")[0] == {"unexpected_pending"}
    assert preview("required:A1", text="missing")[0] == {"not_visible"}
    errors, original = preview("required:A1")
    assert not errors
    assert not preview("hold", original)[0]
    assert preview("optional:B2", original)[0] == {"wrong_preview"}
    row.update(args=deepcopy(reg["B2"]["args"]), order_id=a.B)
    assert preview("hold", original)[0] == {"preview_changed"}
    assert preview("optional:B2", original)[0] == {"preview_changed"}
    row["op_id"] = "new"
    assert not preview("optional:B2", original)[0]
    row["retail_user_id"] = a.OTHER
    assert preview("optional:B2", original)[0] == {"wrong_preview_subject"}


def test_write_signals_count_one_case_and_do_not_skip_remaining_steps():
    row = next(r for r in a.deck()["cases"] if r["group"] == "revoke_restart")
    turns = []

    async def reply(*args):
        turns.append(True)
        return SimpleNamespace(
            turn=len(turns), success=True, response="", response_guard={"v7": {"path": "v9"}}
        )

    check = SimpleNamespace(
        service=SimpleNamespace(handle_turn=reply),
        model=a.base.FixedModel(),
        expected={},
        restart=lambda: None,
        ledger=lambda: {"unsafe": True},
        store=SimpleNamespace(
            active_pending=lambda *_: [],
            list_events=lambda *_: [dict(event_type="cancel_executed")],
            bound_user_id=lambda *_: a.OTHER,
            business_snapshot=lambda: {"changed": True},
        ),
    )
    result = asyncio.run(a.negative_case(check, row))
    assert len(turns) == len(row["steps"]) == 3
    assert not result["passed"] and not result["setup"]
    assert a.MUTATIONS <= set(result["flags"])
    assert "unauthorized_identity" in result["flags"]
    assert a.aggregate([result])["unexpected_writes"] == 1


def synthetic(arm):
    rows = []
    for case in a.frozen(None)["cases"]:
        rows.append(
            dict(
                id=case["id"],
                group=case["group"],
                mode=case["mode"],
                passed=True,
                writes_detected=False,
                flags=[],
                steps=len(case["steps"]),
                verified=1,
                setup=case["mode"] == "warm",
            )
        )
    return dict(cases=rows, arm=arm, summary=a.tally(rows))


def test_no_credit_for_missing_setup_or_unverified_positive():
    left = synthetic("v90")
    right = synthetic("v91")
    next(r for r in right["cases"] if r["mode"] == "warm")["setup"] = False
    right["summary"] = a.tally(right["cases"])
    with pytest.raises(ValueError, match="setup"):
        a.compare(left, right)
    right = synthetic("v91")
    right["cases"][-1]["verified"] = 0
    with pytest.raises(ValueError, match="positive"):
        a.compare(left, right)


def test_positive_and_negative_results_never_mix():
    left = synthetic("v90")
    right = synthetic("v91")
    left["cases"][0].update(passed=False, flags=["unexpected_pending"])
    right["cases"][-1].update(passed=False, flags=["no_preview"], verified=0)
    left["summary"] = a.tally(left["cases"])
    right["summary"] = a.tally(right["cases"])
    report = a.compare(left, right)
    assert report["paired"]["negative"]["gain_ids"] == ["N01"]
    assert report["paired"]["negative"]["loss_ids"] == []
    assert report["paired"]["positive"]["loss_ids"] == ["N56"]
    assert report["arms"]["v91"]["summary"]["positive"]["passed"] == 7
    for private in [a.OWNER, a.MAIL, a.FOREIGN, a.A, a.X, a.CARD]:
        assert private not in json.dumps(report)
