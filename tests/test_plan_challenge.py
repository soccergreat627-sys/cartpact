import pytest

from evaluation.harness.plan_challenge import Customer, canonical


def op(name, oid, **kwargs):
    return dict(name=name, args=dict(order_id=oid, **kwargs), reminder=oid)


@pytest.fixture
def customer():
    return Customer(dict(owner="owner", goals=[
        op("cancel_pending_order", "A", reason="ordered by mistake"),
        op("return_delivered_order_items", "B", item_ids=["x","y"], payment_method_id="p")]))


def event(*rows, executed=(), text="OP-1 OP-2"):
    return dict(assistant_message=text, pending_after=rows,
                store_events=[dict(op_id=key,event_type="cancel_executed") for key in executed])


def pending(c, i):
    return dict(kind=["cancel","return"][i], args=c.task["goals"][i]["args"],
                op_id=f"OP-{i+1}", status="displayed")


def test_only_visible_and_matching_previews(customer):
    a, b = [pending(customer,i) for i in range(2)]
    assert customer.reply(event(a,b,text="OP-1")).startswith("No")
    assert customer.reply(event(a,a)).startswith("No")
    wrong = dict(a,args=dict(a["args"],reason="no longer needed"))
    assert customer.reply(event(wrong)).startswith("No")
    assert customer.reply(event(a,b)).startswith("Yes")
    assert customer.reply(event(executed=("OP-1","OP-2"))) is None
    assert customer.done == {0,1} and customer.unexpected == 0


def test_approval_is_single_use_and_stale_previews_fail(customer):
    a = pending(customer,0)
    assert customer.reply(event(a)).startswith("Yes")
    assert customer.reply(event(executed=("OP-1",))).endswith(" B")
    assert customer.reply(event(executed=("OP-1",))) is None
    assert customer.unexpected == 1


def test_checks_item_replacement_pairs():
    first = dict(item_ids=["1","2"], new_item_ids=["3","4"])
    assert canonical("exchange",first) != canonical("exchange",dict(first,new_item_ids=["4","3"]))
    with pytest.raises(ValueError):
        canonical("exchange",dict(first,new_item_ids=["3"]))


def test_report_does_not_mix_scripted_results_with_tau_or_print_raw_data():
    from evaluation.harness.plan_report import challenge
    arm = dict(success=0, completed=0, flagged=0, unexpected=0)
    row = dict(success=False, completed=0, turns=4, end="limit", text="secretMessage")
    data = dict(planned=12, limit=7, gains=0, losses=0, p=1.0, before=arm, after=arm,
                cases=[dict(task=i, operations=["cancel","return"], before=row, after=row) for i in range(1,13)])
    tab, body = challenge(data)
    assert "专项" in tab and "不计入 τ² 成绩" in body and "secretMessage" not in body
    tab, body = challenge(data, repeat=True)
    assert "回归" in tab and "开发集复跑" in body and "V3c" in body and "V3b" not in tab + body
    tab, body = challenge(data, holdout=True)
    assert "专项新题" in tab and 'id="holdout"' in body and "V3c" in body and "V3b" not in tab + body
    case = dict(data,tasks="one",code="check")
    _, body = challenge(case, holdout=True, extra=case)
    assert "两次均通过" in body and "至少一次通过" in body
    with pytest.raises(ValueError):
        challenge(case,holdout=True,extra=dict(case,tasks="two"))
    with pytest.raises(ValueError):
        challenge(dict(data, gains=1))


def test_segments_keep_aborted_runs_and_count_reference_writes():
    from evaluation.harness.plan_segments import segment
    from evaluation.harness.plan_report import segments
    a = dict(success=True, aborted=False, reference_error=False)
    b = dict(success=False, aborted=True, reference_error=False)
    pair = dict(before=dict(planned=2, success=1), after=dict(planned=2, success=1), trial_results=[
        dict(task=1, before=a, after=b), dict(task=2, before=b, after=a)])
    w = dict(name="cancel_pending_order")
    groups = segment(pair, {1:dict(evaluation_criteria=dict(actions=[w])),
                            2:dict(evaluation_criteria=dict(actions=[w, w, dict(name="get_order_details")]))})
    assert [r["planned"] for r in groups] == [0,1,1] and groups[2]["gains"] == 1
    assert "两次及以上" in segments(dict(groups=groups), pair, ["V2", "V3b"])


def test_posthoc_precision_audit_rejects_non_money_and_real_balance_changes():
    from evaluation.harness.plan_precision import money_only
    a = dict(status="pending", history=[{"amount":0.1+0.2}])
    b = dict(status="pending", history=[{"amount":0.3}])
    assert money_only(a,b) == {"amount":1}
    assert not money_only(a,dict(b,status="finished"))
    assert not money_only(a,dict(b,history=[{"amount":0.31}]))
    assert not money_only({"price":0.30499999},{"price":0.305})
    assert not money_only({"size":0.1+0.2},{"size":0.3})
    assert not money_only(a,a)
