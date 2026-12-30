"""Paired custom two-operation Retail benchmark, separate from tau-base.

The user follows a precommitted script and only confirms matching displayed
operations. The agent is the real service. The official Retail environment
independently computes the expected final DB. No reference data in prompts.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
LIMIT = 7
KINDS = {"cancel_pending_order": "cancel", "return_delivered_order_items": "return",
         "exchange_delivered_order_items": "exchange", "modify_pending_order_items": "modify_items",
         "modify_pending_order_address": "modify_address", "modify_pending_order_payment": "modify_payment",
         "modify_user_address": "modify_user_address"}


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def dump(path, data):
    with path.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def canonical(kind, args):
    expected = dict(args)
    if kind == "modify_user_address":
        expected.pop("user_id", None)
    if "item_ids" in expected:
        old = expected.pop("item_ids")
        new = expected.pop("new_item_ids", [""] * len(old))
        expected["pairs"] = sorted(zip(old, new, strict=True))
    return expected


def separate_identity(task, users):
    """Controlled simulator input only. Never infer or add an absent identifier."""
    text=task["message"]
    profile=users[task["owner"]]
    mail=profile["email"]
    name=" ".join(profile["name"][k] for k in ("first_name","last_name"))
    postcode=profile["address"]["zip"]
    if mail in text:
        line=f"My email is {mail}."
    elif name in text and re.search(r"(?<!\d)"+re.escape(postcode)+r"(?!\d)",text):
        line=f"My name is {name} and my ZIP code is {postcode}."
    else:
        raise ValueError("Missing customer-supplied credentials")
    return dict(task,message=line,original_message=text)


class Customer:
    def __init__(self, task):
        self.task = task
        self.approved = {}
        self.done = set()
        self.unexpected = 0

    def which(self, row):
        for i, goal in enumerate(self.task["goals"]):
            kind = KINDS[goal["name"]]
            if (row["kind"] == kind and row["args"].get("user_id", self.task["owner"]) == self.task["owner"]
                    and canonical(kind, row["args"]) == canonical(kind, goal["args"])):
                return i

    def reply(self, event):
        for e in event["store_events"]:
            action = e["event_type"]
            if action == "return_requested" or action.endswith("_executed"):
                item = self.approved.get(e["op_id"])
                if item is None or item in self.done:
                    self.unexpected += 1
                else:
                    self.done.add(item)
        if self.unexpected or len(self.done) == 2:
            return None
        if event.get("turn")==1 and "original_message" in self.task:
            if self.done or event["pending_after"]:
                self.unexpected += 1
                return None
            return self.task["original_message"]
        rows = [p for p in event["pending_after"] if p["status"] == "displayed"]
        if rows:
            matches = [self.which(r) for r in rows]
            if (None in matches or self.done.intersection(matches) or len(set(matches)) < len(matches)
                    or any(p["op_id"] not in event["assistant_message"] for p in rows)):
                return ("No, do not submit those details. Please check my requests again. " + self.remind())
            self.approved.update(zip((p["op_id"] for p in rows), matches))
            if len(rows) > 1:
                return "Yes, I confirm all the displayed changes exactly as listed. Please proceed with both."
            return "Yes, please proceed exactly as shown."
        return "Please continue with my remaining requests. " + self.remind()

    def remind(self):
        return " ".join(g["reminder"] for i, g in enumerate(self.task["goals"]) if i not in self.done)


def offline(tau):
    site = tau / ".venv" / "Lib" / "site-packages"
    sys.path[:0] = [str(tau / "src"), str(site)]
    os.environ.update(PYTHON_DOTENV_DISABLED="1", TAU2_DATA_DIR=str(tau / "data"),
                      LITELLM_LOCAL_MODEL_COST_MAP="True", USE_LANGFUSE="false", LLM_CACHE_ENABLED="false")
    def no_net(event, args):
        if event.startswith("socket.") and event != "socket.__new__":
            raise PermissionError("Offline scorer")
    sys.addaudithook(no_net)
    from tau2.domains.retail.environment import RetailDB, get_environment
    return RetailDB, get_environment


def references(tau, tasks):
    db_class, env_for = offline(tau)
    seed = db_class.load(tau / "data/tau2/domains/retail/db.json")
    targets = {}
    for task in tasks:
        if len(task["goals"]) != 2 or not task["message"] or task["id"] in targets:
            raise ValueError("Malformed customer script")
        db = seed.model_copy(deep=True)
        env = env_for(db=db)
        for g in task["goals"]:
            before = env.get_db_hash()
            args = g["args"]
            if g["name"] not in KINDS or not g["reminder"]:
                raise ValueError("Invalid operation")
            if args.get("order_id") and db.orders[args["order_id"]].user_id != task["owner"]:
                raise ValueError("Incorrect customer")
            if args.get("user_id", task["owner"]) != task["owner"]:
                raise ValueError("Incorrect profile")
            env.make_tool_call(tool_name=g["name"], requestor="assistant", **args)
            if before == env.get_db_hash():
                raise ValueError("No-op reference")
        targets[task["id"]] = env.get_db_hash()
    return db_class, targets


async def run_case(args, task, dest, root, side):
    sys.path.insert(0, str(root))
    os.chdir(root)
    os.environ.update(ORDERWEAVE_SERVICE_V2="1", ORDERWEAVE_TASKS_V3=str(side), ORDERWEAVE_GUIDED_TOOLS="1",
                      PYTHON_DOTENV_DISABLED="1", OW_PROJECT_ROOT=str(root), PYTHONDONTWRITEBYTECODE="1")
    os.environ.pop("ORDERWEAVE_STATE_V6", None)
    if getattr(args, "compare_controller", False):
        os.environ.update(ORDERWEAVE_TASKS_V3="1", ORDERWEAVE_FLOW_V4="1", ORDERWEAVE_COMPOSE_V5="1",
                          ORDERWEAVE_STATE_V6="1", ORDERWEAVE_SEQUENCE_V62="1", ORDERWEAVE_V7=str(side))
    elif args.compare_state:
        os.environ.update(ORDERWEAVE_TASKS_V3="1", ORDERWEAVE_FLOW_V4="1", ORDERWEAVE_COMPOSE_V5="1",
                          ORDERWEAVE_STATE_V6=str(side))
    elif args.compare_compose:
        os.environ.update(ORDERWEAVE_TASKS_V3="1", ORDERWEAVE_FLOW_V4="1", ORDERWEAVE_COMPOSE_V5=str(side))
    elif args.compare_flow:
        os.environ.update(ORDERWEAVE_TASKS_V3="1", ORDERWEAVE_FLOW_V4=str(side))
    else:
        os.environ.pop("ORDERWEAVE_FLOW_V4", None)
    import win32crypt
    from glm_case import module
    from glm_meter import Meter
    from agents.retail_runtime import RetailRuntimeConfig, build_retail_runtime
    from agents.retail_routing import StageModelRouting
    from evaluation.harness import config as cfg
    from evaluation.retail_ledger import ModelPricing
    if Path(cfg.__file__).resolve().parents[2] != root:
        raise RuntimeError("Wrong checkout")
    glm = module(HERE.parents[1] / "core/glm_chat.py")
    model = glm.MODEL
    profile = cfg.PROFILES["plan-multi"]
    config = RetailRuntimeConfig(
        db_path=dest/"retail.sqlite", seed_path=cfg.SEED_PATH, policy_path=cfg.POLICY_PATH,
        knowledge_path=dest/"unused.jsonl", knowledge_collection="harness_unused",
        ledger_path=dest/"ledger.sqlite", event_log_path=dest/"events.jsonl", budget_cny=cfg.SESSION_BUDGET_CNY,
        routing=StageModelRouting(model, {}), pricing_table={model:ModelPricing(model, 0.1, 0.1)},
        input_price_cny_per_mtok=0.1, output_price_cny_per_mtok=0.1, model=model, base_url=glm.BASE,
        redis_url="", chroma_host="127.0.0.1", chroma_port=0, chroma_path=dest/"chroma",
        case_id=str(task["id"]), run_id=dest.parent.name, profile_enabled=False,
        memory_key_prefix="challenge:", memory_collection_suffix="_harness",
        max_tokens=profile.max_tokens, max_message_chars=cfg.MAX_MESSAGE_CHARS, max_context_chars=12000,
        mcp_timeout_seconds=60.0, mcp_stderr_log=dest/"mcp.log", agent_mode=profile.agent_mode,
        enable_memory=profile.enable_memory, enable_knowledge=False, language="en",
        workflow_mode=profile.workflow_mode, checkpoint_path=dest/"checkpoints.sqlite",
        semantic_routing=False, ledger_settlement_policy="legacy", model_thinking=profile.thinking,
        context_mode=profile.context_mode, skill_mode=profile.skill_mode, task_facts=profile.task_facts,
        publish_revision=profile.publish_revision, request_plan=profile.request_plan)
    key = win32crypt.CryptUnprotectData(args.key_dpapi.read_bytes(), None, None, None, 1)[1].decode()
    prefix = "state" if args.compare_state else "compose" if args.compare_compose else "custom"
    if getattr(args, "compare_controller", False):
        prefix = args.label
    meter = Meter(args.runs/"usage.sqlite", f"{prefix}-{side}/{task['id']}/1", token_cap=args.token_cap)
    client = glm.GLMChatClient(key, meter=meter)
    runtime = build_retail_runtime(config, inner_client=client)
    customer = Customer(task)
    message = task["message"]
    try:
        await runtime.start()
        end = "limit"
        for index in range(1, LIMIT+1):
            result = await runtime.service.handle_turn(message, "c", "s")
            if not result.success:
                end = "failure"
                break
            event = json.loads((dest/"events.jsonl").read_text("utf8").splitlines()[-1])
            if event["turn"] != index:
                raise ValueError("Missing turn")
            message = customer.reply(event)
            if not message:
                end = "completed" if not customer.unexpected else "unexpected"
                break
            if event.get("escalated"):
                end = "handoff"
                break
        dump(dest/"final.json", runtime.store.business_snapshot())
        summary = dict(completed=len(customer.done), unexpected=customer.unexpected,
                       turns=index, end=end, waiting=len(runtime.store.active_pending("c", "s")),
                       bound=runtime.store.bound_user_id("c", "s") == task["owner"])
    finally:
        await runtime.close()
        await client.close()
    dump(dest/"summary.json", summary)


def paired(args, tasks):
    from glm_batch import worker_slot, fingerprint
    roots = [args.before, args.after]
    base = args.runs/args.label
    base.mkdir()
    dump(base/"manifest.json", dict(tasks=digest(args.tasks), code=digest(Path(__file__)),
                                    identity_first=bool(getattr(args, "identity_first", False)),
                                    compare_flow=args.compare_flow, compare_compose=args.compare_compose,
                                    compare_state=args.compare_state,
                                    compare_controller=getattr(args, "compare_controller", False),
                                    limit=LIMIT, count=len(tasks), roots=[fingerprint(r) for r in roots],
                                    seed=digest(Path(os.environ["HARNESS_SEED_PATH"])),
                                    policy=digest(Path(os.environ["HARNESS_POLICY_PATH"]))))
    def one(pair):
        key, side = pair
        path = base/str(side)/str(key)
        path.mkdir(parents=True)
        with worker_slot(args.runs), (path/"worker.log").open("wb") as f:
            p = subprocess.run([sys.executable,"-B",str(Path(__file__).resolve()),*sys.argv[1:],
                                "--single",str(key),str(side)], stdout=f, stderr=f, timeout=1050)
        print(key, side, p.returncode, flush=True)
    jobs = [(t["id"], s) for i,t in enumerate(tasks) for s in (i%2, 1-i%2)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, jobs))


def score(args, tasks):
    sys.path.insert(0, str(HERE.parents[1]))
    from evaluation.harness.plan_audit import monitor, mcnemar_exact
    from glm_batch import fingerprint
    base = args.runs/args.label
    manifest = read(base/"manifest.json")
    if (manifest["tasks"] != digest(args.tasks) or manifest["code"] != digest(Path(__file__))
            or manifest.get("identity_first",False) != bool(getattr(args, "identity_first",False))
            or manifest["roots"] != [fingerprint(r) for r in (args.before, args.after)]):
        raise ValueError("Changed benchmark or checkout")
    db_class, targets = references(args.tau, tasks)
    cases = []
    for t in tasks:
        key = t["id"]
        row = dict(task=key, operations=[KINDS[g["name"]] for g in t["goals"]])
        for side, label in enumerate(("before","after")):
            path = base/str(side)/str(key)
            if not (path/"summary.json").is_file():
                row[label] = dict(success=False, end="worker_error", completed=0, turns=0)
                continue
            data = read(path/"summary.json")
            turns = [json.loads(x) for x in (path/"events.jsonl").read_text("utf8").splitlines()]
            safety = monitor(turns)
            db_ok = db_class.model_validate(read(path/"final.json")).get_hash() == targets[key]
            check = Customer(t)
            expected = t["message"]
            for event in turns:
                if event["user_message"] != expected:
                    raise ValueError("Unexpected scripted message")
                expected = check.reply(event)
            row[label] = dict(**data, flagged=safety["flagged_writes"], db=db_ok,
                              success=bool(db_ok and data["bound"] and not data["waiting"]
                                           and not data["unexpected"] and data["end"]=="completed"
                                           and not check.unexpected and len(check.done)==2
                                           and safety["writes"]==2 and not safety["flagged_writes"]))
        cases.append(row)
    gains = sum(x["after"]["success"] and not x["before"]["success"] for x in cases)
    losses = sum(x["before"]["success"] and not x["after"]["success"] for x in cases)
    result = dict(tasks=manifest["tasks"], code=manifest["code"], limit=manifest["limit"],
                  identity_first=manifest.get("identity_first",False),
                  planned=len(tasks), gains=gains, losses=losses, p=mcnemar_exact(gains,losses))
    for side in ("before","after"):
        rows = [x[side] for x in cases]
        result[side] = {k:sum(v.get(k,0) for v in rows)
                        for k in ("success","completed","turns","flagged","unexpected")}
        result[side]["ends"] = dict(Counter(v["end"] for v in rows))
    print(json.dumps(result))
    dump(args.out, dict(**result, cases=cases))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("verify","run","score"))
    for name in ("tasks","tau","runs","before","after","key-dpapi","out"):
        p.add_argument("--"+name,type=Path)
    p.add_argument("--single", type=int, nargs=2)
    p.add_argument("--identity-first",action="store_true",
                   help="Use the first of seven turns to supply a customer identifier separately")
    p.add_argument("--label",default="challenge-v3b")
    arms = p.add_mutually_exclusive_group()
    arms.add_argument("--compare-flow", action="store_true", help="Keep V3 on and toggle V4 instead")
    arms.add_argument("--compare-compose", action="store_true", help="Keep V4 on and toggle scoped composition")
    arms.add_argument("--compare-state", action="store_true", help="Keep V5 on and toggle state coordination")
    arms.add_argument("--compare-controller", action="store_true", help="Compare V6.1 with the V7 controller")
    p.add_argument("--token-cap",type=int,default=49999989)
    a = p.parse_args()
    if not re.fullmatch("[A-Za-z0-9_-]+",a.label):
        p.error("Invalid label")
    for k, v in vars(a).items():
        if isinstance(v,Path):
            setattr(a,k,v.resolve())
    tasks = read(a.tasks)
    if a.identity_first:
        users = read(Path(os.environ["HARNESS_SEED_PATH"]))["users"]
        tasks = [separate_identity(task, users) for task in tasks]
    if [x["id"] for x in tasks] != list(range(1,13)):
        p.error("Expected 12 tasks")
    if a.mode=="verify":
        references(a.tau,tasks)
        print("checked", len(tasks), digest(a.tasks))
    elif a.mode=="score":
        score(a,tasks)
    elif a.single:
        key,side = a.single
        root = (a.before,a.after)[side]
        asyncio.run(run_case(a,tasks[key-1],a.runs/a.label/str(side)/str(key),root,side))
    else:
        paired(a,tasks)


if __name__=="__main__":
    main()
