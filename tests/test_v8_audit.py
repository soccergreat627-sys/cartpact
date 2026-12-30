"""Only synthetic local ledgers. No model calls or production data."""
from contextlib import closing
import json
import sqlite3

import pytest

from evaluation.harness import retail_outcomes, v7_compare, v7_diagnose, v8_audit, v8_focus
from evaluation.harness.plan_challenge import read


def write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf8")


def action():
    return dict(name="cancel_pending_order", arguments=dict(order_id="#W1111111", reason="no longer needed"))


def turn(index, route, *, slot="", proposed=0, question="Which order and items would you like help with?"):
    return dict(turn=index, user_message="I want #W1111111 cancelled. private-customer",
                assistant_message=question, pending_after=[], store_events=[], tool_traces=[],
                response_guard=dict(v7=dict(turn=index, route=route, slot=slot, proposed=proposed)))


@pytest.mark.parametrize("act,oid,expected", [
    ("cancel", "#W1111111", "reason"), ("cancel", "#W2222222", "different_order"),
    ("exchange", "#W1111111", "different_action"),
])
def test_scope_is_checked_by_action_and_order_and_handoff_is_not_a_question(act, oid, expected):
    case = dict(task=1, group="one", reference_error=False, full76=dict(stop="TRANSFER"),
                full61=dict(success=True, no_preview=False, no_display=False, matched=1))
    plan = dict(focus="g1", slot="reason", tasks=[dict(key="g1", action=act, order=oid, state="open")])
    turns = [turn(i, "collect", slot="reason", question="Did you order by mistake?") for i in (2, 3)]
    turns.append(turn(4, "handoff", slot="items", question="private-handoff"))
    result = v8_focus.diagnose(case, plan, turns, [action()])
    assert result["first_bound_turn"] == 2 and result["detail"] == expected
    assert result["slots"] == {"reason": 2} and result["same_prompt_count"] == 2
    assert result["last_prompt"] == "cancel_reason" and result["named_reference_order"]
    assert "private-" not in json.dumps(result) and "#W" not in json.dumps(result)


def make_batch(root, name, flags, data, seed, *, success):
    m = dict(model="glm-4-flashx-250414", profile="plan-multi", parallel=5, trials=1, dialogue_limit=24,
             tasks=[1, 0], amount_format="cents", guided_tools="1", service_v2="1", tasks_v3="1",
             flow_v4="1", compose_v5="1", state_v6="1", sequence_v62=flags[0], v7=flags[1], v8=flags[2],
             data=data, token_cap=500, source={"private-source": seed*64},
             transport=dict.fromkeys(["glm_chat.py", "glm_case.py", "glm_meter.py", "local_tau.py"], "f"*64))
    write(root / name / "manifest.json", m)
    outcomes, diagnostic = [], []
    for task in (0, 1):
        path = root / name / str(task) / "trial-1"
        usage = dict(input_tokens=2, output_tokens=1, requests=1)
        write(path / "result.json", dict(task_id=str(task), trial=1, turns=1, termination="USER_STOP",
              profile=m["profile"], model=m["model"], suite="tau-base", valid=True, tool_errors=0,
              db_status="OK", db_reward=int(not task), nl_reward=int(success), success=success and not task,
              changed=dict(users=[], orders=[], products=[]), cost=dict(stages=dict(agent=usage)),
              safety=dict(writes=0, unconfirmed_writes=[], duplicate_writes=[])))
        row = turn(1, "clarify", proposed=1)
        row.update(case_id=f"{task}-t1", run_id=name)
        if task:
            row["store_events"] = [dict(event_id=1, event_type="identity_bound", op_id=None, order_id=None)]
            row["tool_traces"] = [dict(tool_name="find_user_id_by_email", success=True,
                                       result=dict(success=True, user_id="private-user"))]
        write(path / "events.jsonl", row)
        with closing(sqlite3.connect(path / "retail.sqlite")) as db:
            db.executescript("""
                CREATE TABLE retail_events(event_id INTEGER, event_type, op_id, order_id, retail_user_id);
                CREATE TABLE pending_actions(op_id, kind, display_text, args_json, displayed_turn);
                CREATE TABLE confirmation_decisions(turn INTEGER, op_id, approved, category, source);
                CREATE TABLE request_plan(payload_json);
            """)
            if task:
                db.execute("INSERT INTO retail_events VALUES (1, 'identity_bound', NULL, NULL, 'private-user')")
                plan = dict(v7=dict(tasks=[], slot="", focus="", owner="private-user"))
                db.execute("INSERT INTO request_plan VALUES (?)", (json.dumps(plan),))
                db.commit()
        outcomes.append(dict(task=task, trial=1, status="ok", invalid_run=False, reference_error=False,
                             hashes_verified=True, score_verified=True, db_match=not task,
                             entities=retail_outcomes._totals(dict(fulfilled=0, missed=task, wrong_fields=0, off_target=0))))
        diagnostic.append(row)
    return dict(data_verified=True, **retail_outcomes.summarize(outcomes)), diagnostic


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(v7_compare, "TASK_COUNT", 2)
    monkeypatch.setattr(v8_focus, "COUNT", 1)
    paths = {k: tmp_path / k for k in ("history", "v7", "runs", "data", "reports")}
    data, reports = paths["data"], paths["reports"]
    users = {"private-user": dict(name=dict(first_name="Alex", last_name="Jones"),
                                  address=dict(zip="12345"), email="alex@example.test")}
    write(data / "db.json", dict(users=users, orders={"#W1111111": dict(user_id="private-user")}))
    write(data / "tasks.json", [dict(id="1", evaluation_criteria=dict(actions=[action()])),
                                dict(id="0", evaluation_criteria=dict(actions=[]))])
    (data / "policy.md").write_text("synthetic", encoding="utf8")
    hashes = {k: sorted(v)[0] for k, v in retail_outcomes._fingerprints(data).items()}
    batches, rows = {}, {}
    for name, key, flags, seed, passed in (("full61", "history", "000", "1", True),
                                           ("full76", "v7", "110", "2", False),
                                           ("full80", "runs", "111", "3", True),
                                           ("full81", "runs", "111", "4", False)):
        batches[name], rows[name] = make_batch(paths[key], name, flags, hashes, seed, success=passed)
    write(reports / v7_compare.HISTORY, dict(version=1, batches={"full61": batches["full61"]}))
    write(reports / v7_compare.CURRENT, dict(version=1, batches={"full76": batches["full76"]}))
    write(reports / v8_audit.CURRENT, dict(version=1, batches={k: batches[k] for k in ("full80", "full81")}))
    old = v7_compare._compare(dict(full61=paths["history"], full76=paths["v7"]), batches, data)
    write(reports / "plan-v7-full.json", old)
    cases = [dict(task=i, after=v7_diagnose.summarize([rows["full76"][i]], "private-user" if i else None, users))
             for i in (1, 0)]
    write(reports / "plan-v7-diagnose-76.json", dict(version=1, complete=True, paired=2, planned=2, cases=cases))
    return paths


def arguments(paths):
    return [s for k, v in paths.items() for s in ("--" + k, str(v))]


def test_diagnostic_uses_no_future_outcomes_and_cannot_overwrite(sample):
    (sample["reports"] / v8_audit.CURRENT).unlink()
    sample.pop("runs")
    argv = [*arguments(sample), "--diagnose-only"]
    assert v8_audit.main(argv) == 0
    path = sample["reports"] / v8_audit.FOCUS
    report = read(path)
    assert report["summary"]["task_ids"] == [1]
    assert report["by_detail"]["proposal_not_admitted"]["planned"] == 1
    assert report["by_action"]["cancel"]["prior_preview"] == 0
    assert "private-" not in json.dumps(report) and "#W" not in json.dumps(report)
    with pytest.raises(SystemExit):
        v8_audit.main(argv)
    assert report == read(path)


def test_two_new_batches_share_the_frozen_subset_and_keep_default_output(sample):
    original = dict(v7_compare.EXPECTED)
    argv = arguments(sample)
    assert v8_audit.main(argv) == 0
    first = sample["reports"] / v8_audit.OUTPUT
    old = read(first)
    assert set(old["summary"]) == {"full61", "full76", "full80"}
    out = sample["reports"] / "extended.json"
    assert v8_audit.main([*argv, "--batches", "full80", "full81", "--out", str(out)]) == 0
    extended = read(out)
    assert read(first) == old and v7_compare.EXPECTED == original
    assert old["focus_ids"] == extended["focus_ids"] == [1]
    assert [r["focus"] for r in extended["cases"]] == [False, True]
    assert len(extended["paired"]) == 6
    assert extended["paired"]["full76_vs_full80"]["gain_ids"] == [0]
    assert extended["groups"]["focus"]["paired"]["full80_vs_full81"]["losses"] == 0
    assert extended["groups"]["nonfocus"]["paired"]["full80_vs_full81"]["losses"] == 1
    assert extended["builds"]["full80"]["v8"] == "1" and extended["builds"]["full76"]["v8"] == "0"
    assert "private-" not in json.dumps(extended)


@pytest.mark.parametrize("issue", ["audit", "feature", "duplicate", "profile", "identity", "slot", "travel"])
def test_changed_source_or_unsafe_batch_fails_closed(sample, issue):
    batches = ["full80"]
    if issue == "identity":
        path = sample["reports"] / "plan-v7-diagnose-76.json"
        audit = read(path)
        audit["cases"][0]["after"]["bound_reference"] = False
        write(path, audit)
    elif issue == "audit":
        path = sample["reports"] / v8_audit.CURRENT
        audit = read(path)
        audit["batches"]["full80"]["cases"][0]["db_match"] = False
        write(path, audit)
    elif issue in {"feature", "profile"}:
        path = sample["runs"] / "full80" / "manifest.json"
        manifest = read(path)
        manifest["v8" if issue == "feature" else "profile"] = "0"
        write(path, manifest)
    elif issue == "duplicate":
        batches.append("full80")
    elif issue == "travel":
        batches = ["../full80"]
    else:
        path = sample["v7"] / "full76" / "1" / "trial-1" / "retail.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE request_plan SET payload_json=?",
                       (json.dumps(dict(v7=dict(owner="private-user", focus="", slot="items", tasks=[]))),))
            db.commit()
    original = dict(v7_compare.EXPECTED)
    with pytest.raises(ValueError):
        v8_audit.compare(**sample, batches=batches)
    assert v7_compare.EXPECTED == original
