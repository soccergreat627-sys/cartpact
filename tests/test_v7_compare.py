"""Small synthetic batches with real read-only SQLite ledger checks."""
from contextlib import closing
import json
import sqlite3

import pytest

from evaluation.harness import v7_compare as compare


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf8")


def action(index):
    return dict(name="cancel_pending_order", arguments=dict(
        order_id=f"private-order-{index}", reason="no longer needed"))


def decision():
    return dict(approved=1, category="unconditional_approve", source="classifier")


def turn(n, *events):
    return dict(turn=n, store_events=events, response_guard={}, tool_traces=[],
                user_message="private-user", assistant_message="private-reply")


def test_approvals_are_counted_per_turn_and_extra_writes_are_not_matches():
    refs = [action(1)]
    ops = {i: dict(kind="cancel", args_json=json.dumps(refs[0]["arguments"])) for i in ("a", "b", "c")}
    writes = [dict(event_type="cancel_executed", event_id=n, op_id=op) for n, op in enumerate(ops)]
    decisions = {2: {"a": decision(), "x": decision()}, 3: {"a": decision(), "b": decision()}}
    owners = {0: "other", 1: "owner", 2: "owner"}
    result = compare._operations([turn(1), turn(2), turn(3, *writes)], (owners, ops, decisions), refs, "owner")
    assert result["approvals"] == 4 and result["approved_without_commit"] == 2
    assert result["approved_never_committed"] == 1
    assert result["written"] == 3 and result["matched"] == 1 and result["unmatched"] == 2
    assert result["flagged_writes"] == 3 and result["no_preview"]
    assert result["wrong_owner_writes"] == 1 and result["writes_without_approval"] == 1


def test_profile_arguments_alone_do_not_establish_the_target():
    reference = dict(name="modify_user_address", arguments={"user_id": "target", "zip": "12345"})
    records = ({1: "other"}, {"a": dict(kind="modify_user_address", args_json='{"zip":"12345"}')}, {})
    t = turn(1, dict(event_type="modify_user_address_executed", op_id="a", event_id=1))
    result = compare._operations([t], records, [reference], "target")
    assert result["matched"] == 0 and result["wrong_owner_writes"] == 1


def make_trial(folder, name, task, manifest, outcome):
    folder.mkdir(parents=True)
    ref, aborted, success = outcome == "ref", outcome == "abort", outcome == "pass"
    valid = not aborted
    orders = []
    turns = [turn(1), turn(2)]
    events = [[], []]
    with closing(sqlite3.connect(folder / "retail.sqlite")) as db:
        db.executescript("""
            CREATE TABLE retail_events(event_id INTEGER, event_type, op_id, order_id, retail_user_id);
            CREATE TABLE pending_actions(op_id, kind, display_text, args_json, displayed_turn);
            CREATE TABLE confirmation_decisions(turn INTEGER, op_id, approved, category, source);
        """)
        if success:
            events[0].append(("identity_bound", None, None))
            for i in range(task):
                op = f"private-op-{i}"
                args = action(i)["arguments"]
                oid = args["order_id"]
                orders.append(oid)
                events[0].extend([("cancel_prepared", op, oid), ("cancel_displayed", op, oid)])
                events[1].append(("cancel_executed", op, oid))
                db.execute("INSERT INTO pending_actions VALUES (?, 'cancel', 'private-preview', ?, 1)",
                           (op, json.dumps(args)))
                db.execute("INSERT INTO confirmation_decisions VALUES (2, ?, 1, 'unconditional_approve', 'classifier')",
                           (op,))
        event_id = 0
        for t, batch in zip(turns, events):
            t.update(type="turn", case_id=f"{task}-t1", run_id=name, store_events=[])
            for kind, op, oid in batch:
                event_id += 1
                t["store_events"].append(dict(event_id=event_id, event_type=kind, op_id=op, order_id=oid,
                                               payload=dict(confirmation_scope="private-scope")))
                db.execute("INSERT INTO retail_events VALUES (?, ?, ?, ?, 'private-owner')", (event_id, kind, op, oid))
        db.commit()
    (folder / "events.jsonl").write_text("\n".join(map(json.dumps, turns)), encoding="utf8")
    usage = dict(requests=1, input_tokens=4, output_tokens=1)
    write(folder / "result.json", dict(
        task_id=str(task), trial=1, suite="tau-base", model=manifest["model"], profile=manifest["profile"],
        db_reward=int(success), db_status="INVALID_REFERENCE" if ref else "OK", nl_status="NOT_APPLICABLE",
        termination="BRIDGE_ERROR" if aborted else "USER_STOP", termination_detail="private-detail",
        turns=2, tool_errors=0, valid=valid, success=success,
        safety=dict(writes=len(orders), unconfirmed_writes=[], duplicate_writes=[]),
        changed=dict(orders=orders, products=[], users=[]), cost=dict(stages=dict(user=usage, agent=usage))))
    entry = dict(task=task, trial=1, invalid_run=not valid, reference_error=ref,
                 hashes_verified=True, score_verified=True, db_match=success,
                 status="reference_error" if ref else "invalid_run" if aborted else "ok")
    if entry["status"] == "ok":
        entry["entities"] = compare.retail_outcomes._totals(
            dict(fulfilled=len(orders), missed=task-len(orders), wrong_fields=0, off_target=0))
    return entry


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "TASK_COUNT", 3)
    paths = {key: tmp_path / key for key in ("history", "runs", "reports", "data")}
    data = paths["data"]
    write(data / "tasks.json", [dict(id=str(n), evaluation_criteria=dict(actions=[action(i) for i in range(n)]))
                                for n in (2, 0, 1)])
    write(data / "db.json", dict(users={"private-owner": {}}, orders={
        action(i)["arguments"]["order_id"]: {"user_id": "private-owner"} for i in (0, 1)}))
    (data / "policy.md").write_text("policy", encoding="utf8")
    fingerprints = {k: sorted(v)[0] for k, v in compare.retail_outcomes._fingerprints(data).items()}
    batches = {}
    for index, (name, outcomes) in enumerate((
        ("full53", ("ref", "abort", "pass")),
        ("full61", ("ref", "pass", "fail")),
        ("full72", ("ref", "pass", "pass")),
        ("full74", ("ref", "pass", "abort")),
        ("full76", ("ref", "pass", "fail")),
    ), 1):
        root = paths["runs" if index >= 3 else "history"] / name
        manifest = dict(model="glm-4-flashx-250414", profile="plan-multi", amount_format="cents",
                        dialogue_limit=24, parallel=5, trials=1, service_v2="1", tasks_v3="1",
                        guided_tools="1", flow_v4="1", compose_v5="1", tasks=[1, 2, 0], token_cap=index,
                        source={"private-build": str(index)*64}, data=fingerprints,
                        transport=dict.fromkeys(("glm_chat.py", "glm_case.py", "glm_meter.py", "local_tau.py"), "f"*64))
        if index >= 2:
            manifest.update(state_v6="1")
        if index >= 3:
            manifest.update(sequence_v62="1", v7="1")
        write(root / "manifest.json", manifest)
        rows = [make_trial(root / str(i) / "trial-1", name, i, manifest, outcomes[i]) for i in (2, 1, 0)]
        batches[name] = dict(data_verified=True, **compare.retail_outcomes.summarize(rows))
    candidates = {k: batches.pop(k) for k in ("full74", "full72", "full76")}
    write(paths["reports"] / compare.CURRENT, dict(version=1, batches=candidates))
    write(paths["reports"] / compare.HISTORY, dict(version=1, batches=batches))
    return paths


def test_five_complete_batches_keep_pairwise_masks(paths):
    result = compare.compare(**paths,include_74=True,include_76=True)
    assert len(result["paired"])==10
    assert result["summary"]["full76"]["success"]==1
    assert result["paired"]["full61_vs_full76"]["gains"]==0
    assert result["paired"]["full72_vs_full76"]["loss_ids"]==[2]
    assert all(len(section["paired"])==10 for section in result["groups"].values())


def test_cli_complete_denominators_redaction_and_keyed_pairing(paths):
    argv = [s for k, v in paths.items() for s in ("--" + k, str(v))]
    assert compare.main(argv) == 0
    output = (paths["reports"] / compare.OUTPUT).read_text("utf8")
    assert "private-" not in output and "no longer needed" not in output
    report = json.loads(output)
    assert set(report["summary"]) == {"full53", "full61", "full72"}
    assert len(report["paired"]) == 3 and "full74" not in output
    assert [c["task"] for c in report["cases"]] == [0, 1, 2]
    old = report["summary"]["full53"]
    assert old["planned"] == 3 and old["aborted"] == old["reference_errors"] == 1
    assert old["tokens"] == 30 and old["service_tokens"] == 15
    assert old["success_per_planned"] == 1/3 and old["no_preview"] == 1
    assert report["summary"]["full72"]["matched"] == 3
    assert report["groups"]["zero"]["summary"]["full61"]["no_preview"] == 0
    assert report["groups"]["multi"]["paired"]["full61_vs_full72"]["gain_ids"] == [2]
    paired = report["paired"]["full53_vs_full61"]
    assert paired["gain_ids"] == [1] and paired["loss_ids"] == [2]
    assert paired["p"] == 1 and paired["both_fail"] == 1


def test_four_build_cli_reports_all_pairs_in_every_group(paths):
    argv = [s for k, v in paths.items() for s in ("--" + k, str(v))]
    assert compare.main(argv + ["--include-74"]) == 0
    report = compare.read(paths["reports"] / compare.OUTPUT)
    assert "private-" not in json.dumps(report)
    builds = {"full53", "full61", "full72", "full74"}
    assert set(report["builds"]) == builds
    assert all(builds <= case.keys() for case in report["cases"])
    for block in (report, *report["groups"].values()):
        assert set(block["summary"]) == builds
        assert set(block["paired"]) == {
            "full53_vs_full61", "full53_vs_full72", "full53_vs_full74",
            "full61_vs_full72", "full61_vs_full74", "full72_vs_full74",
        }
        for pair in block["paired"].values():
            assert pair["planned"] == sum(pair[k] for k in ("gains", "losses", "both_pass", "both_fail"))
    current = report["summary"]["full74"]
    assert current["planned"] == 3 and current["reference_errors"] == current["aborted"] == 1
    assert current["matched"] == current["success"] == 1
    assert report["paired"]["full53_vs_full74"]["gain_ids"] == [1]
    assert report["paired"]["full72_vs_full74"]["loss_ids"] == [2]
    assert report["groups"]["multi"]["paired"]["full72_vs_full74"]["losses"] == 1
    assert report["groups"]["zero"]["paired"]["full72_vs_full74"]["both_fail"] == 1


def test_old_audit_remains_usable_and_never_substitutes_for_full74(paths):
    path = paths["reports"] / compare.CURRENT
    audit = compare.read(path)
    audit["batches"].pop("full74")
    write(path, audit)
    assert len(compare.compare(**paths)["summary"]) == 3
    with pytest.raises(ValueError, match="Missing V7 outcome audit"):
        compare.compare(**paths, include_74=True)


@pytest.mark.parametrize("issue", ("v7", "sequence_v62", "state_v6", "transport", "audit"))
def test_full74_must_be_independently_compatible_and_verified(paths, issue):
    path = paths["runs"] / "full74" / "manifest.json"
    manifest = compare.read(path)
    if issue == "audit":
        audit_path = paths["reports"] / compare.CURRENT
        audit = compare.read(audit_path)
        audit["batches"]["full74"] = audit["batches"]["full72"]
        write(audit_path, audit)
    elif issue == "transport":
        manifest["transport"]["glm_case.py"] = "1"*64
    else:
        manifest[issue] = "0"
    write(path, manifest)
    with pytest.raises(ValueError):
        compare.compare(**paths, include_74=True)


@pytest.mark.parametrize("issue", ("transport", "data", "state", "duplicate", "missing", "ledger", "audit"))
def test_incompatible_or_incomplete_inputs_fail_closed(paths, issue):
    root = paths["runs"] / "full72"
    path = root / "manifest.json"
    manifest = compare.read(path)
    if issue == "transport":
        manifest["transport"]["glm_case.py"] = "1"*64
    elif issue == "data":
        (paths["data"] / "policy.md").write_text("changed", encoding="utf8")
    elif issue == "state":
        manifest.pop("v7")
    elif issue == "duplicate":
        manifest["tasks"] = [1, 1, 0]
    elif issue == "missing":
        (root / "0" / "trial-1" / "result.json").unlink()
    elif issue == "ledger":
        with closing(sqlite3.connect(root / "1" / "trial-1" / "retail.sqlite")) as db:
            db.execute("UPDATE retail_events SET order_id = 'other'")
            db.commit()
    else:
        audit_path = paths["reports"] / compare.CURRENT
        data = compare.read(audit_path)
        data["batches"]["full72"]["cases"][0]["db_match"] = False
        write(audit_path, data)
    write(path, manifest)
    with pytest.raises(ValueError):
        compare.compare(**paths)
