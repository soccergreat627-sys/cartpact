"""Paired service diagnostics on the published fixed-customer deck.

Run with python -I -B evaluation/harness/semantic_bench.py. fingerprint,
offline and pair never load credentials. Only v10/semantic start paid workers.
The offline arm removes model proposals and uses a literal consent stub.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if __package__:
    from . import v10_live as live
else:
    sys.path.insert(0, str(HERE))
    import v10_live as live

ARMS = ("v10", "semantic")
# Two cases per family and two per staged x planned restart cell. Includes a withdrawal.
SMALL = ("Q03", "Q04", "Q11", "Q12", "Q17", "Q18", "Q21", "Q22")
# New service pins require explicit authorization and a review of the shared meter.
SERVICE_MODELS = (live.MODEL,)


def service_model(explicit=None):
    """This deck uses scripted users and deterministic checks, only the agent calls a model."""
    model = explicit or os.getenv("HARNESS_AGENT_MODEL", "").strip() or live.MODEL
    live.require(model in SERVICE_MODELS, "Unauthorized service model. Use evaluation.harness.run for other deployments.")
    return model


def panel(name):
    live.require(name in {"small", "full"}, "Unknown panel")
    engine, data = live.protocol()
    # Each call loads a fresh checked module. Extend only its route lookup:
    # the actual path is still checked on every turn, including after restarts.
    engine.PATHS["semantic"] = "semantic"
    if name == "small":
        cases = [c for c in data["cases"] if c["id"] in SMALL]
        live.same([c["id"] for c in cases], SMALL, "Missing diagnostic cases")
        data = dict(data, cases=cases)
    return engine, data


def manifest(engine, data, args, arm, model):
    live.require(arm in ARMS and model in SERVICE_MODELS, "Unknown route or service model")
    live.require(re.fullmatch(r"[a-z][a-z0-9-]{0,31}", args.experiment), "Invalid experiment name")
    base = live.manifest(engine, "v10", args.application)
    # Preserve the original driver fingerprint as well as the new adapter's.
    adapter = sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return dict(
        base, protocol="cartpact-fixed-customer-v1", arm=arm, path=arm, model=model,
        panel=args.panel, ids=[case["id"] for case in data["cases"]],
        flags=dict(base["flags"], CARTPACT_PROFILE=arm), runner_sha256=adapter,
        label=f"cp-{args.experiment}-{args.panel}-{arm}-{live.digest(model)[:12]}",
    )


def service_transport(root, model):
    """One isolated copy per pin, with the same checked origin and response guard."""
    live.require(model in SERVICE_MODELS, "Unauthorized service model")
    transport = live.module(root / "core/glm_chat.py", live.FILES["glm_chat.py"], normalize=True)
    live.require(transport.MODEL == live.MODEL, "Changed default transport pin")
    transport.MODEL = model
    return transport


def request_role(payload):
    if "pending_actions" in payload or set(payload) == {"action", "target", "message"}:
        return "classifier"
    return "picker" if "products" in payload else "planner"


class ServiceLanguage:
    """Use the actual service payload. Detect transport errors caught inside the service."""

    def __init__(self, client, model):
        self.messages = self
        self.name = model
        self.client = client
        self.calls = Counter()
        self.error = None

    async def create(self, model, messages, **kwargs):
        if self.error is not None:
            raise self.error
        try:
            live.require(model == self.name, "Service requested a different model")
            self.calls[request_role(json.loads(messages[0]["content"]))] += 1
            return await self.client.create(model=model, messages=messages, **kwargs)
        except Exception as exc:
            self.error = exc
            raise


class EmptyPlanner:
    """No goals, no product choices, no oracle access. Only literal script consent."""

    def __init__(self, arm, consent):
        self.arm = arm
        self.consent = consent

    async def create(self, *, messages, **kwargs):
        payload = json.loads(messages[0]["content"])
        if "pending_actions" in payload:
            yes = payload.get("latest_customer_message") == self.consent
            result = {"decisions": [
                dict(op_id=op["op_id"], approved=yes, reason="offline literal consent",
                     category="unconditional_approve" if yes else "ambiguous")
                for op in payload["pending_actions"]
            ]}
        elif request_role(payload) == "classifier":
            result = {"intent": "uncertain", "quote": "", "order_id": "", "address": {}}
        elif "products" in payload or set(payload) == {"customer"}:
            result = {}
        elif self.arm == "semantic":
            result = {"tasks": [], "intent": "clarify"}
        else:
            result = {"goals": [], "discuss": ""}
        return SimpleNamespace(content=[{"type": "text", "text": json.dumps(result)}],
                               stop_reason="end_turn")


async def trial(engine, data, case, meta, folder, client):
    adapter = live.helper("v94_live.py")
    check = engine.Check(folder, data["seed"], data["oracle"], meta["arm"])
    language = ServiceLanguage(client, meta["model"])
    adapter.bind_model(check, language)
    row = await check.run(case)
    if language.error is not None:
        raise language.error
    live.same(dict(language.calls), row["model_calls"], "Wrong service call count")
    return row


def run_one(args, engine, data, meta, label):
    """Only a paid worker enters this function, after validating the snapshot."""
    import win32crypt

    with TemporaryDirectory(prefix="cp-service-") as tmp:
        folder = Path(tmp)
        live.runtime(engine, args.root, meta, folder)
        glm = service_transport(args.root, meta["model"])
        meter = live.helper("glm_meter.py").Meter(args.runs / "usage.sqlite", label, token_cap=live.CAP)
        key = win32crypt.CryptUnprotectData(args.key_dpapi.read_bytes(), None, None, None, 1)[1].decode()
        client = glm.GLMChatClient(key, meter=meter)
        del key
        with asyncio.Runner() as loop:
            try:
                return loop.run(trial(engine, data, data["cases"][args.index], meta, folder, client))
            finally:
                loop.run(client.close())


def worker(args, engine, data, meta):
    """Resume only failed infrastructure attempts. A scored case can never be resampled."""
    i = args.index
    live.require(0 <= i < len(data["cases"]), "Invalid case index")
    case = data["cases"][i]
    dest = live.target(args.runs, meta)
    folder = dest / str(i)
    folder.mkdir(exist_ok=True)
    live.require(not folder.is_symlink() and folder.resolve().parent == dest, "Bad case directory")
    prefix = f"{meta['label']}/{i}"
    with live.case_lock(folder), live.helper("glm_batch.py").worker_slot(args.runs):
        past = live.history(engine, case, meta, i, folder, live.meter(args.runs, prefix), recover=True)
        if past and "row" in past[-1]:
            return 0
        live.require(not past or past[-1]["retryable"], "Previous attempt was fatal")
        live.require(len(past) <= args.retries, "Retry limit reached")
        n = len(past) + 1
        label = f"{prefix}/{n}"
        header = dict(label=label, manifest_sha256=live.digest(meta), case_id=case["id"],
                      previous=live.digest(past[-1]) if past else None)
        live.publish(folder / f"{n}.start.json", header)
        try:
            row = run_one(args, engine, data, meta, label)
        except Exception as exc:
            retry = live.transient(exc)
            live.receipt(folder, n, header, live.meter(args.runs, prefix).get(label, {}),
                         error="transient" if retry else "fatal", retryable=retry)
            return live.TRANSIENT if retry else 1
        cost = live.meter(args.runs, prefix).get(label, {})
        live.receipt(folder, n, header, cost, row=row)
        engine._check_row(row, case)
        live.validate_calls(row, cost)
    return 0


def launch(args, index):
    command = [
        sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "_worker",
        "--arm", args.mode, "--index", str(index), "--application", args.application,
        "--runs", str(args.runs), "--root", str(args.root), "--key-dpapi", str(args.key_dpapi),
        "--panel", args.panel, "--experiment", args.experiment, "--service-model", args.service_model,
        "--retries", str(args.retries),
    ]
    for _ in range(args.retries + 1):
        try:
            code = subprocess.run(
                command, env=live.isolated_env(os.environ), timeout=1050, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            ).returncode
        except subprocess.TimeoutExpired:
            code = live.TRANSIENT
        if code != live.TRANSIENT:
            break
    return code == 0


def batch(args, engine, data, meta):
    live.application(engine, args.root, args.application)
    live.require(args.key_dpapi.is_file(), "Missing encrypted credential")
    live.meter(args.runs, meta["label"])
    live.target(args.runs, meta, create=True)
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        pending = [pool.submit(launch, args, i) for i in range(len(data["cases"]))]
        for case, future in zip(data["cases"], pending, strict=True):
            if not future.result():
                for job in pending:
                    job.cancel()
                raise RuntimeError("Incomplete batch at " + case["id"] + ". Check local attempt receipts.")
            print(args.mode, case["id"], "recorded", flush=True)
    live.application(engine, args.root, args.application)
    side, usage, _ = live.collect(engine, data, args.runs, meta)
    print(args.mode, side["summary"], usage)

def compare(engine, data, sides, *, online):
    left, right = sides.values()
    ids = [case["id"] for case in data["cases"]]
    for side in (left, right):
        live.same([row["id"] for row in side["cases"]], ids, "Different case selections")
        for row, case in zip(side["cases"], data["cases"], strict=True):
            engine._check_row(row, case)
        live.same(engine.aggregate(side["cases"]), side["summary"], "Changed summary")
    live.same(left["application"], right["application"], "Different application snapshots")
    paired = {k: [] for k in ("gain_ids", "loss_ids", "both_pass", "both_fail")}
    for x, y in zip(left["cases"], right["cases"], strict=True):
        before, after = x["status"] == "success", y["status"] == "success"
        if before == after:
            key = "both_pass" if before else "both_fail"
        else:
            key = "gain_ids" if after else "loss_ids"
        paired[key].append(x["id"])
    groups = {
        group: {name: engine.aggregate([r for r in side["cases"] if r["group"] == group])
                for name, side in sides.items()}
        for group in sorted({c["group"] for c in data["cases"]})
    }
    return dict(
        schema=1, protocol="live_service" if online else "offline_empty_planner",
        case_ids=ids, arms=sides, paired=paired, groups=groups,
        seal_sha256=live.SEAL_SHA, precommit=engine.SEALED_DIGEST,
        limits=[
            "Seen synthetic scripts, conditional customer responses and local transaction checks.",
            "No user model, language judge or free dialogue. Only reached checkpoints are tested.",
            "One first trial per case. A small panel is diagnostic only.",
        ],
    )


def paired(args, engine, data):
    # Change either the route or the service model, never both in a single contrast.
    if args.against_model:
        live.require(args.against_model != args.service_model, "Choose two different service pins")
        configs = [(model, args.route, model) for model in (args.against_model, args.service_model)]
    else:
        configs = [(arm, arm, args.service_model) for arm in ARMS]
    sides, usage, evidence = {}, {}, {}
    for key, arm, model in configs:
        meta = manifest(engine, data, args, arm, model)
        sides[key], usage[key], evidence[key] = live.collect(engine, data, args.runs, meta)
        sides[key]["model"] = model
    report = compare(engine, data, sides, online=True)
    report.update(usage=usage, evidence=evidence, order=list(sides),
                  model_requests_online=sum(v["total_usage"]["ok"] for v in evidence.values()))
    return report


def dry_arm(args, engine, data, arm):
    meta = manifest(engine, data, args, arm, live.MODEL)
    rows = []
    client = EmptyPlanner(arm, engine.CONSENT)
    with TemporaryDirectory(prefix="cp-offline-") as tmp, asyncio.Runner() as loop:
        live.runtime(engine, args.root, meta, Path(tmp))
        for case in data["cases"]:
            with TemporaryDirectory(dir=tmp) as folder:
                row = loop.run(trial(engine, data, case, meta, Path(folder), client))
                engine._check_row(row, case)
                rows.append(row)
    live.application(engine, args.root, args.application)
    return dict(arm=arm, application=args.application, cases=rows, summary=engine.aggregate(rows))


def offline(args, engine, data):
    args.application = live.application(engine, args.root)
    sides = {}
    with TemporaryDirectory(prefix="cp-dry-") as temp:
        for arm in ARMS:
            path = Path(temp) / (arm + ".json")
            subprocess.run([
                sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "_dry",
                "--root", str(args.root), "--application", args.application,
                "--panel", args.panel, "--arm", arm, "--out", str(path),
            ], check=True, env=live.isolated_env(os.environ))
            sides[arm] = live.read(path)
    report = compare(engine, data, sides, online=False)
    report.update(model_requests_online=0, order=list(ARMS))
    report["limits"].append("Empty model proposals and picker, literal yes only. Does not measure a model.")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("fingerprint").add_argument("--root", type=Path, default=ROOT)
    for name in ("offline", "_dry", "pair", *ARMS, "_worker"):
        sub = modes.add_parser(name)
        sub.add_argument("--panel", choices=("small", "full"), default="small")
        if name != "pair":
            sub.add_argument("--root", type=Path, default=ROOT)
        if name != "offline":
            sub.add_argument("--application", required=True)
        if name in ("offline", "_dry", "pair"):
            sub.add_argument("--out", type=Path, required=True)
        if name in ("_dry", "_worker"):
            sub.add_argument("--arm", choices=ARMS, required=True)
        if name in ("offline", "_dry"):
            sub.set_defaults(experiment="offline")
            continue
        sub.add_argument("--experiment", required=True)
        sub.add_argument("--runs", type=Path, required=True)
        sub.add_argument("--service-model", choices=SERVICE_MODELS, help="Defaults to HARNESS_AGENT_MODEL or the fixed pin")
        if name == "pair":
            sub.add_argument("--against-model", choices=SERVICE_MODELS)
            sub.add_argument("--route", choices=ARMS, default="semantic", help="Used for model contrasts")
            continue
        sub.add_argument("--key-dpapi", type=Path, required=True)
        sub.add_argument("--retries", type=int, default=0, choices=range(live.MAX_ATTEMPTS))
        if name == "_worker":
            sub.add_argument("--index", type=int, required=True)
        else:
            sub.add_argument("--parallel", type=int, default=1, choices=range(1, 6))
    args = parser.parse_args(argv)
    if hasattr(args, "service_model"):
        args.service_model = service_model(args.service_model)
    live.require(sys.flags.isolated and sys.dont_write_bytecode, "Run with python -I -B")
    for key, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, key, value.resolve())
    if args.mode == "fingerprint":
        print(live.application(live.protocol()[0], args.root))
        return 0
    engine, data = panel(args.panel)
    if args.mode in ("offline", "_dry", "pair"):
        live.require(not args.out.exists() and args.out.suffix == ".json"
                     and not args.out.is_relative_to(live.SEALED), "Choose a new JSON outside the fixture")
        if args.mode == "_dry":
            live.publish(args.out, dry_arm(args, engine, data, args.arm))
            return 0
        report = offline(args, engine, data) if args.mode == "offline" else paired(args, engine, data)
        report["panel"] = args.panel
        live.publish(args.out, report)
        print(report["protocol"], "online requests:", report["model_requests_online"])
        for name in report["order"]:
            print(name, report["arms"][name]["summary"])
        print("paired", report["paired"])
        return 0
    arm = args.arm if args.mode == "_worker" else args.mode
    meta = manifest(engine, data, args, arm, args.service_model)
    if args.mode == "_worker":
        return worker(args, engine, data, meta)
    batch(args, engine, data, meta)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
