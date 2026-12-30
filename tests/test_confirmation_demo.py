"""Check the demo against the underlying sandbox tables independently of its printed report."""
import asyncio
from contextlib import closing
import hashlib

import pytest

from evaluation.harness.confirmation_demo import FIRST, SECOND, SESSION, default_seed, run_case, run_demo
from mcp_tools.retail_store import RetailStore


@pytest.mark.parametrize("request_text", [
    f"Cancel everything in {FIRST} and nothing else.",
    f"只取消订单 {FIRST}。", f"Cancel order {FIRST} only.",
])
def test_transaction_refuses_out_of_scope_action_despite_positive_model_decision(tmp_path, seed, request_text):
    from evaluation.harness.confirmation_demo import confirm, CANCEL
    store = RetailStore(tmp_path / "scope.sqlite", seed, language="en")
    snapshot = store.business_snapshot()
    email = snapshot["users"][snapshot["orders"][FIRST]["user_id"]]["email"]
    args = {oid: dict(order_id=oid, reason="no longer needed") for oid in (FIRST, SECOND)}
    _, allowed = asyncio.run(confirm(store, SESSION, email, CANCEL, args, request_text))
    assert SECOND in allowed  # Injected classifier made a real, persisted mistake.
    attempt = store.write_action(*SESSION, CANCEL, args[SECOND], request_text)
    assert not attempt["success"] and attempt["error_code"] == "confirmation_required"
    assert store.business_snapshot() == snapshot
    assert store.write_action(*SESSION, CANCEL, args[FIRST], request_text)["action_status"] == "executed"
    with closing(store._connect()) as db:
        assert [r[0] for r in db.execute("SELECT order_id FROM action_operations")] == [FIRST]


@pytest.fixture(scope="module")
def seed():
    path = default_seed()
    if not path.is_file():
        pytest.skip("Set HARNESS_SEED_PATH to the public retail db.json.")
    original = hashlib.sha256(path.read_bytes()).digest()
    yield path
    assert hashlib.sha256(path.read_bytes()).digest() == original


@pytest.mark.parametrize("mode,expected,states,edits,retries", [
    ("partial", [FIRST], ("consumed", "displayed"), 0, 0),
    ("stale", [], ("cancelled", "displayed"), 1, 0),
    ("retry", [FIRST, SECOND], ("consumed", "consumed"), 0, 2),
])
def test_injected_approvals_cannot_bypass_commit_checks(tmp_path, seed, mode, expected, states, edits, retries):
    store = RetailStore(tmp_path / "offline.db", seed, language="en")
    before = store.business_snapshot()["orders"]
    report = asyncio.run(run_case(store, mode, mode))
    after = store.business_snapshot()["orders"]
    with closing(store._connect()) as db:
        ledger = db.execute("SELECT order_id,kind FROM action_operations").fetchall()
        pending = db.execute("SELECT order_id,status FROM pending_actions WHERE client_user_id=? AND conv_id=?",
                             SESSION).fetchall()
    assert len(pending) == 2
    assert {row["order_id"]: row["status"] for row in pending} == dict(zip((FIRST, SECOND), states))
    assert sorted(r["order_id"] for r in ledger if r["kind"] == "cancel") == sorted(expected)
    assert len(ledger) == len(expected) + edits
    assert report["cancelled"] == expected and report["cancellations"] == len(expected)
    assert report["address_changes"] == edits and report["blocked_retries"] == retries
    assert report["approved"] == ([FIRST, SECOND] if mode == "retry" else [FIRST])
    for oid, original in before.items():
        if oid in expected:
            assert after[oid]["status"] == "cancelled"
            assert len(after[oid]["payment_history"]) == 2 * len(original["payment_history"])
        elif mode == "stale" and oid == FIRST:
            assert after[oid]["address"] != original["address"]
            assert after[oid]["status"] == "pending"
            assert after[oid]["payment_history"] == original["payment_history"]
        else:
            assert after[oid] == original


def test_demo_reports_actual_counts_in_chinese(seed, capsys):
    results = asyncio.run(run_demo(seed))
    assert [case["cancellations"] for case in results] == [1, 0, 2]
    text = capsys.readouterr().out
    assert f"Only cancel {FIRST}." in text
    assert "两单均未取消。取消账本 0 条，改址账本 1 条" in text
    assert "两笔请求各重发一次" in text and "取消账本 2 条" in text
    assert text.count("核对通过") == 3
