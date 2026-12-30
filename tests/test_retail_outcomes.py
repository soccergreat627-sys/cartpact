"""The outcome audit tests need no τ² or model installation."""
import copy
import json

import pytest

from evaluation.harness import retail_outcomes as audit


def db(**orders):
    return {"users": {}, "orders": orders, "products": {}}


def test_entity_union_counts_each_changed_record_once():
    initial = db(a=0, b=0, c=0, d=0, unchanged=0)
    target = db(a=1, b={"f": 1, "g": 2}, c=3, d=0, unchanged=0)
    actual = db(a=1, b={"f": 1, "g": 3}, c=0, d=1, unchanged=0)
    assert audit.entity_counts(initial, target, actual) == {
        "fulfilled": 1, "missed": 1, "wrong_fields": 1, "off_target": 1,
        "wrong": 2, "changed_entities": 4, "target_entities": 3, "actual_entities": 3,
    }


def test_cross_table_keys_insert_delete_and_null_are_distinct():
    initial, target, actual = db(x=None), db(), db()
    target["users"]["x"] = None
    actual["products"]["x"] = {"item": 4}
    counts = audit.entity_counts(initial, target, actual)
    assert [counts[k] for k in audit.PARTS] == [1, 1, 0, 1]


def test_wrong_order_is_one_missed_and_one_off_target():
    counts = audit.entity_counts(db(x=0, y=0), db(x=1, y=0), db(x=0, y=1))
    assert [counts[k] for k in audit.PARTS] == [0, 1, 0, 1]


def write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf8")


class Local:
    fingerprints = {"db.json": {"seed"}}
    initial = db(secret_id={"a": 1}, x=0, y=0)

    def reference(self, task):
        if task == 9:
            raise ValueError("private-data")
        return db(secret_id={"a": 2}, x=0, y=0), "expected", int(task == 2)

    def prediction(self, path):
        return db(secret_id={"a": 1}, x=0, y=0), "observed"


def fixture(directory, task=1, trial=1, valid=True):
    errors = [{"arguments": "private-data"}] if task == 2 else []
    status = "INVALID_REFERENCE" if errors else "OK"
    case = directory / str(task) / f"trial-{trial}"
    write(case / "result.json", dict(task_id=str(task), trial=trial, valid=valid, db_status=status,
                                      db_reward=0.0, reference_errors=errors, text="private-data"))
    write(case / "judge.json", {"db": dict(task_id=task, db_match=False, status=status,
          official_reward={"reward": 0}, gold_errors=errors, gold_hash="expected",
          predicted_hash="observed", snapshot_hash="observed", description="private-data")})
    return case


def test_mixed_batch_excludes_errors_and_does_not_export_input(tmp_path):
    write(tmp_path / "manifest.json", dict(tasks=[1, 2, 3, 4, 9], trials=2, data={"db.json": "seed"}))
    fixture(tmp_path)
    fixture(tmp_path, task=2)
    fixture(tmp_path, task=3, valid=False)
    fixture(tmp_path, task=9)
    result = audit.batch(tmp_path, Local())
    assert result["planned"] == 10 and result["db_checked"] == 3
    assert result["statuses"] == dict(ok=1, reference_error=1, invalid_run=1, missing=6,
                                      replay_error=1, audit_mismatch=0, data_mismatch=0)
    assert result["reference_anomalies"] == 1
    assert result["entities"]["changed_entities"] == result["entities"]["missed"] == 1
    assert all(s not in json.dumps(result) for s in ("private-data", "secret_id", "observed", "expected"))


@pytest.mark.parametrize("field,value", [("gold_hash", "bad"), ("predicted_hash", "bad"),
                                           ("snapshot_hash", "bad"), ("task_id", "0"), ("db_match", True)])
def test_mismatched_judge_is_quarantined(tmp_path, field, value):
    case = fixture(tmp_path)
    judge = audit._read(case / "judge.json")
    judge["db"][field] = value
    write(case / "judge.json", judge)
    row = audit._case(case, 1, 1, Local())
    assert row["status"] == "audit_mismatch" and "entities" not in row


def test_no_changes_is_database_match_but_no_entity_credit(tmp_path):
    case = fixture(tmp_path)
    result, judge = audit._read(case / "result.json"), audit._read(case / "judge.json")
    result["db_reward"] = 1.0
    judge["db"].update(gold_hash="observed", db_match=True, official_reward={"reward": 1})
    write(case / "judge.json", judge)
    write(case / "result.json", result)
    replay = Local()
    replay.reference = lambda task: (copy.deepcopy(replay.initial), "observed", 0)
    totals = audit.summarize([audit._case(case, 1, 1, replay)])
    assert totals["db_matches_clean"] == 1
    assert totals["entities"]["changed_entities"] == 0
    assert totals["entities"]["fulfilled_per_changed"] is None
    assert totals["entities"]["fulfilled_per_target"] is None


def test_seed_drift_and_newlines(tmp_path):
    for name in ("db.json", "policy.md", "tasks.json"):
        (tmp_path / name).write_bytes(b"{}\r\n")
    hashes = audit._fingerprints(tmp_path)
    for name in hashes:
        (tmp_path / name).write_bytes(b"{}\n")
    assert audit._fingerprints(tmp_path) == hashes
    write(tmp_path / "manifest.json", dict(tasks=[1], trials=1, data={"db.json": "changed"}))
    result = audit.batch(tmp_path, Local())
    assert not result["data_verified"] and result["statuses"]["data_mismatch"] == 1


def test_batch_name_must_be_a_single_path_component(tmp_path):
    with pytest.raises(SystemExit):
        audit.main(["--tau", str(tmp_path), "--runs", str(tmp_path),
                    "--batches", "../private", "--out", str(tmp_path / "out.json")])
