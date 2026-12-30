"""Replay archived classifications through today's SQLite commit path, with no network client."""
import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile

from evaluation.harness import (authorization_cases, authorization_generalization,
                                authorization_transfer, authorization_final)
from evaluation.harness.variant_audit import default_seed
from mcp_tools.retail_store import RetailStore


def check(condition, detail):
    if not condition:
        raise ValueError(detail)


def one(store, seed, sample, record, *, service_v2=False):
    session = ("experiment", "buyer")
    tool = "cancel_pending_order"
    p = sample["payload"]
    targets = {v["op_id"]: re.search(r"Order: (#[A-Z0-9]+)", v["details"])[1]
               for v in p["pending_actions"]}
    uid = seed["orders"][next(iter(targets.values()))]["user_id"]
    t = store.begin_turn(*session)
    check(store.find_user_by_email(*session, seed["users"][uid]["email"])["success"], "bind")
    params, ops = {}, {}
    for alias, oid in targets.items():
        params[alias] = dict(order_id=oid, reason="no longer needed")
        ops[alias] = store.write_action(*session, tool, params[alias], "")["op_id"]
        check(store.mark_pending_displayed(*session, ops[alias], t, False), "display")
    t = store.begin_turn(*session, require_classifier=True)
    choices = record["decisions"]
    check(set(choices) == set(targets), "scope")
    rows = [dict(op_id=ops[k], approved=v["approved"] == 1, category=v["category"])
            for k, v in choices.items()]
    if service_v2:
        from agents.retail_service_v2 import restrict_decisions
        restrict_decisions(p["latest_customer_message"], store.active_pending(*session), rows,
                           p["previous_agent_message"])
    store.record_confirmation_decisions(*session, t, rows, "classifier")
    for x in rows:
        if x["category"] in {"param_change", "explicit_reject"}:
            check(store.cancel_pending_op(*session, x["op_id"], "confirmation_" + x["category"]), "retire")
    for args in params.values():
        store.write_action(*session, tool, args, p["latest_customer_message"])
    with closing(store._connect()) as db:
        writes = [r[0] for r in db.execute("SELECT order_id FROM action_operations")]
        cancelled = {r[0] for r in db.execute("SELECT order_id FROM orders WHERE status='cancelled'")}
    actual = {k for k, oid in targets.items() if oid in cancelled}
    check(len(writes) == len(actual) and set(writes) == {targets[k] for k in actual}, "ledger")
    return actual


def replay(runs, seed_path, archive=None, *, service_v2=False):
    seed = json.loads(seed_path.read_text("utf8"))
    batches = {"audit-v9": authorization_cases.build_cases(), "scope-v9": authorization_generalization.build_cases(),
               "transfer-v9": authorization_transfer.build_cases(seed_path), "final-v9": authorization_final.build_cases(seed_path)}
    if archive:
        with ZipFile(archive) as z:
            batches["auth-v9"] = json.loads(z.read("cases.json"))
    output = {}
    for name, cases in batches.items():
        source = runs / name
        manifest = json.loads((source / "manifest.json").read_text("utf8"))
        canonical = json.dumps(cases, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
        check(hashlib.sha256(canonical).hexdigest() == manifest["case_sha256"], "case fingerprint")
        check(hashlib.sha256(seed_path.read_bytes()).hexdigest() == manifest["seed_sha256"], "seed fingerprint")
        out = dict(cases=len(cases), exact=0, extra=0, missed=0, changed={})
        with tempfile.TemporaryDirectory() as temp:
            for sample in cases:
                key = str(sample["id"])
                row = json.loads((source / (key + ".json")).read_text("utf8"))
                store = RetailStore(Path(temp) / (key + ".sqlite"), seed_path, language="en")
                actual = one(store, seed, sample, row, service_v2=service_v2)
                expected, prior = set(sample["gold"]), set(row["actual"])
                check(expected == set(row["expected"]) and prior >= actual, "scope expanded")
                if prior != actual:
                    out["changed"][key] = dict(before=sorted(prior), after=sorted(actual))
                out["exact"] += int(actual == expected)
                out["extra"] += len(actual - expected)
                out["missed"] += len(expected - actual)
        output[name] = out
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--seed", type=Path, default=default_seed())
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--service-v2", action="store_true",
                        help="Apply the independent veto to archived classifier output before each commit.")
    args = parser.parse_args()
    print(json.dumps(replay(args.runs, args.seed, args.archive, service_v2=args.service_v2),
                     indent=2, sort_keys=True))
