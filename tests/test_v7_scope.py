from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from agents.v7_scope import resolve_conflict, scope_text


A, B = "#W1234567", "#W2345678"


def make(*kinds):
    tasks = [NS(key=str(i), action=k, order=A, state="blocked") for i, k in enumerate(kinds)]
    tasks.append(NS(key="z", action="return", order=B, state="open"))
    return NS(tasks=tasks, slot="conflict", focus="0")


def test_multi():
    text = f"Return the lamp on {A} and all items on {B}"
    assert scope_text(text, A) == f"Return the lamp on {A}"
    assert scope_text(text, B) == f"all items on {B}"
    assert not scope_text(text, "#W7777777")
    assert scope_text(f"Return all on {A}", A) == f"Return all on {A}"
    assert scope_text("Just the lamp", A) == "Just the lamp"
    assert not scope_text(f"Return all on {B}", A)


@pytest.mark.parametrize("s", [
    f"Return all on {A} and {B}", f"Return everything on {A} or {B}",
    f"Return the lamp on {A} and all on {B} except hats", f"Return all on {A}, {B}",
    f"{A} lamp and {B} fan and both watches", f"Return on {A} from {B}",
])
def test_uncertain(s):
    assert not scope_text(s, A)
    assert not scope_text(s, B)


@pytest.mark.parametrize("x,y,s,idx", [
    ("cancel", "modify_address", "Keep the cancellation only.", 0),
    ("cancel", "modify_address", "Proceed with the address change.", 1),
    ("cancel", "modify_payment", f"Cancel {A} please!", 0),
    ("modify_items", "cancel", "Just keep the modification.", 0),
    ("return", "exchange", "The exchange only.", 1),
    ("return", "exchange", "Return.", 0),
])
def test_unique(x, y, s, idx):
    plan = make(x, y)
    assert resolve_conflict(plan, s)
    assert plan.tasks[idx].state == "blocked"
    assert plan.tasks[1-idx].state == "withdrawn"
    assert plan.tasks[2].state == "open"
    assert not resolve_conflict(plan, s)


@pytest.mark.parametrize("s", [
    "Yes", "Cancel if possible", "I might choose the cancellation", "Cancel?",
    "Cancel and update the address", "Not cancellation", "Cancel both", "Keep it",
    f"Cancel {B}", f"Cancel {A} and {B}", "Return", "Cancel my request",
])
def test_ambiguous(s):
    p = make("cancel", "modify_address")
    before = deepcopy(p)
    assert not resolve_conflict(p, s)
    assert p == before


def test_wrong_question_or_focus():
    p = make("cancel", "modify_address")
    p.slot = "address"
    assert not resolve_conflict(p, "Cancel")
    p.slot, p.focus = "conflict", "z"
    assert not resolve_conflict(p, "Cancel")
    p.focus = "1"
    p.tasks[1].state = "waiting"
    assert not resolve_conflict(p, "Cancel")
    assert not resolve_conflict(make("modify_items", "modify_payment"), "Change")
    assert not resolve_conflict(make("cancel", "modify_address", "modify_payment"), "Cancel")
