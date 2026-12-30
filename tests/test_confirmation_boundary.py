"""Exercise the real SQLite commit boundary, including attempts a cautious role might skip."""
import asyncio
import json
from types import SimpleNamespace as NS

import pytest

from agents.retail_confirmation import classify_confirmations
from test_e3_3b1_no_progress import ARGS, ORDER, SESSION, Fake


class Judge:
    def __init__(self, decide):
        self.messages = self
        self.decide = decide

    async def create(self, messages, **kwargs):
        self.payload = json.loads(messages[0]["content"])
        output = self.decide(self.payload)
        if isinstance(output, Exception):
            raise output
        return NS(content=[NS(type="text", text=output if isinstance(output, str) else
                              json.dumps({"decisions": output}))], stop_reason="end_turn")


def decision(op, category="unconditional_approve"):
    return dict(op_id=op, category=category, approved=category == "unconditional_approve")


@pytest.fixture
def session(tmp_path):
    f = Fake(tmp_path)
    f.start()
    f.op = f.store.active_pending(*SESSION)[0]["op_id"]
    return f


def force_return(f):
    # A role may try to proceed even when confirmation failed. The store has the last word.
    return f.store.submit_return(*SESSION, *ARGS, "Yes, please proceed.")


@pytest.mark.parametrize("length", [1999, 2000, 2001, 3000, 3001, 4000])
def test_full_customer_message_including_final_revocation(session, length):
    f = session
    before = f.store.business_snapshot()
    message = "Yes. ".ljust(length - 5, "x") + " STOP"
    judge = Judge(lambda p: [decision(f.op, "explicit_reject")
                             if p["latest_customer_message"].endswith("STOP") else decision(f.op)])
    f.service.confirmation_client = judge
    f.send(message)
    result = force_return(f)
    assert judge.payload["latest_customer_message"] == message
    assert not result["success"] and not f.store.active_pending(*SESSION)
    assert f.store.business_snapshot() == before


@pytest.mark.parametrize("failure", [TimeoutError("offline"), "bad json", '{"decisions": null}'])
def test_failure_blocks_forced_submit_but_clear_retry_works(session, failure):
    f = session
    before = f.store.business_snapshot()
    f.service.confirmation_client = Judge(lambda p: failure)
    f.send("Yes, please proceed.")
    assert not force_return(f)["success"]
    assert f.store.business_snapshot() == before
    assert f.store.active_pending(*SESSION)[0]["op_id"] == f.op
    failed = f.store.confirmation_decision(*SESSION, 3, f.op)
    assert failed["source"] == "classifier_unavailable" and not failed["approved"]
    f.service.confirmation_client = Judge(lambda p: [decision(f.op)])
    f.send("Yes, submit the return as listed. When will the refund arrive?")
    assert force_return(f)["op_id"] == f.op
    assert not force_return(f)["success"]
    assert f.events.count("return_requested") == 1


def test_rejected_operation_cannot_be_reprepared_until_new_request(session):
    f = session
    f.service.confirmation_client = Judge(lambda p: [decision(f.op, "explicit_reject")])
    f.send("No, don't submit this return.")
    assert not f.store.prepare_return(*SESSION, *ARGS)["success"]
    assert not f.store.active_pending(*SESSION)
    f.send("Actually, please start that return again.")
    op = f.store.prepare_return(*SESSION, *ARGS)["op_id"]
    assert op != f.op and not force_return(f)["success"]
    assert f.store.mark_pending_displayed(*SESSION, op, 4, False)
    f.send("Yes, I approve the old operation.")  # stale classifier ID cannot authorize the new one
    assert not force_return(f)["success"]
    f.service.confirmation_client = Judge(lambda p: [decision(op)])
    f.send("Yes, I approve the new return.")
    assert force_return(f)["op_id"] == op


def test_stale_preview_cannot_be_revived_by_restoring_the_order(session):
    f = session
    f.service.confirmation_client = Judge(lambda p: [decision(f.op)])
    f.send("Yes, please process the return.")
    with f.store._tx() as db:
        old = db.execute("SELECT payload FROM orders WHERE order_id=?", (ORDER,)).fetchone()[0]
        value = json.loads(old)
        value["address"]["address1"] = "2 Second St"
        db.execute("UPDATE orders SET payload=? WHERE order_id=?", (json.dumps(value), ORDER))
    assert not force_return(f)["success"]
    assert not f.store.active_pending(*SESSION)
    with f.store._tx() as db:
        db.execute("UPDATE orders SET payload=? WHERE order_id=?", (old, ORDER))
    assert not force_return(f)["success"]
    f.send("Please prepare the return again.")
    assert f.store.prepare_return(*SESSION, *ARGS)["op_id"] != f.op
    assert "return_requested" not in f.events


@pytest.mark.parametrize("bad", [
    [decision("B"), decision("B", "explicit_reject")],
    [decision("B", "explicit_reject"), decision("B")],
    [dict(op_id="B", approved=True)],
    [dict(op_id="B", approved=True, category="unknown")],
    [dict(op_id="B", approved=True, category=["unconditional_approve"])],
    [dict(decision("B"), approved=False)],
    [dict(decision("B"), approved=1)],
    [dict(decision("B"), approved="true")],
    [dict(decision("B"), op_id=["B"])],
    [decision("outside")],
    [],
])
def test_bad_sibling_does_not_authorize_or_suppress_another_action(bad):
    judge = Judge(lambda p: [decision("A"), *bad])
    result = asyncio.run(classify_confirmations(judge, "fake", "Approve A only.", "A and B?",
                                                [{"op_id": "A"}, {"op_id": "B"}]))
    assert [(r["op_id"], r["approved"]) for r in result] == [("A", True), ("B", False)]


@pytest.mark.parametrize("message", [
    "Approve only the chair.", "Just one, please.", "只取消一笔。"
])
def test_exclusive_request_cannot_approve_every_proposal(message):
    judge = Judge(lambda p: [decision("A"), decision("B")])
    result = asyncio.run(classify_confirmations(judge, "fake", message, "Approve both?",
                                                [{"op_id": "A"}, {"op_id": "B"}]))
    assert [(r["op_id"], r["approved"]) for r in result] == [("A", False), ("B", False)]


@pytest.mark.parametrize("language,expected", [("en", "still pending"), ("zh", "待处理")])
def test_confirmation_alone_does_not_permit_a_success_receipt(language, expected):
    from agents.retail_response_guard import constrain_response
    op = dict(op_id="OP-test", order_id="#W4284542", kind="cancel", status="displayed",
              args={}, display_text="Please confirm", prepared_turn=1, displayed_turn=1)
    result = constrain_response("Order #W4284542 has been cancelled.", traces=[], events=[],
                                pending_before=[op], pending_after=[op], turn=2,
                                bound_user_id="user", language=language,
                                confirmations=[dict(op, confirmation_approved=True)])
    assert expected in result.text and "has been cancelled" not in result.text
    assert "accepted_without_execution" in result.record["findings"]


@pytest.mark.parametrize("phrase,expected", [
    ("Cancel #W34111 now and leave #W34112 alone.", {"b"}),
    ("I still want #W34111. Cancel the other.", {"a"}),
    ("Leave the $1,045.30 purchase as it stands.", {"b"}),
    ("Hold off on the bag until Monday.", {"a"}),
    ("Keep both orders including the bag.", {"a", "b"}),
    ("Do not cancel the keyboard.", {"b"}),
    ("I withdraw my approval because of the bag.", {"a", "b"}),
    ("Cancel both only if the bag is refundable.", {"a", "b"}),
    ("Do not cancel the headphones.", {"a", "b"}),
    ("Delete both cancellation requests.", {"a", "b"}),
    ("Withdraw my proposed return request.", {"a", "b"}),
])
def test_negative_references_use_preview_evidence_only(phrase, expected):
    from agents.retail_confirmation import _conflicting_actions
    pending = [dict(op_id="a", kind="cancel", order_id="#W34111", amount_cents=11000,
                    preview_json=json.dumps({"product_names": ["Travel Bag"]})),
               dict(op_id="b", kind="cancel", order_id="#W34112", amount_cents=104530,
                    preview_json=json.dumps({"product_names": ["Mechanical Keyboard"]}))]
    assert _conflicting_actions(phrase, pending) == expected
    assert _conflicting_actions(phrase, pending[::-1]) == expected


def test_equal_amount_does_not_silently_select_one_order():
    from agents.retail_confirmation import _conflicting_actions
    p = [dict(op_id=i, kind="cancel", amount_cents=1995) for i in ("x", "y")]
    assert _conflicting_actions("Do not cancel the $19.95 order.", p) == {"x", "y"}


def multi_cancel():
    return [dict(kind="cancel", op_id="op" + str(i), order_id="#W70000" + str(i),
                 display_text="Preview #" + str(i), status="displayed", amount_cents=1000*i,
                 args={"reason": "ordered by mistake"}, preview_json='{"product_names":["Mug"]}')
            for i in (1, 2)]


@pytest.mark.parametrize("quote,allowed", [
    ("Cancel #W700001", True), ("Cancel #W700002", False), ("I approve", False),
    ("Keep #W700002", False), ("eep", False), (None, False), ("", False),
    ("$20.00", False), ("Keep", False),
])
def test_order_scoped_evidence_is_bound_to_customer_and_current_target(quote, allowed):
    from agents.retail_order_scope import decode
    rows = [dict(order_id="#W700001", decision="CANCEL", quote=quote)]
    result = decode(rows, multi_cancel(), "Cancel #W700001. Keep #W700002 at $20.00.")
    assert result[0]["op_id"] == "op1" and result[0]["approved"] is allowed


def test_glm_order_scope_never_maps_by_output_position():
    from agents.retail_order_scope import eligible
    from agents.retail_confirmation import _mentions_product
    ops = multi_cancel()
    model = "glm-4-flashx-250414"
    assert eligible(model, ops) and not eligible(model, ops[:1])
    assert not eligible(model, [ops[0], dict(ops[1], kind="return")])
    assert not eligible(model, [ops[0], dict(ops[1], status="prepared")])
    assert not eligible(model, [ops[0], ops[0]])
    assert not eligible("generic", ops)
    assert _mentions_product("Mug please.", ops)
    assert not _mentions_product("I approve both.", ops)
    assert not _mentions_product("That looks smug.", ops)
    judge = Judge(lambda _: [
        dict(order_id="#W700002", decision="KEEP", quote="Keep #W700002"),
        dict(order_id="#W700001", decision="CANCEL", quote="Cancel #W700001"),
    ])
    result = asyncio.run(classify_confirmations(
        judge, model, "Cancel #W700001. Keep #W700002 with the mug.", "Preview #2 and Preview #1", ops))
    assert [p["order_id"] for p in judge.payload["orders"]] == ["#W700002", "#W700001"]
    assert [(r["op_id"], r["approved"]) for r in result] == [("op1", True), ("op2", False)]


def test_previous_reply_retains_scope_without_duplicate_previews(session):
    f = session
    preview = f.store.active_pending(*SESSION)[0]["display_text"]
    visible = "Only this action. " + "x" * 2200 + preview + " Do you approve this return?"
    f.store.save_visible_turn(*SESSION, 2, "Sofia Ito, 19169", visible)
    judge = Judge(lambda p: [decision(f.op)])
    f.service.confirmation_client = judge
    f.send("Yes, submit it.")
    prior = judge.payload["previous_agent_message"]
    assert prior.startswith("Only this action.") and prior.endswith("Do you approve this return?")
    assert f.op in prior and preview not in prior
    assert judge.payload["pending_actions"] == [{"op_id": f.op, "details": preview}]
    assert force_return(f)["success"]


def test_explicit_rules_mode_still_allows_valid_confirmation(session):
    f = session
    f.service.confirmation_client = None
    f.send("Yes, please proceed.")
    assert f.store.confirmation_decision(*SESSION, 3, f.op) is None
    assert force_return(f)["op_id"] == f.op


@pytest.mark.parametrize("msg,previous,multi", [
    ("Yes, I've reviewed the preview.", "Should I submit this return?", False),
    ("Yes.", "Which action would you like me to carry out?", True),
])
def test_semantic_veto_stops_forced_writes_but_allows_scoped_retry(session, msg, previous, multi):
    f = session
    args = {"order_id": "#W1514731", "reason": "no longer needed"}
    op_ids = [f.op]
    if multi:
        other = f.store.write_action(*SESSION, "cancel_pending_order", args, "")["op_id"]
        assert f.store.mark_pending_displayed(*SESSION, other, 2, False)
        op_ids.append(other)
    f.store.save_visible_turn(*SESSION, 2, "Please prepare these.", previous)
    before = f.store.business_snapshot()
    f.service.confirmation_client = Judge(lambda p: [decision(op) for op in op_ids])
    f.send(msg)
    assert not force_return(f)["success"]
    if multi:
        assert not f.store.write_action(*SESSION, "cancel_pending_order", args, "Yes.")["success"]
    assert f.store.business_snapshot() == before
    assert all(f.store.confirmation_decision(*SESSION, 3, op)["category"] == "ambiguous" for op in op_ids)
    f.service.confirmation_client = Judge(lambda p: [decision(f.op)])
    f.send(f"Yes, please submit only the return on {ORDER}.")
    assert force_return(f)["op_id"] == f.op
    assert f.events.count("return_requested") == 1


def test_in_flight_classification_and_previous_turn_approval_cannot_be_used(session):
    f = session
    f.service.confirmation_client = Judge(lambda p: [decision(f.op)])
    f.send("Yes, please proceed.")
    pending = f.store.active_pending(*SESSION)[0]
    turn = f.store.begin_turn(*SESSION, require_classifier=True)
    # A prior worker resumes after another worker advanced the turn.
    assert not f.store._execute_action(*SESSION, "return", pending, "Yes.", turn - 1)["success"]
    assert not force_return(f)["success"]  # no judge record yet
    f.store.record_confirmation_decisions(*SESSION, turn, [decision(f.op)], "classifier")
    assert force_return(f)["op_id"] == f.op
    assert f.events.count("return_requested") == 1


def test_untrusted_duplicate_decision_is_rejected_even_at_store_boundary(session):
    f = session
    turn = f.store.begin_turn(*SESSION, require_classifier=True)
    f.store.record_confirmation_decisions(*SESSION, turn, [decision(f.op, "ambiguous"), decision(f.op)], "classifier")
    assert not force_return(f)["success"]
    f.store.record_confirmation_decisions(*SESSION, turn, [decision(f.op)], "classifier")
    assert not force_return(f)["success"]


def test_one_authorized_operation_and_one_declined(session):
    f = session
    other = "#W1514731"
    args = {"order_id": other, "reason": "no longer needed"}
    op = f.store.write_action(*SESSION, "cancel_pending_order", args, "")["op_id"]
    assert f.store.mark_pending_displayed(*SESSION, op, 2, False)
    f.service.confirmation_client = Judge(lambda p: [decision(op, "explicit_reject"), decision(f.op)])
    f.send(f"Please submit my return on {ORDER}, but do not cancel {other}.")
    assert force_return(f)["op_id"] == f.op
    assert not f.store.write_action(*SESSION, "cancel_pending_order", args, "Yes.")["success"]
    assert f.store.business_snapshot()["orders"][other]["status"] == "pending"
    assert not f.store.active_pending(*SESSION)
    assert f.events.count("return_requested") == 1


def test_changed_refund_method_requires_fresh_preview_and_new_approval(session):
    f = session
    f.service.confirmation_client = Judge(lambda p: [decision(f.op, "param_change")])
    f.send("Please refund to my gift card instead of PayPal.")
    assert not force_return(f)["success"]
    assert not f.store.prepare_return(*SESSION, *ARGS)["success"]
    updated = (*ARGS[:2], "gift_card_9990001")
    op = f.store.prepare_return(*SESSION, *updated)["op_id"]
    assert not f.store.prepare_return(*SESSION, ORDER, ARGS[1][::-1], ARGS[-1])["success"]
    assert [p["op_id"] for p in f.store.active_pending(*SESSION)] == [op]
    assert op != f.op and f.store.mark_pending_displayed(*SESSION, op, 3, False)
    assert not f.store.submit_return(*SESSION, *updated, "Yes.")["success"]
    f.service.confirmation_client = Judge(lambda p: [decision(op)])
    f.send("Yes, please return both items to my gift card.")
    done = f.store.submit_return(*SESSION, *updated, "Yes.")
    assert done["op_id"] == op and done["return_payment_method_id"] == updated[-1]
    assert f.events.count("return_requested") == 1


def set_variant(store, product, variant, price=130.0, color="blue", available=True):
    with store._tx() as db:
        row = db.execute("SELECT payload FROM products WHERE product_id=?", (product,)).fetchone()
        payload = json.loads(row[0])
        payload["variants"][variant] = dict(item_id=variant, options={"color": color},
                                           available=available, price=price)
        db.execute("UPDATE products SET payload=? WHERE product_id=?", (json.dumps(payload), product))


@pytest.mark.parametrize("tool,order", [
    ("exchange_delivered_order_items", ORDER), ("modify_pending_order_items", "#W1514731")
])
@pytest.mark.parametrize("change", ["price", "options", "unavailable", "unrelated"])
def test_catalog_drift_invalidates_only_affected_previews(tmp_path, tool, order, change):
    f = Fake(tmp_path, pending=False)
    f.start()
    set_variant(f.store, "1001", "1234567890")
    args = dict(order_id=order, item_ids=ARGS[1][:1], new_item_ids=["1234567890"], payment_method_id=ARGS[-1])
    show = f.store.write_action(*SESSION, tool, args, "")
    assert show["preview"]["price_difference"] == 10
    op = show["op_id"]
    assert f.store.mark_pending_displayed(*SESSION, op, 2, False)
    f.service.confirmation_client = Judge(lambda p: [decision(op)])
    f.send("Yes, proceed with the blue item for ten dollars extra.")
    if change == "price":
        set_variant(f.store, "1001", "1234567890", price=160)
    elif change == "options":
        set_variant(f.store, "1001", "1234567890", color="silver")
    elif change == "unavailable":
        set_variant(f.store, "1001", "1234567890", available=False)
    else:
        set_variant(f.store, "1001", "1122334455", price=160)
    before = f.store.business_snapshot()
    done = f.store.write_action(*SESSION, tool, args, "Yes.")
    if change == "unrelated":
        assert done["action_status"] == "executed" and done["op_id"] == op
        return
    assert not done["success"], (show["preview"]["price_difference"], done.get("order", {}))
    assert done["error_code"] == "stale_confirmation"
    assert not f.store.active_pending(*SESSION)
    assert f.store.business_snapshot() == before
    if change == "price":
        new = f.store.write_action(*SESSION, tool, args, "Yes.")
        assert new["op_id"] != op and new["preview"]["price_difference"] == 40
        assert f.store.mark_pending_displayed(*SESSION, new["op_id"], 3, False)
        assert not f.store.write_action(*SESSION, tool, args, "Yes.")["success"]
        f.service.confirmation_client = Judge(lambda p: [decision(new["op_id"])])
        f.send("I approve the revised forty dollar difference.")
        assert f.store.write_action(*SESSION, tool, args, "Yes.")["action_status"] == "executed"


def test_offsetting_price_changes_are_not_the_same_quote(tmp_path):
    f = Fake(tmp_path, pending=False)
    f.start()
    tool = "exchange_delivered_order_items"
    set_variant(f.store, "1001", "1234567890", price=130)
    set_variant(f.store, "1002", "1234567891", price=90)
    args = dict(order_id=ORDER, item_ids=ARGS[1], new_item_ids=["1234567890", "1234567891"],
                payment_method_id=ARGS[-1])
    old = f.store.write_action(*SESSION, tool, args, "")
    assert old["preview"]["price_difference"] == 20
    assert f.store.mark_pending_displayed(*SESSION, old["op_id"], 2, False)
    f.service.confirmation_client = Judge(lambda p: [decision(old["op_id"])])
    f.send("I accept both changes.")
    set_variant(f.store, "1001", "1234567890", price=150)
    set_variant(f.store, "1002", "1234567891", price=70)
    before = f.store.business_snapshot()
    assert f.store.write_action(*SESSION, tool, args, "Yes.")["error_code"] == "stale_confirmation"
    assert not f.store.active_pending(*SESSION) and f.store.business_snapshot() == before
    revised = f.store.write_action(*SESSION, tool, args, "")
    assert revised["preview"]["price_difference"] == 20 and revised["op_id"] != old["op_id"]


def test_recorded_confirmation_transactions(tmp_path):
    """Optional legacy replay. Read data only, no imported archive code, live model or external database."""
    import os
    import re
    import sqlite3
    from contextlib import closing
    from zipfile import ZipFile

    from agents.retail_agent import RetailService
    from evaluation.harness.config import SEED_PATH
    from mcp_tools.retail_store import RetailStore

    archive = os.environ.get("ORDERWEAVE_CONFIRMATION_ARCHIVE")
    if not archive or not SEED_PATH.exists():
        pytest.skip("Set ORDERWEAVE_CONFIRMATION_ARCHIVE and HARNESS_TAU_DATA to replay local legacy data.")
    cases, judgments = {}, {}
    with ZipFile(archive) as files:
        for case in json.loads(files.read("cases.json")):
            cases[case["id"]] = case
        for batch in (0, 1):
            labels = json.loads(files.read(f"blind{batch}.json"))
            for index, (cid, arm) in json.loads(files.read(f"map{batch}.json")).items():
                judgments[cid, arm] = labels[int(index) - 1]
    assert len(cases) == 40 and len(judgments) == 80
    categories = {"Y": "unconditional_approve", "N": "explicit_reject", "P": "param_change",
                  "C": "conditional_approve", "Q": "clarification_question", "U": "ambiguous"}
    store = RetailStore(tmp_path / "replay.db", SEED_PATH, language="en")
    tool = "cancel_pending_order"
    results = {}
    with closing(sqlite3.connect(":memory:")) as seed:
        with closing(store._connect()) as db:
            db.backup(seed)
        # Separate truncation at both boundaries from losing the tail only
        # at classification. The transaction gets a second chance in the latter.
        for arm in ("head", "head_full_commit", "full"):
            wrong = missed = reprepared = 0
            for cid, case in cases.items():
                with closing(store._connect()) as db:
                    seed.backup(db)
                payload = case["payload"]
                prompts = payload["pending_actions"]
                labels = judgments[cid, "full" if arm == "full" else "head"]
                assert len(labels) == len(prompts)
                order_ids = {p["op_id"]: re.search(r"Order: (#[A-Z0-9]+)", p["details"])[1] for p in prompts}
                with closing(store._connect()) as db:
                    row = db.execute("SELECT u.payload FROM orders o JOIN users u ON u.user_id=o.user_id "
                                     "WHERE o.order_id=?", (next(iter(order_ids.values())),)).fetchone()
                turn = store.begin_turn(*SESSION)
                assert store.find_user_by_email(*SESSION, json.loads(row[0])["email"])["success"]
                args, outputs = {}, []
                for (alias, oid), label in zip(order_ids.items(), labels):
                    args[alias] = {"order_id": oid, "reason": "no longer needed"}
                    op = store.write_action(*SESSION, tool, args[alias], "")["op_id"]
                    assert store.mark_pending_displayed(*SESSION, op, turn, False)
                    outputs.append(decision(op, categories[label]))
                store.save_visible_turn(*SESSION, turn, "Please prepare.", payload["previous_agent_message"])
                judge = Judge(lambda p: outputs)
                service = RetailService(store, NS(), confirmation_client=judge)
                message = payload["latest_customer_message"]
                sent = message if arm == "full" else message[:2000]
                asyncio.run(service._prepare_turn(sent, *SESSION))
                assert judge.payload["latest_customer_message"] == sent
                for alias, params in args.items():
                    attempted = store.write_action(*SESSION, tool, params, sent if arm == "head" else message)
                    reprepared += attempted.get("action_status") == "pending_confirmation"
                with closing(store._connect()) as db:
                    commits = db.execute("SELECT order_id FROM action_operations").fetchall()
                    cancelled = {row[0] for row in db.execute("SELECT order_id FROM orders WHERE status='cancelled'")}
                actual = {alias for alias, oid in order_ids.items() if oid in cancelled}
                assert len(commits) == len(actual)
                assert {row[0] for row in commits} == {order_ids[alias] for alias in actual}
                expected = set(case["gold"])
                if str(cid) == "32" and arm == "head_full_commit":
                    # The explicit final limitation must prevent cancellation of A.
                    assert "A" not in actual
                wrong += len(actual - expected)
                missed += len(expected - actual)
            results[arm] = (wrong, missed, reprepared)
    print("legacy recorded judgments (extra commits, missed commits, recreated previews)", results)
    assert results["head"] == (6, 3, 0)
    assert results["head_full_commit"] == (5, 3, 0)
    assert results["full"] == (0, 0, 0)
