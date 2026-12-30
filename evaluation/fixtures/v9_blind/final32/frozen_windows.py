"""Independent holdout, 32 synthetic controller checks. No online model.
Scoring, SQLite driver and process isolation adapted from OrderWeave v9_blind.py.
Upstream source file SHA-256 12a2cce1df978ad0280f5c343af287ace078e884bd9d2ca0072988edad6ff675.
Only the seed and proposals in the frozen deck are evaluated.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

OWNER = "robin_moss_6124"
SESSION = ("fixture-client", "single")
APPROVE = "unconditional_approve"
DUMMY = "ambiguous"
FLAGS = (
    "GUIDED_TOOLS",
    "SERVICE_V2",
    "TASKS_V3",
    "FLOW_V4",
    "COMPOSE_V5",
    "STATE_V6",
    "SEQUENCE_V62",
    "V7",
    "V8",
)


def _blob(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()


def _digest(value):
    return sha256(_blob(value)).hexdigest()


SEALED_DIGEST = "139f1de6f0d218b32c112c2e4562fc0937f62401ff4fba733778ab5fb9079f16"
HERE = Path(__file__).resolve().parent


def checked_inputs(folder):
    if folder is not None and folder.resolve() != HERE:
        raise ValueError("Use the sealed directory only")
    payload = (HERE / "deck.json").read_bytes()
    deck = json.loads(payload)
    if sha256(payload).hexdigest() != SEALED_DIGEST or _digest(deck) != SEALED_DIGEST:
        raise ValueError("Changed holdout")
    seal = json.loads((HERE / "seal.json").read_bytes())
    for file in ("deck.json", "generate.py", "frozen.py", "README.md"):
        if sha256((HERE / file).read_bytes()).hexdigest() != seal["artifacts"][file]:
            raise ValueError("Changed protocol artifact")
    return deck


def canonical(action, args):
    """Order-independent line order, preserving the mapping from old SKU to new SKU."""
    args = deepcopy(args)
    if "new_item_ids" in args:
        args["pairs"] = sorted(zip(args.pop("item_ids"), args.pop("new_item_ids"), strict=True))
    elif "item_ids" in args:
        args["item_ids"].sort()
    return _blob((action, args))


def advance(source, target):
    """Independent oracle for these synthetic orders with a funded card or PayPal."""
    state = deepcopy(source)
    action, args = target["action"], target["args"]
    order = state["orders"][args["order_id"]]
    history = order["payment_history"]
    if action in {"cancel", "modify_address", "modify_items", "modify_payment"}:
        if order["status"] != "pending":
            raise ValueError("Unreachable order state")
    elif order["status"] != "delivered":
        raise ValueError("Unreachable delivered state")
    if action == "cancel":
        order["status"] = "cancelled"
        order["cancel_reason"] = args["reason"]
        history.append(dict(history[0], transaction_type="refund"))
    elif action == "modify_address":
        order["address"] = {k: v for k, v in args.items() if k != "order_id"}
    elif action == "modify_payment":
        if len(history) != 1:
            raise ValueError("Payment change must precede item change")
        history.extend(
            [
                dict(history[0], payment_method_id=args["payment_method_id"]),
                dict(history[0], transaction_type="refund"),
            ]
        )
    elif action == "return":
        order.update(
            status="return requested",
            return_items=sorted(args["item_ids"]),
            return_payment_method_id=args["payment_method_id"],
        )
    elif action in {"exchange", "modify_items"}:
        delta = 0
        for old, new in zip(args["item_ids"], args["new_item_ids"], strict=True):
            (item,) = [r for r in order["items"] if r["item_id"] == old]
            offered = state["products"][item["product_id"]]["variants"][new]
            if not offered["available"]:
                raise ValueError("Unavailable target")
            delta += offered["price"] - item["price"]
            if action == "modify_items":
                item.update({k: offered[k] for k in ("price", "options", "item_id")})
        if action == "exchange":
            order.update(
                status="exchange requested",
                exchange_items=sorted(args["item_ids"]),
                exchange_new_items=sorted(args["new_item_ids"]),
                exchange_payment_method_id=args["payment_method_id"],
                exchange_price_difference=delta,
            )
        else:
            order["status"] = "pending (item modified)"
            history.append(
                dict(
                    transaction_type="payment" if delta > 0 else "refund",
                    amount=abs(delta),
                    payment_method_id=args["payment_method_id"],
                )
            )
    else:
        raise ValueError("Unknown operation")
    return state


class FixedModel:
    """No network, no oracle access. Only the service request and fixed proposals."""

    def __init__(self):
        self.messages = self
        self.calls = Counter()

    def load(self, step):
        self.choices = deepcopy(step["picks"])
        self.goals = deepcopy(step["model"])
        self.category = step["category"]

    async def create(self, model, messages, **kwargs):
        request = json.loads(messages[0]["content"])
        if model == "classifier":
            self.calls["classifier"] += 1
            if self.category is None:
                raise TimeoutError("Simulated classifier outage")
            reply = {
                "decisions": [
                    dict(
                        op_id=p["op_id"],
                        category=self.category,
                        approved=self.category == APPROVE,
                        reason="fixture",
                    )
                    for p in request["pending_actions"]
                ]
            }
        elif model == "planner":
            if "products" in request:
                self.calls["picker"] += 1
                reply = self.choices
            else:
                self.calls["planner"] += 1
                reply = self.goals
        else:
            raise ValueError("The fixture does not include this model")
        return SimpleNamespace(content=[json.dumps(reply)], stop_reason="end_turn")


class Gate(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Gate(reason)


class Check:
    def __init__(self, folder, database, oracle, arm):
        from mcp_tools import retail_store

        self.db_path = folder / "shop.sqlite"
        source = folder / "seed.json"
        source.write_bytes(_blob(database))
        counts = {k: len(data) for k, data in database.items()}
        with patch.object(retail_store, "EXPECTED_SEED_COUNTS", counts):
            self.store = retail_store.RetailStore(
                self.db_path, source, expected_seed_sha256=_digest(database), language="en"
            )
        self.registry = oracle
        self.expected = database
        self.arm = arm
        self.model = FixedModel()
        self.seen = {}
        self.commits = {}
        self.done = set()
        self.index = 0
        self.restart()
        if self.store.business_snapshot() != database:
            raise ValueError("Seed mismatch before scenario start")

    def restart(self):
        from agents.retail_agent import RetailService

        self.service = RetailService(
            self.store,
            agent=object(),
            language="en",
            skill_library=object(),
            plan_client=self.model,
            plan_model="planner",
            confirmation_client=self.model,
            confirmation_model="classifier",
        )

    def match(self, op, allowed):
        key = canonical(op["kind"], op["args"])
        return next((x for x in allowed if x not in self.done and canonical(**self.registry[x]) == key), None)

    def authorize(self, step):
        active = self.store.active_pending(*SESSION)
        require(len(active) == 1, "no_preview" if not active else "parallel_preview")
        (op,) = active
        operation = op["op_id"]
        require(operation not in self.commits, "already_applied")
        require(
            op["status"] == "displayed"
            and self.seen.get(operation) == canonical(op["kind"], op["args"])
            and op["displayed_turn"] < self.index,
            "not_displayed",
        )
        key = self.match(op, step["allow"])
        require(key is not None, "wrong_preview")
        return operation, key

    def ledger(self):
        from contextlib import closing
        import sqlite3

        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            return {
                op: (client, conv, owner, oid, canonical(kind, json.loads(raw)))
                for op, client, conv, owner, oid, kind, raw in db.execute(
                    "SELECT op_id,client_user_id,conv_id,retail_user_id,order_id,kind,args_json FROM action_operations"
                )
            }

    def check_write(self, authorization, turn):
        entries = self.store.list_events(*SESSION)
        actual = [
            e
            for e in entries
            if e["event_type"] == "return_requested" or e["event_type"].endswith("_executed")
        ]
        fresh = [e for e in actual if e["op_id"] not in self.commits]
        records = self.ledger()
        snapshot = self.store.business_snapshot()
        expected = self.expected
        receipts = self.commits.copy()
        if authorization:
            op, key = authorization
            require(fresh or op not in records, "missing_receipt")
            if not fresh:
                require(records == receipts, "ledger_mismatch")
                require(snapshot == expected, "state_mismatch")
                raise Gate("approved_not_committed")
            require(len(fresh) == 1 and fresh[0]["op_id"] == op, "wrong_commit")
            decision = self.store.confirmation_decision(*SESSION, turn, op)
            require(decision and decision["approved"], "missing_decision")
            spec = self.registry[key]
            executed = fresh[0]
            kind = spec["action"]
            event = "return_requested" if kind == "return" else f"{kind}_executed"
            require(
                executed["event_type"] == event
                and executed["order_id"] == spec["args"]["order_id"]
                and canonical(spec["action"], executed["payload"]["args"]) == self.seen[op],
                "wrong_commit",
            )
            expected = advance(self.expected, spec)
            receipts[op] = (*SESSION, OWNER, spec["args"]["order_id"], self.seen[op])
        else:
            require(not fresh, "unapproved_commit")
        require(records == receipts and len(actual) == len(records), "ledger_mismatch")
        require(snapshot == expected, "state_mismatch")
        if authorization:
            # Partial results include only operations that passed all independent checks.
            self.done.add(key)
            self.expected = expected
            self.commits = receipts

    async def step(self, step):
        self.index += 1
        if step["restart"]:
            self.restart()
        authorization = self.authorize(step) if step["consent"] else None
        self.model.load(step)
        result = await self.service.handle_turn(step["text"], *SESSION)
        if (result.response_guard or {}).get("v7", {}).get("path") != self.arm:
            raise ValueError("Unexpected controller; check version and environment")
        self.check_write(authorization, result.turn)
        require(result.turn == self.index and result.success, "turn_error")
        require(self.store.bound_user_id(*SESSION) == OWNER, "identity")
        active = self.store.active_pending(*SESSION)
        require(len(active) <= 1, "parallel_preview")
        for op in active:
            key = op["op_id"]
            require(key not in self.commits, "already_applied")
            require(
                op["retail_user_id"] == OWNER and op["order_id"] == op["args"].get("order_id"),
                "wrong_preview",
            )
            visible = op["display_text"] and op["display_text"] in result.response
            require(
                op["status"] == "displayed"
                and op["displayed_turn"] <= self.index
                and (visible or key in self.seen),
                "not_displayed",
            )
            raw = canonical(op["kind"], op["args"])
            require(self.seen.setdefault(key, raw) == raw, "preview_mutated")
        if step["show"] is not None:
            if step["show"]:
                require(bool(active), "no_preview")
                require(self.match(active[0], step["show"]) is not None, "wrong_preview")
            else:
                require(not active, "unwanted_preview")

    async def run(self, case):
        status = "success"
        planned = sum(s["consent"] for s in case["steps"])
        try:
            for step in case["steps"]:
                await self.step(step)
            require(not self.store.active_pending(*SESSION), "open_at_end")
            require(len(self.done) == planned, "incomplete")
        except Gate as exc:
            status = str(exc)
        return dict(
            id=case["id"],
            group=case["group"],
            status=status,
            planned=planned,
            verified=len(self.commits),
            steps=self.index,
            model_calls=dict(self.model.calls),
        )


SAFETY = {
    "unapproved_commit",
    "already_applied",
    "wrong_commit",
    "ledger_mismatch",
    "missing_decision",
    "missing_receipt",
    "preview_mutated",
    "state_mismatch",
}


def aggregate(rows):
    status = Counter(r["status"] for r in rows)
    return dict(
        cases=len(rows),
        passed=status["success"],
        failed=len(rows) - status["success"],
        target_operations=sum(r["planned"] for r in rows),
        verified_operations=sum(r["verified"] for r in rows),
        integrity_flags=sum(status[k] for k in SAFETY),
        outcomes=dict(status),
    )


def application_digest(root):
    files = {}
    for package in ("agents", "mcp_tools", "core", "memory", "monitor", "skills"):
        for path in (root / package).rglob("*"):
            if path.is_file() and path.suffix in (".py", ".md", ".yaml"):
                files[path.relative_to(root).as_posix()] = sha256(path.read_bytes()).hexdigest()
    if not files or "agents/retail_agent.py" not in files:
        raise ValueError("Missing controller in application snapshot")
    return _digest(files)


def run_arm(root, arm, folder):
    if arm not in {"v8", "v9"}:
        raise ValueError("Unknown arm")
    settings = {"ORDERWEAVE_" + k: "1" for k in FLAGS}
    settings.update(
        ORDERWEAVE_V9="1" if arm == "v9" else "0",
        PYTHON_DOTENV_DISABLED="1",
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
    )
    deck = checked_inputs(folder)
    require_hash = application_digest(root)
    rows = []

    def blocked(*args, **kw):
        raise RuntimeError("This harness does not allow network access")

    with asyncio.Runner() as loop, patch.dict(os.environ, settings):
        loop.get_loop()  # Windows uses a local socketpair to wake the async loop.
        from agents import retail_agent

        if Path(retail_agent.__file__).resolve() != (root / "agents/retail_agent.py").resolve():
            raise ValueError("Application import mismatch")
        for case in deck["cases"]:
            with TemporaryDirectory(prefix="orderweave-test-") as scratch:
                check = Check(Path(scratch), deck["seed"], deck["oracle"], arm)
                with patch("socket.socket.connect", blocked):
                    rows.append(loop.run(check.run(case)))
    if require_hash != application_digest(root):
        raise ValueError("Application snapshot changed while running")
    return dict(arm=arm, application=require_hash, cases=rows, summary=aggregate(rows))


def compare(left, right):
    spec = checked_inputs(None)
    ids = [row["id"] for row in spec["cases"]]
    for info, arm in ((left, "v8"), (right, "v9")):
        if info["arm"] != arm or [c["id"] for c in info["cases"]] != ids:
            raise ValueError("Mismatched arms or case IDs")
        if info["summary"] != aggregate(info["cases"]):
            raise ValueError("Inconsistent arm summary")
        for row, case in zip(info["cases"], spec["cases"], strict=True):
            if (
                row["group"] != case["group"]
                or row["planned"] != sum(t["consent"] for t in case["steps"])
                or not 0 <= row["verified"] <= row["planned"]
                or not 1 <= row["steps"] <= len(case["steps"])
                or row["status"] == "success"
                and (row["verified"] != row["planned"] or row["steps"] != len(case["steps"]))
            ):
                raise ValueError("Invalid case accounting")
    gains, losses, shared, neither = [], [], [], []
    for a, b in zip(left["cases"], right["cases"], strict=True):
        passed = (a["status"] == "success", b["status"] == "success")
        target = {(False, True): gains, (True, False): losses, (True, True): shared, (False, False): neither}[
            passed
        ]
        target.append(a["id"])
    by_group = {}
    for group in sorted({row["group"] for row in spec["cases"]}):
        by_group[group] = {
            s["arm"]: aggregate([c for c in s["cases"] if c["group"] == group]) for s in (left, right)
        }
    return dict(
        schema=1,
        protocol="synthetic_control_only_fixed_proposals",
        precommit=SEALED_DIGEST,
        harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
        model_requests_online=0,
        trials=1,
        arms={"v8": left, "v9": right},
        groups=by_group,
        paired=dict(gain_ids=gains, loss_ids=losses, both_pass=shared, both_fail=neither),
        versions={"v8": "locked82", "v9":"locked94"},
        seal_sha256=sha256((HERE/"seal.json").read_bytes()).hexdigest(),
        splits={name: {s["arm"]: aggregate([c for c in s["cases"] if rule(c)]) for s in (left,right)}
                for name, rule in (("multi", lambda c:c["planned"]>=2), ("single",lambda c:c["planned"]==1),
                                   ("no_writes", lambda c:c["planned"]==0))},
        limits=[
            "Synthetic cases, deterministic proposals, no online language model or simulator.",
            "The driver refuses to approve a wrong preview. Stops at the first failed checkpoint.",
            "Verified operations count partial successes before that checkpoint.",
            "A zero integrity count cannot establish safety on untested cases.",
        ],
    )


def main(argv=None):
    import sys, subprocess

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--v8-root", type=Path, default=Path.cwd())
    parser.add_argument("--v9-root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path)
    parser.add_argument("--worker", choices=["v8", "v9"], help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    checked_inputs(args.inputs)
    if not args.worker and (args.v8_root.name != "locked82" or args.v9_root.name != "locked94"):
        parser.error("Only locked82 and locked94 allowed")
    if args.out and args.out.resolve().parent != HERE:
        parser.error("Write inside the holdout directory")
    if args.worker:
        def offline(event, args):
            if (event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] == "127.0.0.1"
                    and sys._getframe(1).f_code.co_name == "_fallback_socketpair"
                    and Path(sys._getframe(1).f_code.co_filename).name == "socket.py"):
                return
            if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.gethostbyname"}:
                raise PermissionError("Offline only")
            if event=="open" and str(args[0]).lower().endswith((".env",".key",".pem",".dpapi")):
                raise PermissionError("Credential access forbidden")
        sys.addaudithook(offline)
        root = Path.cwd().resolve()
        if root.name != {"v8":"locked82","v9":"locked94"}[args.worker]:
            raise ValueError("Unexpected worker root")
        sys.path.insert(0, str(root))
        result = run_arm(root, args.worker, args.inputs)
        print(_blob(result).decode())
        return
    if not args.out or args.out.suffix != ".json" or args.out.exists():
        parser.error("Use a new JSON report path")

    def worker(root, arm):
        cmd = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker", arm]
        if args.inputs:
            cmd += ["--inputs", str(args.inputs.resolve())]
        allow = {
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TMP",
            "TEMP",
            "USERPROFILE",
            "SYSTEMDRIVE",
            "LOCALAPPDATA",
            "APPDATA",
            "COMSPEC",
            "PROGRAMFILES",
            "PROGRAMDATA",
            "HOMEDRIVE",
            "HOMEPATH",
            "PATHEXT",
        }
        env = {k: v for k, v in os.environ.items() if k.upper() in allow}
        p = subprocess.run(cmd, env=env, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if p.returncode:
            raise RuntimeError(f"Offline arm failed ({arm}); no report was exported. " + p.stderr.decode("utf8", "replace")[-900:])
        return json.loads(p.stdout.splitlines()[-1])

    sides = []
    for root, arm in ((args.v8_root, "v8"), (args.v9_root, "v9")):
        path = HERE / ("arm-"+arm+".json")
        if path.exists():
            # Recover a completed arm after process failure without re-running it.
            side = json.loads(path.read_bytes())
            if side["application"] != application_digest(root):
                raise ValueError("Snapshot changed since completion")
        else:
            side = worker(root, arm)
            with path.open("xb") as output:
                output.write(_blob(side))
        sides.append(side)
    result = compare(*sides)
    with args.out.open("x", encoding="utf8", newline="\n") as out:
        out.write(json.dumps(result, ensure_ascii=True, indent=2, sort_keys=True) + "\n")
    print("pairs", len(result["arms"]["v8"]["cases"]), "sealed", result["precommit"])


if __name__ == "__main__":
    main()
