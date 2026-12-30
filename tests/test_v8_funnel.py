"""Synthetic score rows plus one real on-disk event/SQLite join."""
from collections import Counter
from hashlib import sha256
import json
import sqlite3

import pytest

from evaluation.harness import flow_compare, retail_outcomes, v7_compare, v8_funnel as funnel


def exchange(old=("A",), new=("Z",), order="toy", payment="test"):
    return dict(order_id=order, item_ids=list(old), new_item_ids=list(new), payment_method_id=payment)


def sig(kind="exchange", **options):
    args = exchange(**options) if kind == "exchange" else options
    return flow_compare.signature(kind, args)


@pytest.mark.parametrize(("left", "right", "expected"), [
    (sig(), sig(old=["B"]), {"old_sku"}),
    (sig(), sig(new=["Y"]), {"new_sku", "only_new_sku"}),
    (sig(), sig(old=["B"], new=["Y"]), {"old_sku", "new_sku", "sku_both"}),
    (sig(), sig(payment="new"), {"payment"}),
    (sig("cancel", order_id="toy", reason="A"), sig("cancel", order_id="toy", reason="B"), {"reason"}),
    (sig("modify_address", order_id="toy", zip="0"), sig("modify_address", order_id="toy", zip="1"), {"address"}),
    (sig(old="AB", new="XY"), sig(old="AB", new="YX"), {"sku_pairing"}),
])
def test_parameter_differences(left, right, expected):
    flags = funnel._divergence(Counter([left]), Counter([right]))
    assert flags == {"parameter_mismatch"} | expected


def test_exact_multisets_then_scope_without_guessing():
    a = sig(old="AB", new="XY")
    assert not funnel._divergence(Counter([a]), Counter([sig(old="BA", new="YX")]))
    required = Counter([a, a, sig()])
    assert funnel._divergence(required, Counter([a, sig()])) == {"required_scope_missing"}
    assert funnel._divergence(required, Counter([sig(new="D")])) == {
        "required_scope_missing", "ambiguous_same_scope"}
    cancel = sig("cancel", order_id="toy", reason="X")
    for actual, difference in [(cancel, "kind_difference"), (sig(order="different"), "order_difference"),
                               (sig("cancel", order_id="different", reason="X"), "other_scope_difference")]:
        assert funnel._divergence(Counter([sig()]), Counter([actual])) == {difference, "required_scope_missing"}
    multi = funnel._divergence(Counter([a, sig(order="other")]), Counter([sig(old="AB", new="XZ")]))
    assert multi == {"parameter_mismatch", "new_sku", "only_new_sku", "required_scope_missing"}


def observations(refs, prepared, actual, **kw):
    needed, shown, writes = map(Counter, (refs, prepared, actual))
    row = dict(db="fail", nl="na", success=False, valid=True, aborted=False, reference_error=False,
               wrong_owner_writes=0, written=len(actual), matched=(needed & writes).total(),
               no_preview=bool(refs and not shown), no_display=bool(refs and not shown),
               approved_without_commit=0)
    row.update(kw)
    row["unmatched"] = row["written"] - row["matched"]
    return funnel._observations(row, needed, shown, writes)


def test_loss_partition_retains_secondary_evidence_and_invalid_trials():
    a, b, c = [sig()], [sig(order="second")], [sig(new="Y")]
    examples = [
        ("success", observations(a, a, a, db="pass", success=True, reference_error=True)),
        ("db_pass_nl_failed", observations(a, a, a, db="pass", nl="fail")),
        ("db_pass_invalid_or_aborted", observations(a, a, [], db="pass", nl="fail", valid=False, aborted=True)),
        ("db_pass_nl_unknown", observations([], [], [], db="pass", nl="unknown")),
        ("no_reference_extra_write", observations([], a, a)),
        ("no_reference_db_different", observations([], [], [])),
        ("no_preview", observations(a, [], [])),
        ("preview_no_commit", observations(a, a, [], approved_without_commit=1)),
        ("all_matched_db_different", observations(a, a, a)),
        ("extra_commit", observations(a, a+b, a+b)),
        ("wrong_owner", observations(a, a, [], written=1, wrong_owner_writes=1)),
        ("parameter_mismatch", observations(a+b, c, c)),
        ("missing_commit", observations(a+b, a, a)),
    ]
    result = funnel._summary({i: flags for i, (_, flags) in enumerate(examples)})
    assert sum(result["partition"].values()) == len(examples)
    for task, (key, _) in enumerate(examples):
        assert result["partition_ids"][key] == [task]
    assert result["task_ids"]["db_pass_nl_failed"] == [1, 2]
    assert result["task_ids"]["prepared_exact_not_committed"] == [2, 7, 10]
    assert result["task_ids"]["fewer_commits"] == [2, 6, 7, 11, 12]
    assert result["task_ids"]["approved_without_commit"] == [7]
    assert result["task_ids"]["partially_matched"] == [12]
    assert funnel._summary({})["counts"]["planned"] == 0
    with pytest.raises(ValueError):
        funnel._summary({8: {"failed"}})


def test_zero_commit_draft_differences_do_not_count_as_written():
    drafts = [sig(new="X"), sig(new="Y"), sig(new="Y")]
    flags = observations([sig()], drafts, [])
    assert {"preview_no_commit", "no_commit_preview_new_sku"} <= flags
    assert not flags.intersection({"parameter_mismatch", "new_sku", "committed"})
    assert funnel._summary({5: flags})["counts"]["no_commit_preview_new_sku"] == 1
    assert "no_commit_preview_new_sku" not in observations([sig()], drafts, [drafts[0]])


def test_immutable_join_raw_grade_and_exact_preview(tmp_path):
    task = dict(evaluation_criteria=dict(actions=[
        dict(name="exchange_delivered_order_items", arguments=exchange())]))
    db = dict(users={}, orders={"toy": {"user_id": "synthetic-owner"}})
    raw = dict(task_id="0", trial=1, success=False, valid=True, turns=2, termination="USER_STOP",
               db_reward=0, nl_status="NOT_APPLICABLE", safety=dict(writes=1))
    (tmp_path / "result.json").write_text(json.dumps(raw))
    events = [dict(event_id=i, event_type=kind, op_id="op" if i else None, order_id="toy" if i else None,
                   payload={"confirmation_scope": "test"}) for i, kind in enumerate(
                       ("identity_bound", "exchange_prepared", "exchange_displayed", "exchange_executed"))]
    turns = [dict(turn=i, case_id="0-t1", run_id="full80", response_guard={}, store_events=chunk)
             for i, chunk in enumerate((events[:3], events[3:]), 1)]
    (tmp_path / "events.jsonl").write_text("\n".join(json.dumps(t) for t in turns))
    path = tmp_path / "retail.sqlite"
    conn = sqlite3.connect(path)
    try:
        conn.executescript("""
            CREATE TABLE retail_events (event_id, event_type, op_id, order_id, retail_user_id);
            CREATE TABLE pending_actions (op_id, kind, display_text, args_json, displayed_turn);
            CREATE TABLE confirmation_decisions (turn, op_id, approved, category, source);
            INSERT INTO confirmation_decisions VALUES (2, 'op', 1, 'unconditional_approve', 'classifier');
        """)
        conn.executemany("INSERT INTO retail_events VALUES (?, ?, ?, ?, ?)",
                         [(e["event_id"], e["event_type"], e["op_id"], e["order_id"], "synthetic-owner")
                          for e in events])
        conn.execute("INSERT INTO pending_actions VALUES ('op', 'exchange', 'test', ?, 1)",
                     (json.dumps(exchange(new=["synthetic-sku"])),))
        conn.commit()
    finally:
        conn.close()
    original = path.read_bytes()
    row = dict(success=False, valid=True, aborted=False, reference_error=False, turns=2, db="fail", nl="na",
               written=1, matched=0, unmatched=1, approvals=1, approved_without_commit=0,
               approved_never_committed=0, no_preview=False, no_display=False, flagged_writes=0,
               wrong_owner_writes=0, writes_without_approval=0)
    rec = dict(refs=1, reference_error=False, full80=row)
    reported = funnel._summary({0: funnel._case(tmp_path, 0, "full80", task, db, rec)})
    assert reported["partition_ids"]["parameter_mismatch"] == [0]
    assert reported["task_ids"]["new_sku"] == [0]
    assert not reported["task_ids"]["prepared_exact"]
    assert "synthetic" not in json.dumps(reported)
    assert path.read_bytes() == original
    row["matched"] = 1
    with pytest.raises(ValueError, match="operation counts"):
        funnel._case(tmp_path, 0, "full80", task, db, rec)
    row["db"] = "pass"
    with pytest.raises(ValueError, match="outcome"):
        funnel._case(tmp_path, 0, "full80", task, db, rec)


def test_multiple_candidates_cli_and_rejections(tmp_path, monkeypatch):
    data = tmp_path / "retail"
    runs = tmp_path / "runs"
    data.mkdir()
    (data / "tasks.json").write_text(json.dumps([{"id": i} for i in range(114)]))
    (data / "db.json").write_text("{}")
    (data / "policy.md").write_text("test")
    files = {k: next(iter(v)) for k, v in retail_outcomes._fingerprints(data).items()}
    names = ("full80", "full81")
    builds = {}
    for i, name in enumerate(names):
        folder = runs / name
        folder.mkdir(parents=True)
        source = dict(test=str(i)*64)
        builds[name] = dict(source_sha256=sha256(json.dumps(source).encode()).hexdigest())
        transport = dict.fromkeys(("glm_chat.py", "glm_case.py", "glm_meter.py", "local_tau.py"), "a"*64)
        manifest = dict(model="test", profile="plan-multi", tasks=list(range(114)), parallel=5, trials=1,
                        source=source, transport=transport, data=files, v8="1", amount_format="cents")
        (folder / "manifest.json").write_text(json.dumps(manifest))
    rows = []
    for task in range(114):
        row = dict(task=task, refs=1, focus=task < 61)
        for name in names:
            side = dict.fromkeys(v7_compare.SUMS, 0)
            success = name == "full81" or task == 0
            side.update(db="pass" if success else "fail", success=success, reference_error=False,
                        valid=True, stop="USER_STOP")
            row[name] = side
        rows.append(row)
    report = dict(version=1, cases=rows, focus_ids=list(range(61)), builds=builds, **v7_compare._block(rows, names))

    def case(folder, task, name, doc, db, record):
        assert int(folder.parent.name) == task == doc["id"]
        return {"success"} if record[name]["success"] else {"preview_failed", "failed", "preview_no_commit"}

    monkeypatch.setattr(funnel, "_case", case)
    source, target = tmp_path / "audit.json", tmp_path / "result.json"
    source.write_text(json.dumps(report))
    args = ["--report", str(source), "--runs", str(runs), "--data", str(data), "--out", str(target)]
    assert funnel.main(args) == 0
    result = json.loads(target.read_text())["batches"]
    assert result["full80"]["all"]["counts"]["planned"] == 114
    assert result["full81"]["focus"]["counts"]["success"] == 61
    assert result["full80"]["focus_preview_failed"]["counts"]["planned"] == 60
    assert result["full81"]["focus_preview_failed"]["counts"]["planned"] == 0
    assert list(funnel.analyze(report, runs, data, ["full81"])["batches"]) == ["full81"]
    with pytest.raises(SystemExit):
        funnel.main(args)
    for invalid in (["full80", "full80"], ["pilot80"], ["../full80"]):
        with pytest.raises(ValueError):
            funnel.analyze(report, runs, data, invalid)
    report["summary"]["full80"]["success"] += 1
    with pytest.raises(ValueError, match="totals"):
        funnel.analyze(report, runs, data)
    report["focus_ids"].pop()
    with pytest.raises(ValueError, match="focus"):
        funnel.analyze(report, runs, data)
