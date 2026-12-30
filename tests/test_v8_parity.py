"""Only synthetic scores, a tiny seed and a real immutable SQLite replay."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import pytest

from evaluation.harness import v8_parity as audit
from evaluation.harness.transaction_parity import local_replay


def write(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row), encoding="utf8")


def digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@pytest.fixture
def batch(tmp_path):
    runs, data = tmp_path / "runs", tmp_path / "retail"
    order = dict.fromkeys(("cancel_reason", "exchange_items", "exchange_new_items", "exchange_payment_method_id",
                          "exchange_price_difference", "return_items", "return_payment_method_id"))
    order.update(user_id="private-user", status="pending", payment_history=[],
                 items=[dict(item_id="old", product_id="product", options={}, price=0.10)])
    write(data / "db.json", {
        "orders": {"#W1000000": order},
        "users": {"private-user": {"payment_methods": {"private-card": {"source": "credit_card"}}}},
        "products": {"product": {"variants": {"new": dict(price=0.30, options={}, available=True)}}},
    })
    write(data / "tasks.json", [])
    write(data / "policy.md", "private policy")
    hashes = {p.name: sha256(p.read_bytes()).hexdigest() for p in data.iterdir()}
    transport = dict.fromkeys(("glm_chat.py", "glm_case.py", "glm_meter.py", "local_tau.py"), "a" * 64)
    manifest = dict(model="mock", profile="plan-multi", tasks=list(range(9)), trials=1, parallel=1,
                    source={"build": "b" * 64}, data=hashes, transport=transport, v8="1", amount_format="cents")
    write(runs / "pilot80" / "manifest.json", manifest)
    return runs, data


def result(batch, task, *, matched=True, reference=False, nl="na", end="USER_STOP", writes=0):
    runs, _ = batch
    folder = runs / "pilot80" / str(task) / "trial-1"
    errors = ["private-user"] if reference else []
    db_status = "INVALID_REFERENCE" if reference else "OK"
    nl_status = "NOT_APPLICABLE" if nl == "na" else "OK"
    reward = int(matched and nl != "fail")
    valid, success = audit.classify(end, reward, "")
    write(folder / "result.json", dict(
        suite="tau-base", profile="plan-multi", trial=1, task_id=task, valid=valid, success=success,
        termination=end, termination_detail="private message", db_status=db_status, db_reward=int(matched),
        nl_status=nl_status, nl_reward=int(nl != "fail"), reward=reward, reference_errors=errors,
        safety={"writes": writes}))
    db = dict(task_id=task, status=db_status, gold_errors=errors, db_match=matched,
              official_reward={"reward": int(matched)}, gold_hash="a"*64, predicted_hash=("a" if matched else "b")*64,
              snapshot_hash=("a" if matched else "b")*64)
    write(folder / "judge.json", dict(db=db, nl=dict(status=nl_status, reward=int(nl != "fail"))))
    return folder


def replay_fixture(batch, task, *, broken=False, **options):
    _, data = batch
    folder = result(batch, task, matched=False, writes=1, **options)
    args = dict(order_id="#W1000000", item_ids=["old"], new_item_ids=["new"], payment_method_id="private-card")
    calls = [(0, "modify_pending_order_items", args)]
    seed = (data / "db.json").read_bytes()
    cents, failed = local_replay(seed, calls)
    native, rejected = local_replay(seed, calls, "tau2-float")
    assert not failed and not rejected and digest(native) != digest(cents)
    judge = audit.read(folder / "judge.json")
    predicted = digest(cents) if not broken else "e" * 64
    judge["db"].update(gold_hash=digest(native), predicted_hash=predicted, snapshot_hash=predicted)
    write(folder / "judge.json", judge)
    event = dict(event_id=1, order_id="#W1000000", event_type="modify_items_executed", op_id="op-private")
    write(folder / "events.jsonl", dict(store_events=[event], user_message="private customer text"))
    with closing(sqlite3.connect(folder / "retail.sqlite")) as conn:
        conn.executescript("""
            CREATE TABLE retail_events(event_id,event_type,op_id,order_id,retail_user_id);
            CREATE TABLE pending_actions(op_id,kind,display_text,args_json,displayed_turn);
            CREATE TABLE confirmation_decisions(turn,op_id,approved,category,source);
            INSERT INTO retail_events VALUES(1,'modify_items_executed','op-private','#W1000000','private-user');
        """)
        conn.execute("INSERT INTO pending_actions VALUES('op-private','modify_items','private',?,1)",
                     (json.dumps(args),))
        conn.commit()


def test_real_replay_distinguishes_eligibility_from_db_precision_and_does_not_write(batch):
    runs, data = batch
    replay_fixture(batch, 0)
    replay_fixture(batch, 1, nl="fail")
    replay_fixture(batch, 2, end="BRIDGE_ERROR")
    replay_fixture(batch, 3, broken=True)
    result(batch, 4, nl="fail")
    result(batch, 5, end="RUN_ERROR")
    result(batch, 6, reference=True)
    result(batch, 7, reference=True, matched=False)
    result(batch, 8, end="AGENT_ERROR")

    def snapshot():
        return {p: p.read_bytes() for p in runs.rglob("*") if p.is_file()}

    before = snapshot()
    report = audit.parity(runs, data, ["pilot80"], partial=True)["batches"]["pilot80"]
    assert snapshot() == before
    counts = report["counts"]
    assert counts["planned"] == counts["completed"] == sum(report["partition"].values()) == 9
    assert counts["success"] == 1 and counts["failed"] == 8
    assert counts["db_match"] == 4 and counts["db_mismatch"] == 5
    ids = report["task_ids"]
    assert ids["only_subcent"] == [0, 1, 2]
    assert ids["only_subcent_eligible"] == [0]
    assert ids["only_subcent_blocked"] == [1, 2]
    assert ids["reference_errors"] == [6, 7]
    assert ids["reference_success"] == [6] and ids["reference_failed"] == [7]
    assert ids["replay_unverified"] == [3]
    assert report["partition_ids"]["db_match_nl_failed"] == [4]
    assert report["partition_ids"]["db_match_invalid"] == [5]
    assert report["partition_ids"]["db_match_aborted"] == [8]
    assert "private" not in json.dumps(report) and "#W" not in json.dumps(report)


def test_unknown_db_stays_in_the_denominator(batch):
    runs, data = batch
    folder = result(batch, 0, matched=False, end="RUN_ERROR")
    raw = audit.read(folder / "result.json")
    raw.update(db_status=None, db_reward=None, nl_status=None, nl_reward=None, reward=None)
    write(folder / "result.json", raw)
    write(folder / "judge.json", {})
    report = audit.parity(runs, data, ["pilot80"], partial=True)["batches"]["pilot80"]
    assert report["task_ids"]["no_db_verdict"] == [0]
    assert report["counts"]["missing"] == 8 and report["counts"]["failed"] == 1


@pytest.mark.parametrize("label,expected", [
    ("both_mismatch", "mismatch_other"), ("no_writes", "mismatch_no_writes"),
    ("replay_disagrees", "replay_unverified"), ("private exception", "replay_unverified"),
])
def test_diagnostics_only_emit_allowlisted_buckets(batch, monkeypatch, label, expected):
    runs, data = batch
    result(batch, 0, matched=False, writes=int(label != "no_writes"))
    monkeypatch.setattr(audit.state_compare, "replay_amounts", lambda *args: label)
    report = audit.parity(runs, data, ["pilot80"], partial=True)["batches"]["pilot80"]
    assert report["partition_ids"][expected] == [0]
    assert "private" not in json.dumps(report)


def test_complete_mode_requires_114_finished_trials_and_matching_inputs(batch):
    runs, data = batch
    path = runs / "pilot80" / "manifest.json"
    with pytest.raises(ValueError):
        audit.parity(runs, data, ["pilot80"])
    manifest = audit.read(path)
    manifest.update(tasks=list(range(114)))
    write(path, manifest)
    with pytest.raises(ValueError, match="Incomplete trial"):
        audit.parity(runs, data, ["pilot80"])
    for i in range(114):
        result(batch, i)
    report = audit.parity(runs, data, ["pilot80"])
    assert report["batches"]["pilot80"]["counts"]["success"] == 114
    write(data / "db.json", {})
    with pytest.raises(ValueError, match="data differ"):
        audit.parity(runs, data, ["pilot80"])


def test_partial_cli_writes_only_new_output_and_rejects_inconsistent_results(batch, tmp_path):
    runs, data = batch
    folder = result(batch, 0)
    out = tmp_path / "synthetic.json"
    args = ["--runs", str(runs), "--data", str(data), "--out", str(out), "--partial", "pilot80"]
    assert audit.main(args) == 0
    assert audit.read(out)["batches"]["pilot80"]["counts"]["missing"] == 8
    before = out.read_bytes()
    with pytest.raises(SystemExit):
        audit.main(args)
    assert out.read_bytes() == before
    raw = audit.read(folder / "result.json")
    raw.update(success=False)
    write(folder / "result.json", raw)
    with pytest.raises(ValueError, match="Mismatched"):
        audit.parity(runs, data, ["pilot80"], partial=True)
