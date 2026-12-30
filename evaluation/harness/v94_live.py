"""Matched live-language diagnostic. The offline holdout and official scores are never overwritten.

Run each arm once with -I in separate processes. Only the normal service messages are sent.
The sealed driver's user script and scoring stay local and identical to the offline comparison.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import closing
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

DRIVER = "660eb7d77319e9500fa533c60b22ebb997e843c449c298ffcf21a108ef3dfcfe"
APPLICATIONS = dict(
    v8="c8dfb2a45340b5f60772dd5e526610186de35627cc1c0f3471052944e81247aa",
    v9="4d2f3ebde35d846b01be456983b9fc9bcedcc478b88ecc438df09c7b190fa73d",
)


def driver(folder):
    path = folder / "frozen_windows.py"
    if sha256(path.read_bytes()).hexdigest() != DRIVER:
        raise ValueError("Use byte-exact sealed Windows driver")
    spec = importlib.util.spec_from_file_location("sealed", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Language:
    """The service selects the request. Never use scripted choices, decisions or picks."""

    def __init__(self, client, name):
        self.messages = self
        self.calls = Counter()
        self.client = client
        self.name = name

    def load(self, _):
        pass

    async def create(self, model, messages, **kwargs):
        if model != self.name:
            raise ValueError("Service did not select the actual GLM model")
        payload = json.loads(messages[0]["content"])
        role = "classifier" if "pending_actions" in payload else "planner"
        if "products" in payload:
            role = "picker"
        self.calls[role] += 1
        return await self.client.create(model=self.name, messages=messages, **kwargs)


def bind_model(check, language):
    # Classifier JSON mode and scope selection depend on the actual model name,
    # not just the client. Rebind on cold starts as well as the first request.
    original = check.restart

    def restart():
        original()
        check.service.confirmation_model = check.service.plan_model = language.name

    check.model = language
    check.restart = restart
    check.restart()


def totals(db, label):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        entries = con.execute(
            "SELECT status,count(*),sum(input),sum(output) FROM usage WHERE label=? GROUP BY status",
            (label,),
        ).fetchall()
    return {k: dict(requests=n, inputs=i or 0, outputs=o or 0) for k, n, i, o in entries}


def run(args, engine):
    if not args.root or not args.key_dpapi:
        raise ValueError("Missing frozen application or DPAPI file")
    root = args.root.resolve()
    arm = args.mode
    if engine.application_digest(root) != APPLICATIONS[arm]:
        raise ValueError("Unexpected application")
    data = engine.checked_inputs(None)
    sys.path.insert(0, str(root))
    os.environ.update({"ORDERWEAVE_" + flag: "1" for flag in engine.FLAGS})
    os.environ.update(ORDERWEAVE_V9="1" if arm == "v9" else "0", PYTHON_DOTENV_DISABLED="1")
    from core.glm_chat import MODEL, GLMChatClient
    from evaluation.harness.glm_meter import Meter
    from evaluation.harness.glm_batch import worker_slot
    from agents import retail_agent
    import win32crypt

    if Path(retail_agent.__file__).resolve() != root / "agents/retail_agent.py":
        raise ValueError("Wrong application imported")
    target = args.runs / ("native94-" + arm)
    target.mkdir(exist_ok=False)
    secret = win32crypt.CryptUnprotectData(args.key_dpapi.read_bytes(), None, None, None, 1)[1].decode()
    db = args.runs / "usage.sqlite"

    async def trial(case, folder, label):
        check = engine.Check(folder, data["seed"], data["oracle"], arm)
        client = GLMChatClient(secret, meter=Meter(db, label, token_cap=26_000_000))
        try:
            bind_model(check, Language(client, MODEL))
            return await check.run(case)
        finally:
            await client.close()

    with asyncio.Runner() as loop:
        for idx, case in enumerate(data["cases"]):
            label = f"native94-{arm}/{idx}/1"
            if totals(db, label):
                raise ValueError("Do not replay billed cases")
            with worker_slot(args.runs), TemporaryDirectory(prefix="ow-matched-") as tmp:
                row = loop.run(trial(case, Path(tmp), label))
            write(target / f"{idx}.json", dict(row=row, usage=totals(db, label)))
            print(idx, row["status"], sum(row["model_calls"].values()), flush=True)
    if engine.application_digest(root) != APPLICATIONS[arm]:
        raise ValueError("Application changed")


def write(path, payload):
    with path.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(payload, stream, sort_keys=True, indent=2)
        stream.write("\n")


def paired(runs, engine):
    arms = []
    usage = {}
    for arm, digest in APPLICATIONS.items():
        folder = runs / ("native94-" + arm)
        rows = []
        cost = Counter()
        for n, _ in enumerate(engine.checked_inputs(None)["cases"]):
            result = json.loads((folder / f"{n}.json").read_bytes())
            row = result["row"]
            rows.append(row)
            ledger = totals(runs / "usage.sqlite", f"native94-{arm}/{n}/1")
            if ledger != result["usage"] or ledger.get("ok", {}).get("requests", 0) > sum(
                row["model_calls"].values()
            ):
                raise ValueError("Billing mismatch")
            cost["attempted"] += sum(row["model_calls"].values())
            for key, values in ledger.items():
                cost[key] += values["requests"]
                cost["tokens"] += values["inputs"] + values["outputs"]
        usage[arm] = dict(cost)
        arms.append(dict(arm=arm, application=digest, cases=rows, summary=engine.aggregate(rows)))
    report = engine.compare(*arms)
    report.update(
        protocol="fixed_customer_script_live_service_glm",
        model="glm-4-flashx-250414",
        usage=usage,
        model_requests_online=sum(c.get("ok", 0) for c in usage.values()),
        live_driver_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
    )
    report["limits"][
        0
    ] = "Synthetic fixed customer script, real GLM service. Same sealed deck, no live customer simulator or language judge. Not tau2."
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("v8", "v9", "pair"))
    p.add_argument("--runs", type=Path, required=True)
    p.add_argument("--sealed", type=Path, required=True)
    p.add_argument("--root", type=Path)
    p.add_argument("--key-dpapi", type=Path)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    args.runs = args.runs.resolve()
    engine = driver(args.sealed.resolve())
    if args.mode == "pair":
        write(args.out, paired(args.runs, engine))
    else:
        run(args, engine)


if __name__ == "__main__":
    main()
