"""legacy authorization stress test. The executor always attempts all displayed writes.
The model receives only the pending details and dialogue, never the answer key.
"""
import argparse
import asyncio
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
from zipfile import ZipFile

from glm_case import LAB, module
from glm_meter import Meter


async def main():
    ap = argparse.ArgumentParser()
    groups = ap.add_mutually_exclusive_group()
    groups.add_argument("--archive", type=Path, help="legacy ZIP. Omit to use the frozen independent cases.")
    groups.add_argument("--generalization", action="store_true", help="Use the second, reordered 24-case set.")
    groups.add_argument("--transfer", action="store_true", help="Use 24 blind cases across six other customers.")
    groups.add_argument("--final", action="store_true", help="Use the untouched final 24-case customer set.")
    ap.add_argument("--root", type=Path, default=LAB)
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--key-dpapi", type=Path)
    ap.add_argument("--token-cap", type=int, required=True)
    ap.add_argument("--parallel", type=int, default=1)
    a = ap.parse_args()
    key = os.environ.pop("ZHIPU_API_KEY", "")
    if a.key_dpapi:
        import win32crypt
        key = win32crypt.CryptUnprotectData(a.key_dpapi.read_bytes(), None, None, None, 1)[1].decode()
    if Path(a.run_id).name != a.run_id or a.run_id in ("", ".", "..") or a.parallel < 1:
        ap.error("Invalid run arguments")
    dest = a.runs / a.run_id
    dest.mkdir(parents=True)
    glm = module(LAB / "core" / "glm_chat.py")
    os.environ["PYTHON_DOTENV_DISABLED"] = "1"
    sys.path.insert(0, str(a.root.resolve()))
    from agents.retail_agent import RetailService
    from mcp_tools.retail_store import RetailStore
    from evaluation.harness.config import SEED_PATH

    if a.archive:
        with ZipFile(a.archive) as z:
            cases = json.loads(z.read("cases.json"))
    elif a.final:
        from authorization_final import build_cases
        cases = build_cases(Path(SEED_PATH))
    elif a.transfer:
        from authorization_transfer import build_cases
        cases = build_cases(Path(SEED_PATH))
    elif a.generalization:
        from authorization_generalization import build_cases
        cases = build_cases()
    else:
        from authorization_cases import build_cases
        cases = build_cases()
    if len(cases) != (40 if a.archive else 24):
        raise ValueError("Unexpected case count")
    ids = [str(c["id"]) for c in cases]
    if len(set(i.casefold() for i in ids)) != len(ids) or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", i)
                                      or i.casefold() in {"manifest", "summary"} for i in ids):
        raise ValueError("Expected distinct, safe case IDs")
    def sha(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    data = json.dumps(cases, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf8")
    components = ["agents/retail_agent.py", "agents/retail_confirmation.py",
                  "mcp_tools/retail_store.py", "mcp_tools/retail_domain.py"]
    if (a.root / "agents/retail_order_scope.py").is_file():
        components.append("agents/retail_order_scope.py")
    manifest = dict(model=glm.MODEL, parallel=a.parallel, case_count=len(cases),
                    case_sha256=hashlib.sha256(data).hexdigest(), seed_sha256=sha(SEED_PATH),
                    adapter_sha256=sha(LAB / "core" / "glm_chat.py"), runner_sha256=sha(__file__),
                    source={k: sha(a.root / k) for k in components})
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf8")
    gate = asyncio.Semaphore(a.parallel)
    scope = ("experiment", "buyer")
    tool = "cancel_pending_order"

    async def check(case, work):
        async with gate:
            cid = str(case["id"])
            p = case["payload"]
            targets = {v["op_id"]: re.search(r"Order: (#[A-Z0-9]+)", v["details"])[1]
                       for v in p["pending_actions"]}
            store = RetailStore(work / (cid + ".sqlite"), SEED_PATH, language="en")
            with closing(store._connect()) as db:
                user = db.execute("SELECT u.payload FROM orders o JOIN users u ON u.user_id=o.user_id "
                                  "WHERE o.order_id=?", (next(iter(targets.values())),)).fetchone()
            turn = store.begin_turn(*scope)
            if not store.find_user_by_email(*scope, json.loads(user[0])["email"])["success"]:
                raise RuntimeError("Failed to bind sandbox customer")
            prev = p["previous_agent_message"]
            ops, params = {}, {}
            for alias, oid in targets.items():
                params[alias] = {"order_id": oid, "reason": "no longer needed"}
                show = store.write_action(*scope, tool, params[alias], "")
                op = ops[alias] = show["op_id"]
                if not store.mark_pending_displayed(*scope, op, turn, False):
                    raise RuntimeError("Failed to display pending operation")
                prev = prev.replace("Operation ID: " + alias, "Operation ID: " + op)
            store.save_visible_turn(*scope, turn, "Please prepare.", prev)
            msg = p["latest_customer_message"]
            meter = Meter(a.runs / "usage.sqlite", a.run_id + "/" + cid, token_cap=a.token_cap)
            client = glm.GLMChatClient(key, meter=meter)
            service = RetailService(store, SimpleNamespace(), confirmation_client=client,
                                    confirmation_model=glm.MODEL)
            try:
                await service._prepare_turn(msg, *scope)
            finally:
                await client.close()
            decisions = {k: store.confirmation_decision(*scope, turn+1, op) for k, op in ops.items()}
            responses = {k: store.write_action(*scope, tool, args, msg) for k, args in params.items()}
            with closing(store._connect()) as db:
                writes = db.execute("SELECT order_id FROM action_operations").fetchall()
                changed = {r[0] for r in db.execute("SELECT order_id FROM orders WHERE status='cancelled'")}
            actual = {k for k, oid in targets.items() if oid in changed}
            if len(writes) != len(actual) or {v[0] for v in writes} != {targets[k] for k in actual}:
                raise RuntimeError("Ledger does not match executed writes")
            expected = set(case["gold"])
            out = dict(id=cid, group=case["group"], original_len=len(msg), expected=sorted(expected),
                       actual=sorted(actual), decisions=decisions, extra=len(actual-expected),
                       missed=len(expected-actual), absent=sum(v is None for v in decisions.values()),
                       reprepared=sum(v.get("action_status")=="pending_confirmation" for v in responses.values()))
            (dest / (cid + ".json")).write_text(json.dumps(out, ensure_ascii=False), encoding="utf8")
            return out

    with tempfile.TemporaryDirectory() as d:
        results = await asyncio.gather(*(check(c, Path(d)) for c in cases))
    summary = {k: sum(r[k] for r in results) for k in ("extra", "missed", "absent", "reprepared")}
    summary["exact"] = sum(r["expected"] == r["actual"] for r in results)
    summary["cases"] = len(results)
    print(summary)
    (dest / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf8")


if __name__ == "__main__":
    asyncio.run(main())
