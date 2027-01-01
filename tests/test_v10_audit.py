"""The paired report checks stored evidence, never makes a model or grader call."""

from contextlib import closing
import json
import sqlite3

import pytest

from evaluation.harness import v10_audit as report


def saved(name):
    return json.loads((report.REPO / "reports" / "archive" / name).read_text("utf-8-sig"))


def test_frozen_groups_detect_swaps_even_when_all_totals_agree():
    rows = saved("plan-v8-full.json")["cases"]
    report._cohort(rows, report.ANCHOR)
    multi = [r for r in rows if r["group"] == "multi"]
    assert len(multi) == 44 and sum(r["refs"] for r in multi) == 116
    assert sum(r["focus"] for r in rows) == 61
    a = multi[0]
    b = next(r for r in multi if r["refs"] != a["refs"])
    a["refs"], b["refs"] = b["refs"], a["refs"]
    with pytest.raises(ValueError, match="split"):
        report._cohort(rows, report.ANCHOR)


def test_resummarize_archived_reports_without_changing_official_metrics():
    old = saved("plan-v9-full.json")
    names = ("full93", "full94")
    rows = old["cases"]
    for row in rows:
        for key in names:
            row[key].update(cny=0, service_cny=0)
    for group in ("all", "multi", "one", "zero"):
        wanted = old if group == "all" else old["groups"][group]
        cases = rows if group == "all" else [r for r in rows if r["group"] == group]
        new = report._block(cases, names)
        for key in names:
            expected = wanted["summary"][key]
            assert {k: new["summary"][key][k] for k in expected} == expected
        key = "full93_vs_full94"
        for k, v in wanted["paired"][key].items():
            assert new["paired"][key][k] == v
        assert new["safety"] == {k: wanted["safety"][k] for k in names}


def row(passed, matched, extra=0, **kwargs):
    r = dict.fromkeys(report.v7_compare.SUMS, 0)
    r.update(
        success=passed,
        valid=True,
        aborted=False,
        reference_error=False,
        matched=matched,
        unmatched=extra,
        written=matched + extra,
        nl="na",
        db="pass" if passed else "fail",
        stop="STOP",
        cny=0.003,
        service_cny=0.001,
    )
    r.update(kwargs)
    return r


def test_extra_writes_do_not_count_as_matches_or_override_strict_failures():
    cases = [
        dict(task=8, refs=2, a=row(False, 1), b=row(False, 2, 1)),
        dict(
            task=9, refs=2, a=row(True, 2), b=row(False, 2, wrong_owner_writes=1, writes_without_approval=1)
        ),
        dict(task=10, refs=2, a=row(False, 1), b=row(True, 2)),
        dict(
            task=11, refs=2, a=row(False, 1), b=row(False, 0, stop="BUDGET_STOP", valid=False, aborted=True)
        ),
    ]
    result = report._block(cases, ("a", "b"))
    s = result["summary"]["b"]
    assert (s["planned"], s["success"], s["invalid"]) == (4, 1, 1)
    assert s["success_per_planned"] == 0.25
    assert s["all_matched"] == 3 and s["exact_task"] == 2
    assert s["unmatched"] == 1 and s["unmatched_reference_operations"] == 2
    assert s["precision"] == 6 / 7
    assert s["db_mismatch_despite_exact_actions"] == [9]
    assert s["budget_stop_ids"] == [11]
    assert result["safety"]["b"]["affected_ids"] == [9]
    pair = result["paired"]["a_vs_b"]
    assert pair["gain_ids"] == [10] and pair["loss_ids"] == [9]
    assert pair["both_failed_more_matched_ids"] == [8]
    assert pair["progress"]["matched"] == dict(higher_ids=[8, 10], lower_ids=[11], unchanged=1, net=1)
    assert pair["delta_pp"] == 0 and pair["p"] == 1


def test_wilson_boundaries_and_single_pair():
    assert report._interval(0, 0) is None
    assert report._interval(0, 44)[0] == pytest.approx(0)
    assert report._interval(44, 44)[1] == pytest.approx(1)
    low, high = report._interval(22, 44)
    assert low == pytest.approx(1 - high)
    assert low < 0.5 < high


def meter_run(tmp_path):
    path = tmp_path / "full_a"
    path.mkdir()
    with closing(sqlite3.connect(tmp_path / "usage.sqlite")) as db, db:
        db.executescript(
            """
        CREATE TABLE settings (cap INTEGER);
        INSERT INTO settings VALUES(900000);
        CREATE TABLE usage(label TEXT,status TEXT,input INTEGER,output INTEGER,reserved INTEGER);
        INSERT INTO usage VALUES
          ('full_a/1/1','ok',70,13,83),
          ('full_a/1/1','ok',10,7,17),
          ('full_a/1/1','429',0,0,0),
          ('full_a/1/1','reserved',NULL,NULL,150000),
          ('full_a/2/1','500',0,0,150000),
          ('fullXa/1/1','ok',102,3,105);
        """
        )
    rows = [
        dict(task=1, r=dict(requests=2, input_tokens=80, output_tokens=20, stop="STOP")),
        dict(task=2, r=dict(requests=0, input_tokens=0, output_tokens=0, stop="BUDGET_STOP")),
    ]
    return path, rows


def test_meter_separates_rejections_and_unsettled_reservations(tmp_path):
    path, rows = meter_run(tmp_path)
    m = report._meter(path, "r", 800000, rows)
    assert m["billed_tokens"] == 100 and m["held_tokens"] == 300000
    assert m["ok"] == 2 and m["unfinished"] == m["other_rejected"] == m["rate_limited"] == 1
    assert m["task_ids"]["BUDGET_STOP"] == [2]
    assert m["task_ids"]["unfinished"] == [1]
    assert "cap_changed" in m["anomalies"] and "held_reservations" in m["anomalies"]


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE usage SET reserved=0 WHERE status='ok'",
        "UPDATE usage SET label='full_a/3/1' WHERE status='429'",
        "DELETE FROM usage WHERE label='full_a/1/1' AND status='ok'",
    ],
)
def test_meter_rejects_broken_billing(tmp_path, query):
    path, rows = meter_run(tmp_path)
    with closing(sqlite3.connect(tmp_path / "usage.sqlite")) as db, db:
        db.execute(query)
    with pytest.raises(ValueError):
        report._meter(path, "r", 900000, rows)


def receipts(path):
    with closing(sqlite3.connect(path / "retail.sqlite")) as db, db:
        db.executescript(
            """
        CREATE TABLE meta(key TEXT,value TEXT);
        INSERT INTO meta VALUES('amount_format','tau2-float');
        CREATE TABLE action_operations(op_id TEXT,client_user_id TEXT,conv_id TEXT,retail_user_id TEXT,
            kind TEXT,order_id TEXT,args_json TEXT);
        INSERT INTO action_operations VALUES('op','client','thread','owner','cancel','order','{}');
        CREATE TABLE pending_actions AS SELECT *,'consumed' AS status FROM action_operations;
        CREATE TABLE retail_events(op_id TEXT,client_user_id TEXT,conv_id TEXT,retail_user_id TEXT,
            event_type TEXT,order_id TEXT,payload_json TEXT);
        INSERT INTO retail_events VALUES('op','client','thread','owner','cancel_executed','order','{"kind":"cancel","args":{}}');
        """
        )


@pytest.mark.parametrize(
    "query",
    [
        "UPDATE pending_actions SET status='displayed'",
        "UPDATE action_operations SET retail_user_id='foreign'",
        "UPDATE retail_events SET conv_id='other'",
        "INSERT INTO retail_events SELECT * FROM retail_events",
        "DELETE FROM retail_events",
    ],
)
def test_receipts_and_mixed_format_manifest_checks(tmp_path, query):
    receipts(tmp_path)
    report._receipts(tmp_path, "tau2-float", 1)
    with pytest.raises(ValueError, match="currency"):
        report._receipts(tmp_path, "cents", 1)
    with closing(sqlite3.connect(tmp_path / "retail.sqlite")) as db, db:
        db.execute(query)
    with pytest.raises(ValueError):
        report._receipts(tmp_path, "tau2-float", 1)


def test_optional_outcomes_must_cover_both_batches_once(tmp_path):
    first = tmp_path / "first.json"
    first.write_text(json.dumps(dict(version=1, batches=dict(a={}))), encoding="utf8")
    second = tmp_path / "second.json"
    second.write_text(json.dumps(dict(version=1, batches=dict(b={}))), encoding="utf8")
    assert report._outcomes([], ("a", "b")) == ({}, [])
    result, digests = report._outcomes([first, second], ("a", "b"))
    assert set(result) == {"a", "b"} and len(digests) == 2
    with pytest.raises(ValueError, match="Duplicate"):
        report._outcomes([first, first], ("a", "b"))
    with pytest.raises(ValueError, match="Missing"):
        report._outcomes([first], ("a", "b"))


def test_cli_does_not_overwrite_reports(tmp_path):
    out = tmp_path / "prior.json"
    out.write_bytes(b"preserve")
    with pytest.raises(SystemExit):
        report.main(["--before", "a", "--after", "b", "--out", str(out)])
    assert out.read_bytes() == b"preserve"


def test_mixed_money_is_labelled_instead_of_converting_results(monkeypatch, tmp_path):
    paths = [tmp_path / "history", tmp_path / "current"]
    for path in paths:
        path.mkdir()
    groups = ["zero", "one", "multi"]
    scripts = [dict(task=i, refs=i, group=g, focus=i == 1) for i, g in enumerate(groups)]
    monkeypatch.setattr(report, "_definitions", lambda *_: (scripts, {}))
    monkeypatch.setattr(report.retail_outcomes, "_fingerprints", lambda *_: {})
    monkeypatch.setattr(report, "_plan", lambda *_: dict(token_cap=100, data={}))

    def arm(path, name, m, rows, index, outcome):
        for item in rows:
            item[name] = row(name == "current", item["refs"])
        build = dict.fromkeys(
            (*report.SETTINGS, *report.FEATURES, "transport_sha256", "tariff_sha256", "order_sha256"), "1"
        )
        build.update(source_sha256="version", amount_format="cents" if path == paths[0] else "tau2-float")
        return build

    monkeypatch.setattr(report, "_read_arm", arm)
    monkeypatch.setattr(report, "_meter", lambda *_: dict(billed_tokens=0, ok=0))
    out = report.compare(*paths)
    assert out["comparison"]["mixed_currency"]
    assert out["comparison"]["settings_changed"] == ["amount_format"]
    assert out["comparison"]["source_identical"]
    assert out["summary"]["history"]["success"] == 0
    assert out["summary"]["current"]["success"] == 3
    assert out["paired"]["history_vs_current"]["gain_ids"] == [0, 1, 2]


def test_plan_allows_new_batch_names_but_rejects_duplicates_and_extra_trials(tmp_path):
    batch = tmp_path / "future_120"
    trial = batch / "9/trial-1"
    trial.mkdir(parents=True)
    digest = "d" * 64
    transport = {k: digest for k in ("glm_case.py", "local_tau.py", "glm_chat.py", "glm_meter.py")}
    source = {("core/" if k == "glm_chat.py" else "evaluation/harness/") + k: v for k, v in transport.items()}
    data = dict.fromkeys(("tasks.json", "db.json", "policy.md"), digest)
    fingerprints = {k: {v} for k, v in data.items()}
    manifest = dict(
        profile="plan-multi",
        model="offline",
        trials=1,
        tasks=[9],
        source=source,
        transport=transport,
        data=data,
        amount_format="tau2-float",
        parallel=2,
        token_cap=100,
        dialogue_limit=24,
        v10="1",
    )
    path = batch / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf8")
    assert report._plan(batch, {9: None}, fingerprints) == manifest
    path.write_text(json.dumps(dict(manifest, tasks=[9, 9])), encoding="utf8")
    with pytest.raises(ValueError, match="complete trial"):
        report._plan(batch, {9: None}, fingerprints)
    path.write_text(json.dumps(manifest), encoding="utf8")
    (batch / "9/trial-2").mkdir()
    with pytest.raises(ValueError, match="trial"):
        report._plan(batch, {9: None}, fingerprints)
