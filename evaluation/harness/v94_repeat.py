"""Repeat only the two live service arms on the existing deck. Two extra runs per case.

No selection by prior result. Always run all cases. Primary checks are successes on
all three paired runs and success on the first one. These are fixed user scripts.
The initial live result was known before declaring the follow-up protocol.
"""

import argparse
import asyncio
from hashlib import sha256
import importlib.util
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def protocol():
    path = Path(__file__).with_name("v94_live.py")
    content = path.read_bytes().replace(b"\r\n", b"\n")
    if sha256(content).hexdigest() != "ac9ac368e9c163bfff73ca12d47477d52c9dea5f504df9465229c14750e402fa":
        raise ValueError("Live adapter changed")
    spec = importlib.util.spec_from_file_location("locked_service", path)
    live = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live)
    return live


def jobs(arm):
    if arm not in {"v8", "v9"}:
        raise ValueError("Invalid arm")
    for i in range(32):
        for trial in (2, 3):
            yield i, trial, f"rep94-{arm}/{i}/{trial}"


def repeat(args):
    live = protocol()
    engine = live.driver(args.sealed.resolve())
    deck = engine.checked_inputs(None)
    root = args.root.resolve()
    runs = args.runs.resolve()
    arm = args.arm
    if engine.application_digest(root) != live.APPLICATIONS[arm]:
        raise ValueError("Unexpected application")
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
    target = runs / ("rep94-" + arm)
    target.mkdir(exist_ok=False)
    secret = win32crypt.CryptUnprotectData(args.key_dpapi.read_bytes(), None, None, None, 1)[1].decode()
    db = runs / "usage.sqlite"

    async def trial(case, folder, label):
        check = engine.Check(folder, deck["seed"], deck["oracle"], arm)
        client = GLMChatClient(secret, meter=Meter(db, label, token_cap=26_000_000))
        try:
            live.bind_model(check, live.Language(client, MODEL))
            return await check.run(case)
        finally:
            await client.close()

    with asyncio.Runner() as loop:
        for i, n, label in jobs(arm):
            if live.totals(db, label):
                raise ValueError("Duplicate billed case")
            with worker_slot(runs), TemporaryDirectory(prefix="ow-repeat-") as tmp:
                row = loop.run(trial(deck["cases"][i], Path(tmp), label))
            live.write(target / f"{i}-{n}.json", dict(row=row, usage=live.totals(db, label)))
            print(i, n, row["status"], flush=True)
    if engine.application_digest(root) != live.APPLICATIONS[arm]:
        raise ValueError("Application changed")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("arm", choices=("v8", "v9"))
    for name in ("runs", "root", "sealed", "key-dpapi"):
        p.add_argument("--" + name, type=Path, required=True)
    repeat(p.parse_args())
