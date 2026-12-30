import pytest
from evaluation.harness.plan_challenge import Customer, separate_identity


USER=dict(name={"first_name":"Jo","last_name":"Smith"},
          email="jo@example.test",address={"zip":"12345"})


def task(text):
    return dict(message=text,owner="a",goals=[dict(reminder="cancel"),dict(reminder="return")])


@pytest.mark.parametrize("m",["Jo Smith, ZIP 12345. Please cancel my order.",
                              "My account is jo@example.test, please return it."])
def test_staged_uses_user_supplied_identifier_and_original_message(m):
    initial=task(m)
    two=separate_identity(initial,{"a":USER})
    assert initial==task(m)
    assert two["goals"]==initial["goals"]
    assert "cancel" not in two["message"] and "return" not in two["message"]
    customer=Customer(two)
    turn=dict(turn=1,store_events=[],pending_after=[])
    assert customer.reply(turn)==m
    assert customer.reply(dict(turn,turn=2))==Customer(initial).reply(turn)
    assert not customer.done and not customer.approved


@pytest.mark.parametrize("m",["Jo Smith.", "Jo Smith ID 123456","Some other account abc@example.test, ZIP 12345"])
def test_staged_never_supplies_a_missing_field(m):
    with pytest.raises(ValueError):
        separate_identity(task(m),{"a":USER})


def test_any_identification_preview_fails():
    c=Customer(separate_identity(task("jo@example.test"),{"a":USER}))
    assert not c.reply(dict(turn=1,store_events=[],pending_after=[{"status":"displayed"}]))
    assert c.unexpected==1 and not c.approved
