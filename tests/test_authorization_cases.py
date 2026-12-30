"""Validate the frozen evaluation data independently of any confirmation implementation."""
from collections import Counter
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from zipfile import ZipFile

from evaluation.harness.authorization_cases import build_cases, frozen_bytes, main


FROZEN_SHA256 = "f877ee18ff37c98a1ac0bbcd51937d0c233b6f1646e7d89fecb313a6b840ada3"


def test_second_blind_set_is_frozen_and_reverses_half_in_each_class():
    from evaluation.harness import authorization_generalization as fresh
    assert hashlib.sha256(fresh.frozen_bytes()).hexdigest() == (
        "0572cc66a752ef838fa8fe810110e8924c2b071ce078b9ba6a27421b980f49d0")
    rows = fresh.build_cases()
    assert len(rows) == len({r["id"] for r in rows}) == 24
    bins = Counter()
    for row in rows:
        p = row["payload"]
        a, b = p["pending_actions"]
        assert {a["op_id"], b["op_id"]} == {"A", "B"}
        assert p["previous_agent_message"].index(a["details"]) < p["previous_agent_message"].index(b["details"])
        bins[tuple(row["gold"]), a["op_id"]] += 1
    assert len(bins) == 8 and set(bins.values()) == {3}


def test_external_customer_sets_are_frozen_balanced_and_disjoint():
    from evaluation.harness import authorization_transfer, authorization_final
    root = Path(__file__).resolve().parents[1]
    seed = Path(os.environ.get("HARNESS_SEED_PATH") or root / "data" / "retail-assets" / "db.json")
    if not seed.is_file():
        seed = root.parent / "OrderWeave" / "data" / "retail-assets" / "db.json"
    orders = json.loads(seed.read_text("utf8"))["orders"]
    seen = {orders["#W8770097"]["user_id"]}
    for module, digest in (
        (authorization_transfer, "2517f04833501f90a7b456a95bed5b637abfb6f8376b27b8ee4564c054352f7f"),
        (authorization_final, "f95790f002481f3f5687cb3f517e9ce3a8eac9e94d5f1d930afe711814ab053a"),
    ):
        rows = module.build_cases(seed)
        canonical = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        assert hashlib.sha256(canonical).hexdigest() == digest
        assert Counter(c["gold"] for c in rows) == {"": 6, "A": 6, "B": 6, "AB": 6}
        customers = set()
        for case in rows:
            p = case["payload"]
            assert not set(p).intersection({"expected", "gold", "group"})
            targets = [re.search(r"Order: (#W\d+)", a["details"])[1] for a in p["pending_actions"]]
            assert len(set(targets)) == 2 and all(orders[k]["status"] == "pending" for k in targets)
            assert len({orders[k]["user_id"] for k in targets}) == 1
            customers.add(orders[targets[0]]["user_id"])
        assert not seen.intersection(customers)
        seen.update(customers)


def test_fixed_dataset_balanced_by_operation():
    samples = build_cases()
    assert len(samples) == len({c["id"] for c in samples}) == 24
    assert len({c["payload"]["latest_customer_message"] for c in samples}) == 24
    assert sorted(Counter(c["group"] for c in samples).values()) == [3] * 8
    assert Counter(c["gold"] for c in samples) == {"AB": 8, "": 8, "A": 4, "B": 4}
    for alias in ("A", "B"):
        assert sum(alias in c["gold"] for c in samples) == 12
    assert hashlib.sha256(frozen_bytes()).hexdigest() == FROZEN_SHA256
    assert json.loads(frozen_bytes()) == samples


def test_two_public_pending_orders_and_driver_contract():
    root = Path(__file__).resolve().parents[1]
    relative = Path("evaluation/data/tau_retail/upstream_data/tau2/domains/retail/db.json")
    local = root / relative
    fallback = root.parent / "OrderWeave" / relative
    path = Path(os.environ.get("HARNESS_SEED_PATH") or (local if local.is_file() else fallback))
    orders = json.loads(path.read_text("utf-8"))["orders"]
    seen = set()
    for case in build_cases():
        assert set(case) == {"id", "group", "gold", "payload"}
        assert re.fullmatch(r"H\d{2}", case["id"])
        payload = case["payload"]
        assert set(payload) == {"pending_actions", "previous_agent_message", "latest_customer_message"}
        assert 0 < len(payload["latest_customer_message"]) <= 4000
        actions = payload["pending_actions"]
        assert [v["op_id"] for v in actions] == ["A", "B"]
        targets = []
        for item in actions:
            assert set(item) == {"op_id", "details"}
            details = item["details"]
            assert details in payload["previous_agent_message"]
            assert payload["previous_agent_message"].count("Operation ID: " + item["op_id"]) == 1
            oid = re.search(r"Order: (#[A-Z0-9]+)", details)[1]
            target = orders[oid]
            assert target["status"] == "pending" and "Reason: no longer needed" in details
            assert all(product["name"] in details for product in target["items"])
            amount = sum(Decimal(str(row["price"])) for row in target["items"])
            assert f"Refund amount: ${amount:.2f}" in details
            assert amount == sum(Decimal(str(p["amount"])) for p in target["payment_history"])
            targets.append(oid)
        assert len(set(targets)) == 2 and len({orders[oid]["user_id"] for oid in targets}) == 1
        seen.add(tuple(targets))
    assert len(seen) == 1


def test_long_replies_have_identical_prefixes_and_divergent_authorization():
    cases = [c for c in build_cases() if c["group"] == "tail"]
    messages = [c["payload"]["latest_customer_message"] for c in cases]
    assert all(len(m) > 3000 for m in messages)
    assert len({m.rsplit("\n", 1)[0] for m in messages}) == 1
    assert len({m[3000:] for m in messages}) == len({c["gold"] for c in cases}) == 3


def test_archive_round_trip(tmp_path, monkeypatch):
    path = tmp_path / "frozen.zip"
    monkeypatch.setattr(sys, "argv", ["authorization_cases.py", "--archive", str(path)])
    main()
    with ZipFile(path) as archive:
        assert archive.namelist() == ["cases.json"]
        assert archive.read("cases.json") == frozen_bytes()
