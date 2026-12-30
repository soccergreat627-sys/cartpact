"""确认分类器仅采纳已知操作的明确判定。故障返回 None 供服务记录未授权。"""
import asyncio
import json

from agents.retail_confirmation import classify_confirmations


class _Client:
    def __init__(self, text=None, error=None):
        self.text, self.error = text, error
        self.messages = self

    async def create(self, **kwargs):
        self.request = kwargs
        if self.error:
            raise self.error
        block = type("B", (), {"type": "text", "text": self.text})()
        return type("R", (), {"content": [block], "stop_reason": "end_turn"})()


PENDING = [{"op_id": "OP-1", "display_text": "cancel"}, {"op_id": "OP-2", "display_text": "address"}]


def test_unknown_and_missing_operations_are_not_approved():
    client = _Client('{"decisions": [{"op_id": "OP-1", "category": "unconditional_approve", "approved": true}, '
                     '{"op_id": "OP-9", "category": "unconditional_approve", "approved": true}]}')
    result = asyncio.run(classify_confirmations(client, "m", "yes", "", PENDING))
    assert {r["op_id"]: r["approved"] for r in result} == {"OP-1": True, "OP-2": False}


def test_no_category_or_no_flag_cannot_approve():
    client = _Client('{"decisions": [{"op_id":"OP-1","approved":true},'
                     '{"op_id":"OP-2","category":"unconditional_approve"}]}')
    result = asyncio.run(classify_confirmations(client, "m", "yes", "", PENDING))
    assert [r["approved"] for r in result] == [False, False]


def test_failure_returns_none():
    assert asyncio.run(classify_confirmations(_Client(error=RuntimeError("x")), "m", "yes", "", PENDING)) is None
    assert asyncio.run(classify_confirmations(_Client("not json"), "m", "yes", "", PENDING)) is None


def test_glm_json_transport_does_not_relax_validation():
    for model in ("glm-4-flashx-250414", "other"):
        client = _Client('{"decisions":[{"op_id":"OP-1","approved":true}]}')
        result = asyncio.run(classify_confirmations(client, model, "Yes.", "", PENDING))
        assert not any(item["approved"] for item in result)
        if model == "glm-4-flashx-250414":
            assert client.request["extra_body"] == {"response_format": {"type": "json_object"}}
        else:
            assert "extra_body" not in client.request


def test_only_unequivocal_acknowledgments_or_unresolved_choices_veto_approval():
    both = "Do you want me to go ahead with both cancellations shown above?"
    choose = "Which one do you want to cancel?"
    for msg, previous, approved, expected in [
        ("OK, I see the details.", "Please confirm this cancellation.", [1], []),
        ("I've read the information, thanks.", both, [1, 2], []),
        ("Thank you, I received the order summary.", both, [2], []),
        ("好的，我看到了订单明细。", "是否都办理？", [1, 2], []),
        ("Yes.", choose, [1, 2], []),
        ("Sure!", "Please pick one of these orders.", [1], []),
        ("是的。", "您想取消哪一单？", [2], []),
        ("Yes.", both, [1, 2], [1, 2]),
        ("Yes.", choose + " " + both, [1, 2], [1, 2]),
        ("Yes.", "Please confirm only the cancellation for #W5183325.", [2], [2]),
        ("Yes, please proceed.", "Please confirm this cancellation.", [1], [1]),
        ("Yes, please proceed.", both, [1, 2], [1, 2]),
        ("I see the details. Please proceed.", both, [1, 2], [1, 2]),
        ("Cancel the first order only.", choose, [1], [1]),
        ("请取消第二单。", "哪一单？", [2], [2]),
    ]:
        rows = [{"op_id": f"OP-{n}", "approved": True, "category": "unconditional_approve"}
                for n in approved]
        judge = _Client(json.dumps({"decisions": rows}))
        result = asyncio.run(classify_confirmations(judge, "m", msg, previous, PENDING))
        assert [p["op_id"] for p in result if p["approved"]] == [f"OP-{n}" for n in expected], msg


def test_condition_or_withdrawal_vetoes_only_the_affected_order():
    pending = [dict(op_id="A", order_id="#W1234567"), dict(op_id="B", order_id="#W7654321")]
    yes = [{"op_id": op, "category": "unconditional_approve", "approved": True} for op in ("A", "B")]
    for count, msg, allowed in [
        (1, "Please proceed if I can get a full refund.", ""),
        (1, "Yes, only after my next paycheck.", ""),
        (1, "Cancel it. Wait for my instructions tomorrow.", ""),
        (1, "Yes. " + ("Receipt line. " * 160) + "Correction: don't proceed.", ""),
        (1, "Please proceed. First change the payment method to PayPal.", ""),
        (1, "请先别取消这笔订单。", ""),
        (1, "Do not cancel.", ""),
        (1, "Go ahead even if it takes ten days.", "A"),
        (1, "Yes, go ahead and tell me if I should expect an email.", "A"),
        (1, "Please return it. Do not send marketing emails.", "A"),
        (1, "Proceed. When should I expect the money?", "A"),
        (2, "Cancel #W1234567 only if it is free. Cancel #W7654321 now.", "B"),
        (2, "Yes to both. Actually, do not cancel #W7654321.", "A"),
        (2, "Keep #W1234567 but proceed on #W7654321.", "B"),
        (2, "Only cancel #W7654321.", "B"),
        (2, "Go ahead with both if each refund arrives today.", ""),
        (2, "Please go ahead with both and let me know if I will get an email.", "AB"),
    ]:
        client = _Client(json.dumps({"decisions": yes[:count]}))
        result = asyncio.run(classify_confirmations(client, "m", msg, "Should I proceed?", pending[:count]))
        assert "".join(row["op_id"] for row in result if row["approved"]) == allowed, msg
