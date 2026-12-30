"""Offline two-trial fixtures with V8 and V9 manifests, raw judges, events and metering."""
from contextlib import closing
import json
import sqlite3

import pytest

from evaluation.harness import v7_compare, v8_audit, v9_audit
from evaluation.harness.plan_challenge import read
from test_v8_audit import arguments, make_batch, sample, write  # noqa: F401


def build(root, name, data, seed, passed):
    outcomes, _ = make_batch(root, name, "111", data, seed, success=passed)
    manifest = root / name / "manifest.json"
    m = read(manifest)
    for filename, digest in m["transport"].items():
        directory = "core" if filename == "glm_chat.py" else "evaluation/harness"
        m["source"][f"{directory}/{filename}"] = digest
    if name.startswith("full9"):
        m["v9"] = "1"
    write(manifest, m)
    for task in (0, 1):
        folder = root / name / str(task) / "trial-1"
        raw = read(folder / "result.json")
        raw.update(nl_status="OK", reward=raw["db_reward"] * raw["nl_reward"])
        write(folder / "result.json", raw)
        judge = dict(task_id=task, status="OK", db_match=not task, official_reward=dict(reward=int(not task)),
                     predicted_hash="c"*64, snapshot_hash="c"*64, gold_hash=("e" if task else "c")*64)
        write(folder / "judge.json", dict(db=judge, nl=dict(status="OK", reward=raw["nl_reward"])))
    with closing(sqlite3.connect(root / "usage.sqlite")) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS usage(label, status, input, output, reserved);
            CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, cap INTEGER);
            INSERT OR IGNORE INTO settings VALUES (1,500);
        """)
        for task in (0, 1):
            db.execute("INSERT INTO usage VALUES (?, 'ok', 2, 1, 3)", (f"{name}/{task}/1",))
        db.execute("INSERT INTO usage VALUES (?, '429', 0, 0, 0)", (f"{name}/1/1",))
        db.commit()
    return outcomes


@pytest.fixture
def paths(sample, monkeypatch):
    monkeypatch.setattr(v9_audit, "FOCUS_COUNT", 1)
    monkeypatch.setattr(v9_audit, "SPLIT", dict(zero=(1, 0), one=(1, 1), multi=(0, 0)))
    reports, v8 = sample["reports"], sample["runs"]
    v9 = v8.parent / "v9"
    hashes = read(v8 / "full80/manifest.json")["data"]
    prior = build(v8, "full82", hashes, "5", True)
    current = {name: build(v9, name, hashes, seed, passed)
               for name, seed, passed in (("full90", "6", False), ("full91", "7", True))}
    write(reports / v9_audit.PRIOR, dict(version=1, batches=dict(full82=prior)))
    write(reports / v9_audit.CURRENT, dict(version=1, batches=current))
    old = v8_audit.compare(**sample, batches=["full82"])
    write(reports / "plan-v8-full.json", old)
    write(reports / "plan-v8-focus.json", dict(version=1, summary=dict(task_ids=[1]), cases=[dict(task=1)]))
    return dict(v8=v8, runs=v9, data=sample["data"], reports=reports)


def test_pairing_replays_and_meter_are_joined_without_customer_data(paths):
    before = dict(v7_compare.EXPECTED)
    argv = [*arguments(paths), "--batches", "full90", "full91"]
    assert v9_audit.main(argv) == 0
    report = read(paths["reports"] / v9_audit.OUTPUT)
    assert report["paired"]["full82_vs_full90"]["loss_ids"] == [0]
    assert report["paired"]["full90_vs_full91"]["gain_ids"] == [0]
    assert report["summary"]["full90"]["db_matches_nl_failed"] == 1
    assert report["summary"]["full91"]["nl"] == {"pass": 2}
    assert report["groups"]["focus"]["summary"]["full91"]["no_preview"] == 1
    assert report["groups"]["nonfocus"]["summary"]["full90"]["matched_rate"] is None
    assert report["focus_ids"] == [1]
    assert report["funnel"]["full90"]["focus"]["partition_ids"]["no_preview"] == [1]
    assert report["parity"]["full90"]["all"]["partition_ids"]["db_match_nl_failed"] == [0]
    assert report["meter"]["full91"]["ok"] == 2 and report["meter"]["full90"]["rate_limited"] == 1
    assert report["settings"]["parallel"] == 5 and report["safety"]["full91"]["affected_ids"] == []
    assert report["builds"]["full82"]["v9"] == "0" and report["builds"]["full91"]["v9"] == "1"
    assert "private-" not in json.dumps(report) and "#W" not in json.dumps(report)
    assert v7_compare.EXPECTED == before
    with pytest.raises(SystemExit):
        v9_audit.main(argv)


@pytest.mark.parametrize("issue", [
    "feature", "transport", "order", "model", "data", "judge", "result", "outcome", "ledger", "cohort", "meter",
])
def test_inconsistent_inputs_fail_closed(paths, issue):
    root, reports = paths["runs"], paths["reports"]
    folder = root / "full90/0/trial-1"
    manifest = root / "full90/manifest.json"
    before = dict(v7_compare.EXPECTED)
    if issue in ("feature", "transport", "order", "model"):
        m = read(manifest)
        if issue == "transport":
            m["source"]["core/glm_chat.py"] = "2"*64
        elif issue == "order":
            m["tasks"].reverse()
        else:
            m["v9" if issue == "feature" else "model"] = "0"
        write(manifest, m)
    elif issue == "data":
        (paths["data"] / "policy.md").write_text("changed", encoding="utf8")
    elif issue == "judge":
        judge = read(folder / "judge.json")
        judge["nl"]["reward"] = 1
        write(folder / "judge.json", judge)
    elif issue == "result":
        raw = read(folder / "result.json")
        raw["safety"]["writes"] = 1
        write(folder / "result.json", raw)
    elif issue == "outcome":
        outcomes = read(reports / v9_audit.CURRENT)
        outcomes["batches"]["full90"]["data_verified"] = False
        write(reports / v9_audit.CURRENT, outcomes)
    elif issue == "ledger":
        with closing(sqlite3.connect(folder / "retail.sqlite")) as db:
            db.execute("INSERT INTO retail_events VALUES (1, 'identity_bound', NULL, NULL, 'private-user')")
            db.commit()
    elif issue == "cohort":
        historical = read(reports / "plan-v7-diagnose-76.json")
        for case in historical["cases"]:
            case["after"]["bound_reference"] = False
        write(reports / "plan-v7-diagnose-76.json", historical)
    elif issue == "meter":
        # Aggregate unchanged, costs silently assigned to the wrong trials.
        with closing(sqlite3.connect(root / "usage.sqlite")) as db:
            db.execute("UPDATE usage SET input=3, reserved=4 WHERE label='full90/0/1' AND status='ok'")
            db.execute("UPDATE usage SET input=1, reserved=2 WHERE label='full90/1/1' AND status='ok'")
            db.commit()
    with pytest.raises(ValueError):
        v9_audit.compare(**paths)
    assert v7_compare.EXPECTED == before
    assert not (reports / v9_audit.OUTPUT).exists()


def test_no_path_escape_or_in_place_output(paths):
    for batches in (("../full90",), ("full90", "full90"), ("full82",)):
        with pytest.raises(ValueError):
            v9_audit.compare(**paths, batches=batches)
    for name in ("runs", "v8", "data"):
        target = paths[name] / "new.json"
        with pytest.raises(SystemExit):
            v9_audit.main([*arguments(paths), "--out", str(target)])
        assert not target.exists()


def test_missing_references_are_not_extra_commits():
    cases = [dict(refs=2, x=dict(written=w, matched=m, unmatched=w-m, db="fail", nl="na"))
             for w, m in ((3, 2), (2, 2), (1, 1), (0, 0))]
    total = dict(reference_operations=8, written=6, matched=5, unmatched=1)
    v9_audit._extend(total, cases, "x")
    assert total["matched_rate"] == 5/8 and total["precision"] == 5/6
    assert total["unmatched_reference_operations"] == 3 and total["unmatched"] == 1
    assert total["exact_task"] == total["partially_matched"] == total["no_match"] == 1


def test_approval_and_owner_alerts_are_included_once_per_task():
    row = dict(flagged_writes=0, reported_unconfirmed=0, reported_duplicate_operations=0,
               wrong_owner_writes=1, writes_without_approval=2)
    safety = v9_audit._safety([dict(task=3, x=row)], "x")
    assert safety["affected_ids"] == [3] and safety["affected_tasks"] == 1
    assert safety["task_ids"]["writes_without_approval"] == [3]
