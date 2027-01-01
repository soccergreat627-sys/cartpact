"""Offline fixtures cover canonical write pairing and the attribution/report boundaries."""
from copy import deepcopy
from pathlib import Path

import pytest

from evaluation.harness import flow_compare as cmp
from evaluation.harness import flow_report as ui


REPORTS = Path(__file__).resolve().parents[1] / "reports" / "archive"


def test_order_of_independent_item_pairs_is_not_order_of_replacements():
    a = dict(item_ids=["1", "2"], new_item_ids=["4", "3"], order_id="order", payment_method_id="paid")
    b = dict(a, item_ids=["2", "1"], new_item_ids=["3", "4"])
    c = dict(a, new_item_ids=["3", "4"])
    assert cmp.signature("exchange", a) == cmp.signature("exchange", b)
    assert cmp.signature("exchange", a) != cmp.signature("exchange", c)
    assert cmp.signature("modify_items", a) != cmp.signature("exchange", a)


def test_cannot_double_count_or_leak_personal_data():
    fake = dict(turn=1, response_guard={}, store_events=[
        dict(event_type="cancel_executed", op_id=x) for x in ["aa", "bb"]])
    refs = [dict(name="cancel_pending_order", arguments={"order_id":"private"})]
    ops = {x: dict(kind="cancel", args_json='{"order_id":"private"}') for x in ["aa","bb"]}
    result = cmp.trace([fake], (None, ops, {}), refs)
    assert result["matched"] == 1 and result["written"] == 2
    assert result["trace"][0]["marks"] == ["matched cancel", "other cancel"]
    assert "private" not in str(result)


def test_counterfactual_requires_same_approval():
    p = ui.load(REPORTS, "probe")
    assert "账户" in ui.probe(p)
    bad = deepcopy(p)
    bad["after"][0]["judge_approvals"] = 2
    with pytest.raises(ValueError):
        ui.probe(bad)


def test_same_inputs_and_exhaustive_parity_buckets(monkeypatch):
    assert "数据库" in ui.parity(REPORTS)[1]
    read = ui.load
    def bad(directory, name):
        doc = read(directory, name)
        if name == "native":
            doc["summary"]["partition"]["strict_match"]["task_ids"].pop()
        return doc
    monkeypatch.setattr(ui, "load", bad)
    with pytest.raises(ValueError):
        ui.parity(REPORTS)


def test_ui_rejects_unknown_marker():
    with pytest.raises(KeyError):
        ui.mark("matched private")
    assert "退货" in ui.mark("matched return")


def test_two_new_sets_and_historical_replays_remain_separate():
    page = ui.build(REPORTS)
    for key in ("group-01", "journey", "custom", "sealed", "parity"):
        assert page.count(f'aria-controls="{key}"') == page.count(f'id="{key}"') == 1
    assert "V4 → V5" in page and "V3c → V4" in page
    assert "V2" not in page and ui.BLIND != ui.SEALED


def test_receipt_replay_cannot_substitute_a_fixed_database_for_a_failed_case():
    probe = ui.load(REPORTS, "receipts")
    sealed = ui.load(REPORTS, "sealed")
    assert "重放" in ui.receipt_parity(probe, sealed)
    next(r for r in probe["rows"] if not r["observed"])["observed"] = True
    with pytest.raises(ValueError):
        ui.receipt_parity(probe, sealed)


def test_targeted_diagnostics_cannot_relabel_an_abort_as_success():
    checks = ui.load(REPORTS, "recheck")
    assert "定向回归" in ui.follow_up(checks)
    bad = next(t["after"] for t in checks["trial_results"] if t["after"]["aborted"])
    bad["success"] = True
    checks["after"]["success"] += 1
    with pytest.raises(ValueError):
        ui.follow_up(checks)


def test_aborted_turn_accounting_requires_a_second_identical_log(tmp_path):
    import json
    from evaluation.harness.plan_audit import omitted_terminal_errors
    error = dict(tool_name="cancel_pending_order", success=False)
    turns = [dict(agent_success=True, tool_traces=[error]), dict(agent_success=False, tool_traces=[error, error])]
    raw = dict(termination="AGENT_ERROR", success=False, turns=2, tool_errors=1)
    mirror = [dict(turn_success=t["agent_success"], tool_traces=t["tool_traces"]) for t in turns]
    path = tmp_path/"dialogue.json"
    path.write_text(json.dumps(dict(turns=mirror)))
    assert omitted_terminal_errors(tmp_path, turns, raw) == 2
    for key, value in (("success", True), ("termination", "USER_STOP"), ("turns", 3), ("tool_errors", 0)):
        assert not omitted_terminal_errors(tmp_path, turns, {**raw, key:value})
    mirror[-1]["tool_traces"] = [error]
    path.write_text(json.dumps(dict(turns=mirror)))
    assert not omitted_terminal_errors(tmp_path, turns, raw)
