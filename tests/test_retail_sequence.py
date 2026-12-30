from types import SimpleNamespace as NS
import pytest

from agents.retail_sequence import next_request, suggestions, _parts
from test_address_slots import A, B, OWNER, EXPECTED, DEST


FIRST = f"Please change the shipping address for {A} to {DEST}."
SECOND = f"Please cancel order {B} because I ordered it by mistake."
TEXT = FIRST + " " + SECOND
EVENTS = [dict(event_type="modify_address_executed", op_id="old")]


@pytest.fixture
def sample(monkeypatch):
    for flag in ("STATE_V6", "COMPOSE_V5", "FLOW_V4", "TASKS_V3", "SEQUENCE_V62"):
        monkeypatch.setenv("ORDERWEAVE_" + flag, "1")
    store = NS(bound_user_id=lambda *_:OWNER, active_pending=lambda *_:[],
               get_user_details=lambda *_:dict(success=True, user=dict(user_id=OWNER, orders=[A, B])),
               prepare_version=lambda *_:(OWNER, "v1"), last_response_guard=lambda *_:{},
               conversation_log=lambda *_:[dict(kind="user", turn=1, content=[{}, {"text":TEXT}])])
    orders = {k:dict(order_id=k, status="pending", user_id=OWNER, address=dict(EXPECTED, city="Boston"),
                     items=[dict(item_id="1", name="Shirt")]) for k in (A, B)}
    board = NS(store=store, owner=OWNER, session=("x","s"), orders=orders, route="model", audit={})
    req = NS(turn=2, service_board=board, retail_user_id=OWNER, retail_pending=[], message="Yes.", history=[])
    plan = dict(goals=[dict(order_id=A, status="done", turn=1, id="a", kind="modify_address", quote=FIRST),
                       dict(order_id=B, status="open", turn=1, id="b", kind="cancel", quote=SECOND)],
                progress_v3={"owner":OWNER})
    return req, board, plan


def test_continue_after_commit_creates_preview_only(sample):
    req, board, plan = sample
    assert next_request(req, plan, []) is None
    prompt = next_request(req, plan, EVENTS)
    assert B in prompt
    assert board.next_request == dict(owner=OWNER, turn=2, version="v1", goal="b")
    board.store.last_response_guard = lambda *_:{"next_request":board.next_request}
    req.turn += 1
    items = suggestions(req, board, plan, prompt, {1:TEXT, 2:"Yes.", 3:"Yes."})
    assert len(items) == 1 and items[0][1:4] == (B, "cancel", dict(order_id=B,reason="ordered by mistake"))
    assert plan["goals"][1]["status"] == "open"
    assert not getattr(req, "commit_steps", None)


@pytest.mark.parametrize("change", ["owner", "version", "pending", "message", "dropped", "question", "expired", "quote"])
def test_pointer_fails_closed(sample, change):
    req, board, plan = sample
    prompt = next_request(req, plan, EVENTS)
    assert prompt
    board.store.last_response_guard = lambda *_:{"next_request":board.next_request}
    req.turn = 3
    if change == "version":
        board.store.prepare_version = lambda *_:(OWNER, "v2")
    if change == "owner":
        req.retail_user_id = "changed"
    if change == "pending":
        board.store.active_pending = lambda *_:[dict(op_id="new")]
    if change == "message":
        req.message = "Yes, but use a different reason."
    if change == "dropped":
        plan["goals"][1]["status"] = "dropped"
    if change == "question":
        prompt = "A message from a different turn"
    if change == "expired":
        req.turn += 1
    if change == "quote":
        plan["goals"][1]["quote"] = "Cancel something else."
    assert not suggestions(req, board, plan, prompt, {1:TEXT, 2:"Yes.", 3:req.message})


def test_multi_clause_split_only_for_full_sentences(sample):
    req, b, _ = sample
    same = f"Please change the payment method of order {A} to PayPal."
    assert [x.kind for x in _parts(FIRST + " " + same, b.orders)] == ["modify_address","modify_payment"]
    assert not _parts(FIRST + " " + FIRST, b.orders)
    assert not _parts("Do not do anything. " + FIRST + " " + same, b.orders)


def test_price_and_payment_explanation_does_not_collect_credentials(sample):
    from agents.retail_sequence import explain_selection
    _, b, _ = sample
    order = b.orders[A]
    order["items"][0].update(price=23.6, product_id="p")
    order["payment_history"] = [dict(transaction_type="payment", payment_method_id="internal")]
    method = dict(source="credit_card", last_four="2468", brand="visa")
    b.store.get_user_details = lambda *_:dict(success=True, user=dict(
        user_id=OWNER, payment_methods={"internal":method}))
    option = dict(available=True, options=dict(color="green"), price=21.0)
    b.store.get_product_details = lambda *_:dict(success=True, product=dict(variants={"2":option}))
    part = dict(kind="modify_items", order_id=A, items=["1"], replacements=["2"])
    text = explain_selection(b, part)
    assert all(s in text for s in ("green", "Estimated refund $2.60", "Visa ending in 2468"))
    assert "internal" not in text
    option["available"] = False
    assert not explain_selection(b, part)


def test_preview_requires_single_address_source(sample):
    from agents.retail_sequence import address_evidence
    _, b, _ = sample
    args = dict(EXPECTED, order_id=A)
    def check(*turns):
        return address_evidence(b, "modify_address", args, dict(enumerate(turns)))
    assert not check(FIRST)
    assert check("I moved to Brookline MA 02446.", "65 Chestnut Road, Unit 7")
    assert check(FIRST.replace(A, B))
    assert check("Can you guess it for me?", "Yes, sure.")
    assert check("I don't want to use " + DEST)
    b.store.get_user_details = lambda *_:dict(success=True, user=dict(user_id=OWNER,address=EXPECTED))
    assert not check(f"Please use the address on file for {A}.")
