"""Run the real offline demo once. Check both output formats without a second graph run."""
import json
import os
from pathlib import Path
import re

import pytest

from evaluation.harness import task_demo


def test_task_demo_offline(capsys, monkeypatch):
    seed = task_demo.default_seed()
    policy = Path(os.getenv("HARNESS_POLICY_PATH") or seed.with_name("policy.md"))
    if not seed.is_file() or not policy.is_file():
        pytest.skip("Set HARNESS_SEED_PATH and HARNESS_POLICY_PATH to the local public retail assets.")
    monkeypatch.setenv("ORDERWEAVE_SERVICE_V2", "0")
    monkeypatch.delenv("ORDERWEAVE_TASKS_V3", raising=False)
    task_demo.main(["--json"])
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert report["offline"] and report["verified"]
    rows = report["turns"]
    assert [x["turn"] for x in rows] == [1, 2, 3]
    assert [x["ledger"] for x in rows] == [0, 1, 1]
    assert [x["changed_orders"] for x in rows] == [0, 1, 1]
    assert [x["pending"] for x in rows] == [2, 1, 0]
    assert [x["restarted"] for x in rows] == [False, True, False]
    assert rows[1]["resumed"] and "resume_input" in rows[1]["path"]
    assert all("prepare_state" in x["path"] and "update_result" in x["path"] for x in rows)
    assert sorted(rows[0]["actions"]) == [task_demo.CANCEL, task_demo.RETURN]
    assert rows[1]["actions"] == [task_demo.CANCEL] and not rows[2]["actions"]
    assert (rows[-1]["cancel"], rows[-1]["return_item"]) == ("done", "dropped")
    task_demo.render(report)
    output = capsys.readouterr().out
    assert "核验通过" in output and "重启" in output and "退货" in output and "交易账本 0 笔" in output
    assert not re.search(r"(?i)@|#?W\d{5}|OP-|[¥$￥]|\d{4,}|paypal_|gift_card_|credit_card_|please |order_id",
                         raw + output)
    assert os.environ["ORDERWEAVE_SERVICE_V2"] == "0" and "ORDERWEAVE_TASKS_V3" not in os.environ
