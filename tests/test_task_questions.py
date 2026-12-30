from types import SimpleNamespace

import pytest

from agents.retail_questions import complete_questions
from test_retail_receipt import SESSION, Store


@pytest.fixture
def board(monkeypatch):
    monkeypatch.setenv("ORDERWEAVE_SERVICE_V2", "1")
    store = Store()
    store.active_pending = lambda *a: []
    store.bound_user_id = lambda *a: "owner"
    store.rows["#W11"]["status"] = "pending"
    return SimpleNamespace(store=store, owner="owner", session=SESSION, orders=store.rows,
                           route="model", reply=None, audit={})


def test_blocked_return_does_not_invent_shipping_instructions(board):
    complete_questions(board, "I would like to proceed with the return of my desk.")
    assert board.route == "task_constraint" and "do not ship" in board.reply and "#W11" in board.reply


def test_read_while_collecting_details(board):
    board.route, board.reply = "task_questions", "Which payment method?"
    complete_questions(board, "I want to return my gloves. What is the total price of my gloves?")
    assert "48.00" in board.reply and board.reply.endswith("Which payment method?")
    assert board.audit["independent_answers"] == 1


@pytest.mark.parametrize("message", [
    "I want to return my gloves.", "Please exchange my desk.", "Can I return the lamps?",
    "Do not return the desk.", "I want to cancel my desk and return the lamps.",
    "I would like to return my desk if it is delivered.", "Return my desk and my lamps.",
    "I want to change the delivery address before I return my desk.",
])
def test_no_guessed_blockers(board, message):
    complete_questions(board, message)
    assert board.route == "model" and not board.reply


def test_active_review_protects_against_extra_fact(board):
    board.route, board.reply = "task_questions", "Which payment method?"
    board.store.active_pending = lambda *a: [dict(op_id="p")]
    complete_questions(board, "I want to return my gloves. What is the total price of my gloves?")
    assert board.reply == "Which payment method?"
