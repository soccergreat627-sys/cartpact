"""Offline evidence for passive replies after a persistent handoff."""
from contextlib import closing
import json
import sqlite3

import pytest

from evaluation.harness import semantic_pilot_report as pilot, v10_audit


def _trial(folder, closed=3, fault=""):
    session = dict(client_user_id="client", conv_id="session")
    events, transcript, history = [], [], []
    for n in range(1, closed + 2):
        tx = dict(path="semantic", route="handoff" if n == 1 else "closed", turn=n)
        guard = {} if n == 1 else dict(handoff_id="HO-1", model_calls_skipped=True)
        user, assistant = f"request {n}", f"response {n}"
        history.append(dict(turn=n, user=user, assistant=assistant, response_guard=guard))
        transcript.append(dict(user=user, assistant=assistant, turn_success=True, tools_used=[], tool_traces=[]))
        events.append(dict(**session, turn=n, user_message=user, assistant_message=assistant,
                           response_guard=dict(**guard, tx_audit=tx), agent_success=True,
                           tools_used=[], tool_traces=[], pending_before=[], pending_after=[],
                           prepared_op_ids=[], display_appended=[], display_failed=[], store_events=[]))
    events[0]["store_events"] = [dict(event_id=1, event_type="handoff_requested", op_id="HO-1", order_id="")]

    if fault == "earlier_reply":
        transcript[1]["assistant"] = "different"
    elif fault == "missing_reply":
        transcript.pop(1)
    elif fault == "recent_reply":
        history[-1]["user"] = "different"
    elif fault == "missing_history":
        history = []
    elif fault == "recent_guard":
        history[-1]["response_guard"]["handoff_id"] = "HO-2"
    elif fault == "wrong_handoff":
        events[1]["response_guard"]["handoff_id"] = "HO-2"
    elif fault == "no_handoff":
        events[0]["response_guard"]["tx_audit"]["route"] = "ask"
    elif fault == "reopened":
        events[2]["response_guard"]["tx_audit"]["route"] = "ask"
    elif fault == "tool":
        events[1]["tools_used"] = ["lookup"]
    elif fault == "trace":
        transcript[1]["tool_traces"] = ["lookup"]
    elif fault == "pending":
        events[-1]["pending_after"] = [{"op_id": "OP-1"}]
    elif fault == "alias":
        events[1]["response_guard"]["v7"] = dict(path="semantic", route="ask", turn=2)
    elif fault == "write":
        events[1]["store_events"] = [dict(event_id=2, event_type="order_cancelled", op_id="OP-1", order_id="")]

    (folder / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
    (folder / "dialogue.json").write_text(json.dumps({"turns": transcript}), encoding="utf-8")
    with closing(sqlite3.connect(folder / "retail.sqlite")) as db:
        db.executescript("""
            CREATE TABLE sessions(client_user_id, conv_id, retail_user_id, require_classifier, turn_count);
            CREATE TABLE pending_actions(op_id, kind, display_text, args_json, displayed_turn, status);
            CREATE TABLE confirmation_decisions(turn, op_id, approved, category, source);
            CREATE TABLE conversation_log(client_user_id, conv_id, seq, turn, role, content_json);
            CREATE TABLE retail_dialogue(client_user_id, conv_id, payload_json);
            CREATE TABLE retail_events(client_user_id, conv_id, retail_user_id, event_id, event_type, op_id, order_id);
            INSERT INTO retail_events VALUES ('client','session','owner',1,'handoff_requested','HO-1','');
        """)
        db.execute("INSERT INTO sessions VALUES ('client','session','owner',1,?)", (len(events),))
        db.execute("INSERT INTO retail_dialogue VALUES ('client','session',?)", (json.dumps(history[-2:]),))
        for seq, role in enumerate(("user", "assistant")):
            if fault == "gap" and role == "assistant":
                continue
            content = json.dumps([{"type": "text", "text": events[0][role + "_message"]}])
            db.execute("INSERT INTO conversation_log VALUES ('client','session',?,1,?,?)", (seq, role, content))
        if fault == "vote":
            db.execute("INSERT INTO confirmation_decisions VALUES (2,'OP-1',1,'approve','semantic_consent')")
        elif fault == "wrong_session":
            db.execute("UPDATE retail_events SET conv_id = 'other'")
        elif fault == "active":
            db.execute("INSERT INTO pending_actions (op_id,status) VALUES ('OP-1','displayed')")
        elif fault == "write":
            db.execute("INSERT INTO retail_events VALUES ('client','session','owner',2,'order_cancelled','OP-1','')")
        db.commit()


@pytest.mark.parametrize("closed", [0, 1, 2, 3])
def test_closed_suffix_has_two_independent_transcripts(tmp_path, closed):
    _trial(tmp_path, closed)
    counts = pilot.audit_consent(v10_audit, tmp_path, None, 0)
    assert counts["verified_writes"] == counts["decisions"] == 0
    assert counts.get("closed_turns_verified_in_retail_dialogue", 0) == min(2, closed)
    assert counts.get("closed_turns_verified_in_dialogue", 0) == max(0, closed - 2)


@pytest.mark.parametrize("fault", [
    "earlier_reply", "missing_reply", "recent_reply", "missing_history", "recent_guard", "wrong_handoff",
    "no_handoff", "reopened", "tool", "trace", "pending", "alias", "write", "vote", "gap", "wrong_session", "active",
])
def test_closed_suffix_rejects_incomplete_or_inconsistent_evidence(tmp_path, fault):
    _trial(tmp_path, fault=fault)
    with pytest.raises(pilot.PilotError):
        pilot.audit_consent(v10_audit, tmp_path, None, 0)
