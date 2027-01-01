"""Multi-turn tests against the real worklist, receipt log and isolated retail store."""
import pytest

from agents.semantic_grounding import slot_answer, verified_destination
from agents.semantic_plan import Proposal, Turn
from agents.semantic_queue import InvalidProposal, Worklist
from test_semantic_controller import Desk, cancel, desk
from test_v7_controller import A, B, C, EMAIL, FOREIGN, OWNER, SESSION, YES, seed, shop


def move(key, quote, **address):
    return dict(action="modify_address", order=key, quote=quote, address=address)


def test_choose_one_conflict_after_restart_preserves_other_orders(desk):
    msg = f"{EMAIL} cancel {A} by mistake, ship {A} to Boston and cancel {B}"
    desk.turn(msg, dict(tasks=[cancel(A, "cancel"), move(A, "ship", city="Boston"), cancel(B, "cancel")]))
    # B is independent and lacks a reason. Leave only the conflicting order to decide.
    out = desk.turn("withdraw the second cancellation", dict(tasks=[], drop=["T3"]))
    assert out.response_guard["tx_audit"]["route"] == "conflict"
    other = Desk(desk.store)
    text = f"Keep the address change for {A} to 4 Hill Road, Boston, MA, 02110, USA."
    addr = dict(address1="4 Hill Road", city="Boston", state="MA", zip="02110", country="USA")
    out = other.turn(text, dict(tasks=[move(A.lower().strip("#"), "@1", **addr)]))
    assert out.response_guard["tx_audit"]["resolved_conflict"] == ["T1"]
    assert other.preview(out)["kind"] == "modify_address"
    assert [t.state for t in other.plan().tasks] == ["withdrawn", "waiting", "withdrawn"]
    assert not other.receipts()


@pytest.mark.parametrize("message", ["Keep both the cancellation and address change", "Do not keep the address change",
                                     "Only keep the address change if possible", f"Keep the address change on {B}"])
def test_ambiguous_choice_does_not_retire_either_draft(desk, message):
    desk.turn(f"{EMAIL} cancel {A} and change address", dict(tasks=[cancel(A,"cancel"), move(A,"address")]))
    desk.turn(message, dict(tasks=[move(A, message)]))
    assert len(desk.plan().active()) == 2 and not desk.store.active_pending(*SESSION)


def test_unsupported_payment_does_not_leak_into_questions(desk):
    result = desk.turn(EMAIL + " I have a few requests",
                       dict(tasks=[dict(action="modify_payment", order=A, quote="@1")]))
    assert "payment" not in result.response.lower() and A in result.response and "Boston" in result.response
    assert desk.plan().clarifications[0]["action"] == "" and not desk.plan().tasks
    assert desk.calls[-1][1]["orders"][A]["destination"] == "Boston, MA"


def test_payment_reply_uses_focused_exchange_and_still_needs_own_consent(desk):
    item = dict(item="1000000001", options={"color": "blue"})
    answer = desk.turn(f"{EMAIL} exchange travel mug for blue on {C}", dict(tasks=[
        dict(action="exchange", order=C, quote="@1", items=[item])]))
    assert answer.response_guard["tx_audit"]["slot"] == "payment"
    other = Desk(desk.store)
    out = other.turn(f"For order number {C}, I used PayPal for the payment.")
    assert out.response_guard["tx_audit"]["slot_answer"] == "payment"
    op = other.preview(out)
    assert op["kind"] == "exchange" and op["args"]["payment_method_id"].startswith("paypal")
    assert not other.receipts()
    other.turn(YES)
    assert other.receipts() == [op["op_id"]]


@pytest.mark.parametrize("message", [f"PayPal for {B}", f"PayPal for {FOREIGN}", "PayPal or 7654", "Not PayPal",
                                     "PayPal but keep the shirt", "PayPal and cancel my order", "Maybe PayPal?"])
def test_payment_followup_rejects_ambiguous_or_unrelated_evidence(message):
    p = Worklist(OWNER)
    db = seed()
    p.apply(Turn(tasks=[dict(action="exchange", order=C, quote="mug")]), db["orders"], ["mug"])
    p.focus, p.slot = "T1", "payment"
    assert not slot_answer(p, message, db["users"][OWNER])


def test_nonfocused_address_retains_own_evidence_and_clears_unit_on_street_change():
    p = Worklist(OWNER)
    orders = seed()["orders"]
    p.apply(Turn(tasks=[move(A,"first",city="Miami"), move(B,"second",city="Salem",address2="Apt 7")]),
            orders, ["first Miami second Salem Apt 7"])
    p.focus, p.slot = "T1", "address"
    p.apply(Turn(tasks=[move(B[1:].lower(),"Hill",address1="3 Hill")]), orders, ["3 Hill"])
    assert p.tasks[1].spec["address"] == dict(city="Salem", address1="3 Hill", address2="Apt 7")
    p.apply(Turn(tasks=[move(B,"Oak",address1="1 Oak")]), orders, ["1 Oak"])
    assert p.tasks[1].spec["address"] == dict(address1="1 Oak")
    assert p.tasks[0].spec["address"] == dict(city="Miami")


def test_valid_new_anchor_allows_recovery_but_repetition_still_hands_off(desk):
    desk.turn(EMAIL + " help", dict(intent="clarify"))
    desk.turn("which one", dict(intent="clarify"))
    text = f"Look up {B}"
    out = desk.turn(text, "{", "{")
    assert out.response_guard["tx_audit"]["new_evidence"] == 1
    assert out.response_guard["tx_audit"]["route"] == "clarify"
    desk.turn(text, dict(intent="clarify"))
    out = desk.turn(text, dict(intent="clarify"))
    assert out.response_guard["tx_audit"]["route"] == "handoff" and not desk.receipts()


def test_saved_destination_is_unique_and_not_an_origin_or_another_account():
    db = seed()
    user, orders = db["users"][OWNER], db["orders"]
    orders[B]["address"] = dict(user["address"], city="New York", state="NY", zip="10001")
    edit = Proposal.model_validate(move(A, "Change my shipping address to NYC"))
    assert verified_destination(edit, orders, user) == orders[B]["address"]
    origin = Proposal.model_validate(move(A, "My current address is in NYC"))
    assert not verified_destination(origin, orders, user)
    orders[C]["address"] = dict(orders[B]["address"], address2="Unit 4")
    assert not verified_destination(edit, orders, user)
    orders[B]["user_id"] = orders[C]["user_id"] = "somebody_else"
    assert not verified_destination(edit, orders, user)


def test_variant_status_and_explicit_sku_must_match_real_purchase(desk):
    row = dict(action="exchange", order=A, quote="@1", payment="original",
               items=[dict(item="1000000001", replacement_id="1000000002")])
    out = desk.turn(f"{EMAIL} exchange Travel Mug on {A} for 1000000002 using original payment", dict(tasks=[row]))
    op = desk.preview(out)
    assert op["kind"] == "modify_items" and op["args"]["new_item_ids"] == ["1000000002"]
    assert not desk.receipts()


def test_fabricated_replacement_is_not_appended():
    p = Worklist(OWNER)
    delta = Turn(tasks=[dict(action="modify_items", order=A, quote="change",
                             items=[dict(item="1000000001",replacement_id="1000000002")])])
    with pytest.raises(InvalidProposal):
        p.apply(delta, seed()["orders"], ["change to 10000000021"])
    assert not p.tasks
