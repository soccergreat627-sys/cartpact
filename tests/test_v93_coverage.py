"""Small synthetic Retail cohorts. No benchmark task IDs, customer logs or API calls."""
from collections import Counter
import json

import pytest

from evaluation.harness import flow_compare, retail_outcomes, v7_compare, v9_audit, v93_coverage as coverage
from evaluation.harness.plan_challenge import read
from test_v8_audit import action, arguments, write
from test_v9_audit import build


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setattr(v7_compare, "TASK_COUNT", 2)
    monkeypatch.setitem(v9_audit.SPLIT, "multi", (1, 2))
    paths = {k: tmp_path / k for k in ("v8", "runs", "data")}
    data = paths["data"]
    write(data / "db.json", dict(users={"private-user": {}}, orders={
        "#W1111111": dict(user_id="private-user", items=[dict(item_id="101", name="Rain Boots")])}))
    write(data / "tasks.json", [
        dict(id="0", evaluation_criteria=dict(actions=[])),
        dict(id="1", user_scenario=dict(instructions="Please cancel #W1111111, hidden-request"),
             evaluation_criteria=dict(actions=[action(), action()]))])
    (data / "policy.md").write_text("fixture", encoding="utf8")
    fingerprints = {k: sorted(v)[0] for k, v in retail_outcomes._fingerprints(data).items()}
    for index, name in enumerate(coverage.DEFAULT):
        root = paths["v8" if name == "full82" else "runs"]
        build(root, name, fingerprints, str(index+1), True)
        log = root / name / "1/trial-1/events.jsonl"
        row = read(log)
        row["assistant_message"] = "Cancel order #W1111111, private-assistant?"
        if name != "full82":
            row["user_message"] = "I have a question." if name == "full90" else "I have a question about everything."
        write(log, row)
    return paths


def test_default_cli_paired_counts_are_redacted_and_preserve_duplicates(tmp_path, fixture, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / coverage.OUTPUT.parent).mkdir(parents=True)
    assert coverage.main(arguments(fixture)) == 0
    out = read(coverage.OUTPUT)
    old, current, last = (out["batches"][b] for b in coverage.DEFAULT)
    assert old["partition"]["named_only"] == [1]
    assert old["missed"] == old["reference_operations"] == len(old["cases"][0]["gaps"]) == 2
    assert current["partition"]["absent_target_cue"] == [1]
    assert last["partition"]["unknown"] == [1]
    assert out["paired"]["full90_vs_full93"]["missing_target_no_blanket"]["left_only"] == [1]
    assert current["eligible_failures"]["counts"]["named_request"] == 0
    assert sum(current["partition_counts"].values()) == current["failed"] == 1
    for label in ("private-", "#W1111111", "hidden-request", "Rain Boots"):
        assert label not in json.dumps(out)
    with pytest.raises(SystemExit):
        coverage.main(arguments(fixture))


def test_reject_foreign_partial_or_mislabeled_trial(fixture, tmp_path):
    with pytest.raises(ValueError):
        coverage.analyze(**fixture, batches=("full90", "full90"))
    with pytest.raises(ValueError):
        coverage.analyze(**fixture, batches=("../full90",))
    with pytest.raises(SystemExit):
        coverage.main([*arguments(fixture), "--out", str(fixture["runs"] / "report.json")])
    with pytest.raises(SystemExit):
        coverage.main([*arguments(fixture), "--audit", str(tmp_path / "missing.json")])
    p = fixture["runs"] / "full93/1/trial-1/events.jsonl"
    write(p, dict(read(p), run_id="full90"))
    with pytest.raises(ValueError):
        coverage.analyze(**fixture)
    p = fixture["runs"] / "full90/0/trial-1/result.json"
    p.unlink()
    with pytest.raises(ValueError):
        coverage.analyze(**fixture, batches=("full82", "full90"))


def test_gaps_and_repetition_are_signals_not_permissions():
    op = flow_compare.signature("cancel", action()["arguments"])
    orders = {"#W1111111": dict(user_id="u", items=[dict(name="Rain Boots", item_id="101")])}
    args = (Counter(), orders, Counter({("u", "Rain Boots"): 1}))
    assert coverage._measure(op, ["cancel the rain boots."], *args)["positive_turns"] == [1]
    assert not coverage._measure(op, ["do not cancel the rain boots."], *args)["positive_turns"]
    messages = ["first", "Please make the return now!", "Please make the return now.", "Please make the return now"]
    assert coverage._repeats(messages, 1, set()) == [[2, 3, 4]]
    assert not coverage._repeats(messages, 1, {3})
    assert not coverage._repeats(messages, None, set())
    assert coverage._bucket(["named_request", "missing_target_no_blanket"]) == "mixed"
    assert coverage._bucket(["not_bound", "reference_error", "named_request"]) == "reference_error"


def test_missing_item_first_named_after_write_and_alternate_channel():
    def signature(channel, items):
        return ("return", json.dumps(dict(order_id="o", payment_method_id=channel, pairs=[[x, ""] for x in items])))
    ref = signature("paypal_8", ["z", "y"])
    act = signature("gift_card_9", ["z"])
    orders = {"o": dict(items=[dict(name="Smart Watch", item_id="y")])}
    notes = coverage._slot_checks(Counter([ref]), Counter([act]), {act: [1]},
                                  ["use a gift card", "and the watch please"], orders)
    assert notes == [dict(signal="alternative_payment_named", user_turn=1, write_turn=1),
                     dict(signal="missing_sku_named_late", user_turn=2, write_turn=1)]
