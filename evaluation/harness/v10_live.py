"""Run or resume first-trial live service comparisons on the sealed 24-case holdout.

Use python -I -B evaluation/harness/v10_live.py --help. Only v94/v10 start
workers. Fingerprinting and pairing are offline and need no credentials.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from types import ModuleType

HERE = Path(__file__).resolve().parent
SEALED = HERE.parent / "fixtures" / "v10_holdout"
SEAL_SHA = "40c69ec8f4b164590b94da9b26b5b3f64b8a1e3ecfae218058653a77bc979569"
V94 = "4d2f3ebde35d846b01be456983b9fc9bcedcc478b88ecc438df09c7b190fa73d"
MODEL = "glm-4-flashx-250414"
CAP = 26_000_000
MAX_ATTEMPTS = 3
ARMS = ("v94", "v10")
TRANSIENT = 75
FILES = {
    "v94_live.py": "ac9ac368e9c163bfff73ca12d47477d52c9dea5f504df9465229c14750e402fa",
    "glm_meter.py": "e80fc5ff0bcdee4554bbd0f5dc6d06a04c26fd51cafb824970ebdb19baaef7c0",
    "glm_batch.py": "6cde406e036c34a14ea16e9b0485aaae8934c698bc76ab2767d107a3462e9f59",
    "glm_chat.py": "cdeb301fb3b728d3b2967cadbea5884a94e5688c569e87b317990219815dce8d",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(obj):
    return sha256(canonical(obj)).hexdigest()


def same(actual, expected, message):
    require(canonical(actual) == canonical(expected), message)


def read(path):
    require(path.is_file() and not path.is_symlink(), "Missing or linked evidence")
    return json.loads(path.read_bytes())


def publish(path, value):
    """Publish a complete record exactly once. A crash cannot truncate the result."""
    with NamedTemporaryFile(dir=path.parent, delete=False, prefix=".writing-") as tmp:
        tmp.write(json.dumps(value, sort_keys=True, indent=2, allow_nan=False).encode() + b"\n")
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.link(tmp.name, path)
    finally:
        Path(tmp.name).unlink()


def checked_bytes(path, expected, *, normalize=False):
    require(path.is_file() and not path.is_symlink(), "Missing or linked driver")
    raw = path.read_bytes()
    if normalize:
        raw = raw.replace(b"\r\n", b"\n")
    require(sha256(raw).hexdigest() == expected, "Different driver or fixture: " + path.name)
    return raw


def module(path, expected, *, normalize=False):
    raw = checked_bytes(path, expected, normalize=normalize)
    loaded = ModuleType("held10_" + path.stem)
    loaded.__file__ = str(path)
    exec(compile(raw, str(path), "exec"), loaded.__dict__)
    return loaded


def protocol(folder=SEALED):
    seal = json.loads(checked_bytes(folder / "seal.json", SEAL_SHA))
    for name, expected in seal["artifacts"].items():
        checked_bytes(folder / name, expected)
    engine = module(folder / "frozen.py", seal["artifacts"]["frozen.py"])
    same(engine.PATHS, {"v94": "v9", "v10": "v10"}, "Wrong route contract")
    return engine, engine.checked_inputs(None)


def helper(name):
    return module(HERE / name, FILES[name], normalize=True)


def application(engine, root, expected=None):
    for package in ("agents", "mcp_tools", "core", "memory", "monitor", "skills"):
        src = root / package
        require(src.is_dir() and not src.is_symlink()
                and not any(p.is_symlink() for p in src.rglob("*")), "Incomplete or linked application")
    checked_bytes(root / "core" / "glm_chat.py", FILES["glm_chat.py"], normalize=True)
    actual = engine.application_digest(root)
    require(expected is None or actual == expected, "Unexpected application snapshot")
    return actual


def manifest(engine, arm, app):
    require(arm in ARMS and isinstance(app, str) and re.fullmatch("[0-9a-f]{64}", app)
            and (app == V94) == (arm == "v94"), "Unknown arm or wrong application")
    flags = {f"ORDERWEAVE_{k}": "1" for k in engine.FLAGS}
    if arm == "v10":
        flags["ORDERWEAVE_V10"] = "1"
    return dict(schema=1, arm=arm, application=app, path=engine.PATHS[arm], flags=flags,
                model=MODEL, label="held10-" + arm, trials=1, token_cap=CAP, files=dict(FILES),
                precommit=engine.SEALED_DIGEST, seal_sha256=SEAL_SHA,
                adapter_sha256=sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest())


def target(runs, meta, *, create=False):
    folder = runs / meta["label"]
    if create:
        folder.mkdir(exist_ok=True)
    require(folder.is_dir() and folder.resolve().parent == runs and not folder.is_symlink(),
            "Missing or invalid evidence directory")
    path = folder / "manifest.json"
    if create and not path.exists():
        require(not list(folder.glob("[0-9]*")), "Existing trials without manifest")
        try:
            publish(path, meta)
        except FileExistsError:
            pass
    same(read(path), meta, "Run configuration changed")
    return folder


def meter(runs, prefix):
    """Only read this experiment's labels, never the neighboring credential store."""
    path = runs / "usage.sqlite"
    require(path.is_file() and not path.is_symlink(), "Use the existing shared usage.sqlite")
    ledger = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)) as db:
        db.execute("BEGIN")
        same(db.execute("SELECT id, cap FROM settings").fetchall(), [(1, CAP)], "Wrong shared token limit")
        sql = "SELECT label,status,input,output,reserved,done FROM usage WHERE label LIKE ?"
        for label, status, inp, out, reserve, done in db.execute(sql, (prefix + "/%",)):
            if status == "ok":
                require(done is not None and type(inp) is type(out) is int and inp > 0 and out >= 0
                        and inp + out == reserve <= 150_000, "Invalid settled request")
            elif status == "reserved":
                require(done is inp is out is None and reserve == 150_000, "Invalid retained reservation")
            else:
                require(re.fullmatch(r"[345][0-9]{2}", status) and done is not None and inp == out == 0
                        and reserve == (0 if status == "429" else 150_000), "Invalid failed request")
            count = ledger.setdefault(label, {}).setdefault(status, dict(requests=0, inputs=0, outputs=0))
            count["requests"] += 1
            count["inputs"] += inp or 0
            count["outputs"] += out or 0
    return ledger


def bill(entries):
    counts = Counter(tokens=0, ok=0)
    for entry in entries:
        for status, record in entry.items():
            counts[status] += record["requests"]
            counts["tokens"] += record["inputs"] + record["outputs"]
    return counts


def validate_calls(row, cost):
    logical = sum(row["model_calls"].values())
    requests = sum(v["requests"] for v in cost.values())
    retries = cost.get("429", {}).get("requests", 0)
    require(requests - retries <= logical <= requests <= 4 * logical, "Model calls disagree with meter")


def receipt(folder, n, header, cost, **payload):
    result = dict(**payload, start_sha256=digest(header), usage=cost)
    publish(folder / f"{n}.end.json", dict(result=result, sha256=digest(result)))


def history(engine, case, meta, index, folder, ledger, *, recover=False):
    """Only an interrupted worker or a transient failure without a row may be retried."""
    prefix = f"{meta['label']}/{index}"
    labels = {k for k in ledger if k.startswith(prefix + "/")}
    files = {p.name for p in folder.iterdir() if not p.name.startswith(".writing-") and p.name != ".worker.lock"}
    entries = []
    for n in range(1, MAX_ATTEMPTS + 1):
        label = f"{prefix}/{n}"
        start, end = f"{n}.start.json", f"{n}.end.json"
        if start not in files:
            break
        require(not entries or entries[-1].get("retryable") is True, "Extra attempt after final trial")
        header = dict(label=label, manifest_sha256=digest(meta), case_id=case["id"],
                      previous=digest(entries[-1]) if entries else None)
        same(read(folder / start), header, "Wrong attempt chain")
        files.remove(start)
        cost = ledger.get(label, {})
        labels.discard(label)
        if end not in files:
            require(recover and not files and not labels, "Unfinished first-trial evidence")
            receipt(folder, n, header, cost, error="interrupted", retryable=True)
        else:
            files.remove(end)
        record = read(folder / end)
        value = record["result"]
        same(record, dict(result=value, sha256=digest(value)), "Changed attempt receipt")
        same(value["usage"], cost, "Changed billing evidence")
        require(value["start_sha256"] == digest(header), "Different trial header")
        if "row" in value:
            require(set(value) == {"row", "usage", "start_sha256"}, "Ambiguous completed trial")
            engine._check_row(value["row"], case)
            validate_calls(value["row"], cost)
        else:
            require(set(value) == {"error", "retryable", "usage", "start_sha256"}
                    and value["error"] in {"interrupted", "transient", "fatal"}
                    and value["retryable"] is (value["error"] != "fatal"), "Invalid failure receipt")
        entries.append(value)
    require(not files and not labels, "Extra records or billing outside the first trial")
    return entries


@contextmanager
def case_lock(folder):
    """OS releases the per-case lease on termination. Orphaned starts are preserved."""
    with (folder / ".worker.lock").open("a+b") as lease:
        lease.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(lease.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def isolated_env(env):
    return {k: v for k, v in env.items()
            if not k.upper().startswith(("CARTPACT_", "ORDERWEAVE_", "HARNESS_", "PYTHONPATH"))
            and not any(s in k.upper() for s in ("TOKEN", "API_KEY", "PASSWORD", "SECRET"))}


def configure(meta):
    for k in set(os.environ) - set(isolated_env(os.environ)):
        del os.environ[k]
    os.environ.update(meta["flags"], PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1",
                      TRANSFORMERS_OFFLINE="1", LITELLM_LOCAL_MODEL_COST_MAP="True")


def runtime(engine, root, meta, temp):
    require(sys.flags.isolated and sys.dont_write_bytecode, "Use a clean -I -B worker")
    application(engine, root, meta["application"])
    configure(meta)
    os.chdir(root)
    sys.pycache_prefix = str(temp / "cache")
    sys.path.insert(0, str(root))
    from agents import retail_agent
    from mcp_tools import retail_store
    from core import glm_chat

    for imported, name in ((retail_agent, "agents/retail_agent.py"), (retail_store, "mcp_tools/retail_store.py"),
                           (glm_chat, "core/glm_chat.py")):
        require(Path(imported.__file__).resolve() == root / name, "Wrong snapshot imported")
    require(glm_chat.MODEL == MODEL, "Wrong GLM model")
    return glm_chat


async def trial(engine, data, index, arm, folder, client, live):
    case = data["cases"][index]
    check = engine.Check(folder, data["seed"], data["oracle"], arm)
    language = live.Language(client, MODEL)
    live.bind_model(check, language)
    row = await check.run(case)
    same(dict(language.calls), row["model_calls"], "Inconsistent live model calls")
    return row


def run_one(args, engine, data, meta, label):
    """Only this isolated process unwraps the secret, after verifying all inputs."""
    import win32crypt

    live = helper("v94_live.py")
    meter_type = helper("glm_meter.py").Meter
    with TemporaryDirectory(prefix="ow-held10-") as temp:
        folder = Path(temp)
        glm = runtime(engine, args.root, meta, folder)
        cost = meter_type(args.runs / "usage.sqlite", label, token_cap=CAP)
        secret = win32crypt.CryptUnprotectData(args.key_dpapi.read_bytes(), None, None, None, 1)[1].decode()
        client = glm.GLMChatClient(secret, meter=cost)
        del secret
        with asyncio.Runner() as loop:
            try:
                return loop.run(trial(engine, data, args.index, args.arm, folder, client, live))
            finally:
                loop.run(client.close())


def transient(exc):
    return isinstance(exc, (ConnectionError, TimeoutError)) or (
        type(exc).__name__ == "GLMError" and
        re.match(r"GLM (?:transport failure|HTTP (?:429|5[0-9]{2}) )", str(exc)) is not None)


def worker(args):
    require(sys.flags.isolated and sys.dont_write_bytecode, "Workers must use -I -B")
    engine, data = protocol()
    meta = manifest(engine, args.arm, args.application)
    dest = target(args.runs, meta)
    i = args.index
    require(0 <= i < len(data["cases"]), "Invalid case index")
    folder = dest / str(i)
    folder.mkdir(exist_ok=True)
    require(not folder.is_symlink() and folder.resolve().parent == dest, "Invalid case folder")
    prefix = f"{meta['label']}/{i}"
    case = data["cases"][i]
    with case_lock(folder), helper("glm_batch.py").worker_slot(args.runs):
        entries = history(engine, case, meta, i, folder, meter(args.runs, prefix), recover=True)
        if entries and "row" in entries[-1]:
            return 0
        require(not entries or entries[-1]["retryable"], "Previous attempt is not retryable")
        require(len(entries) <= args.retries, "Retry allowance exhausted")
        n = len(entries) + 1
        label = f"{prefix}/{n}"
        header = dict(label=label, manifest_sha256=digest(meta), case_id=case["id"],
                      previous=digest(entries[-1]) if entries else None)
        publish(folder / f"{n}.start.json", header)
        try:
            row = run_one(args, engine, data, meta, label)
        except Exception as exc:
            retry = transient(exc)
            receipt(folder, n, header, meter(args.runs, prefix).get(label, {}),
                    error="transient" if retry else "fatal", retryable=retry)
            return TRANSIENT if retry else 1
        # Save before validation. A returned result is never eligible for another sample.
        cost = meter(args.runs, prefix).get(label, {})
        receipt(folder, n, header, cost, row=row)
        engine._check_row(row, case)
        validate_calls(row, cost)
        application(engine, args.root, meta["application"])
    return 0


def collect(engine, data, runs, meta):
    dest = target(runs, meta)
    ledger = meter(runs, meta["label"])
    expected = {str(i) for i in range(len(data["cases"]))}
    actual = {p.name for p in dest.iterdir() if p.name != "manifest.json" and not p.name.startswith(".writing-")}
    require(actual == expected and all(label.split("/")[1] in expected for label in ledger),
            "Missing or unexpected case labels")
    rows, scored, failures, hashes = [], [], [], []
    for i, case in enumerate(data["cases"]):
        folder = dest / str(i)
        require(folder.is_dir() and not folder.is_symlink() and folder.resolve().parent == dest,
                "Invalid trial path")
        entries = history(engine, case, meta, i, folder, ledger)
        require(entries and "row" in entries[-1], "Missing completed trial")
        rows.append(entries[-1]["row"])
        scored.append(entries[-1]["usage"])
        failures.extend(e["usage"] for e in entries[:-1])
        hashes.append(digest(entries))
    cost = bill(scored)
    cost["attempted"] = sum(sum(row["model_calls"].values()) for row in rows)
    require(cost["ok"] > 0, "No live service completions")
    side = dict(arm=meta["arm"], application=meta["application"], cases=rows, summary=engine.aggregate(rows))
    evidence = dict(manifest=meta, case_sha256=hashes, attempts=len(rows) + len(failures),
                    interrupted_or_failed=len(failures), unscored_usage=dict(bill(failures)),
                    total_usage=dict(bill(ledger.values())))
    return side, dict(cost), evidence


def paired(runs, app):
    engine, data = protocol()
    arms, usage, evidence = {}, {}, {}
    for name, application_sha in zip(ARMS, (V94, app), strict=True):
        meta = manifest(engine, name, application_sha)
        arms[name], usage[name], evidence[name] = collect(engine, data, runs, meta)
    result = engine.compare(arms["v94"], arms["v10"])
    result.update(model=MODEL, usage=usage, evidence=evidence,
                  model_requests_online=sum(e["total_usage"]["ok"] for e in evidence.values()))
    result["limits"].append("usage covers scored trials. evidence.total_usage includes earlier interrupted attempts.")
    return result


def launch(args, index):
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "_worker",
           "--arm", args.mode, "--index", str(index), "--application", args.application,
           "--runs", str(args.runs), "--root", str(args.root), "--key-dpapi", str(args.key_dpapi),
           "--retries", str(args.retries)]
    for _ in range(args.retries + 1):
        try:
            proc = subprocess.run(cmd, env=isolated_env(os.environ), timeout=1050, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            code = proc.returncode
        except subprocess.TimeoutExpired:
            code = TRANSIENT
        if code != TRANSIENT:
            break
    print(args.mode, index, "recorded" if code == 0 else "incomplete", flush=True)
    return code == 0


def batch(args):
    engine, data = protocol()
    meta = manifest(engine, args.mode, args.application)
    application(engine, args.root, args.application)
    require(args.key_dpapi.is_file(), "Missing encrypted credential")
    meter(args.runs, meta["label"])
    target(args.runs, meta, create=True)
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        complete = list(pool.map(lambda i: launch(args, i), range(len(data["cases"]))))
    require(all(complete), "Incomplete batch. Resume with the same command after checking attempt receipts.")
    application(engine, args.root, args.application)
    side, cost, evidence = collect(engine, data, args.runs, meta)
    print(args.mode, side["summary"]["passed"], "/", len(side["cases"]), "scored tokens", cost["tokens"],
          "all tokens", evidence["total_usage"]["tokens"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("fingerprint").add_argument("--root", type=Path, required=True)
    for name in (*ARMS, "_worker", "pair"):
        mode = modes.add_parser(name)
        mode.add_argument("--runs", type=Path, required=True, help="Shared v9lab directory containing usage.sqlite")
        mode.add_argument("--application", required=name != "v94", default=V94,
                          help="Expected application_digest for this snapshot, V10 for pair")
        if name == "pair":
            mode.add_argument("--out", type=Path, required=True)
            continue
        for key in ("root", "key-dpapi"):
            mode.add_argument("--" + key, type=Path, required=True)
        mode.add_argument("--retries", type=int, default=1, choices=range(MAX_ATTEMPTS))
        if name == "_worker":
            mode.add_argument("--arm", choices=ARMS, required=True)
            mode.add_argument("--index", type=int, required=True)
        else:
            mode.add_argument("--parallel", type=int, default=5, choices=range(1, 6))
    args = parser.parse_args(argv)
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.resolve())
    if args.mode == "fingerprint":
        print(application(protocol()[0], args.root))
    elif args.mode == "pair":
        require(not args.out.exists() and args.out.suffix == ".json" and not args.out.is_relative_to(SEALED),
                "Choose a new JSON output outside the sealed fixture")
        report = paired(args.runs, args.application)
        publish(args.out, report)
        print("Verified both arms. Metered successful requests", report["model_requests_online"])
    elif args.mode == "_worker":
        return worker(args)
    else:
        batch(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
