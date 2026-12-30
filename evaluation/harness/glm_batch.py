"""Freeze the source, data and settings for a batch of independent GLM cases."""
import argparse
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
LAB = HERE.parents[1]


@contextmanager
def worker_slot(runs):
    """Keep two simultaneous Windows batches within this machine's memory envelope."""
    if sys.platform != "win32":
        yield
        return
    import msvcrt

    # A local crash releases the lock. Queue time does not consume a trial or its turn budget.
    with (runs / ".glm-workers.lock").open("a+b") as lock:
        while True:
            for i in range(5):
                lock.seek(i)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as err:
                    if err.errno not in (11, 13, 36):
                        raise
                    continue
                try:
                    yield
                finally:
                    lock.seek(i)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                return
            time.sleep(1)


def fingerprint(root):
    files = [f for folder in ("agents", "mcp_tools", "core", "memory", "monitor", "evaluation", "skills")
             for f in (root / folder).rglob("*") if f.is_file() and f.suffix in (".py", ".md", ".yaml")]
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=LAB)
    ap.add_argument("--ids", required=True)
    ap.add_argument("--parallel", type=int, default=1)
    ap.add_argument("--trials", type=int, default=1)
    ap.add_argument("--runs", type=Path, required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--tau", type=Path, required=True)
    ap.add_argument("--tau-python", type=Path, required=True)
    ap.add_argument("--tau-site", type=Path)
    ap.add_argument("--key-dpapi", type=Path)
    ap.add_argument("--token-cap", type=int, required=True)
    ap.add_argument("--profile", default="plan-multi")
    a = ap.parse_args()
    if a.parallel < 1 or a.trials < 1 or Path(a.run_id).name != a.run_id or a.run_id in ("", ".", ".."):
        ap.error("Invalid batch arguments")
    ids = [int(i) for i in a.ids.split(",")]
    if not ids or len(ids) != len(set(ids)):
        ap.error("Invalid task list")
    root = a.root.resolve()
    dest = a.runs.resolve() / a.run_id
    dest.mkdir(parents=True, exist_ok=True)
    path = dest / "manifest.json"
    ret = a.tau / "data" / "tau2" / "domains" / "retail"
    paths = [ret / "tasks.json", Path(os.getenv("HARNESS_SEED_PATH", ret / "db.json")),
             Path(os.getenv("HARNESS_POLICY_PATH", ret / "policy.md"))]
    files = fingerprint(root)
    common = [HERE / "glm_case.py", HERE / "glm_meter.py", HERE / "local_tau.py", LAB / "core" / "glm_chat.py"]
    manifest = {"tasks": ids, "trials": a.trials, "model": "glm-4-flashx-250414",
                "token_cap": a.token_cap, "profile": a.profile, "parallel": a.parallel,
                "guided_tools": os.environ.get("ORDERWEAVE_GUIDED_TOOLS", "0"),
                "service_v2": os.environ.get("ORDERWEAVE_SERVICE_V2", "0"),
                "tasks_v3": os.environ.get("ORDERWEAVE_TASKS_V3", "0"),
                **({"flow_v4":os.environ["ORDERWEAVE_FLOW_V4"]} if "ORDERWEAVE_FLOW_V4" in os.environ else {}),
                **({"compose_v5":os.environ["ORDERWEAVE_COMPOSE_V5"]} if "ORDERWEAVE_COMPOSE_V5" in os.environ else {}),
                **({"state_v6":os.environ["ORDERWEAVE_STATE_V6"]} if "ORDERWEAVE_STATE_V6" in os.environ else {}),
                **({"sequence_v62":os.environ["ORDERWEAVE_SEQUENCE_V62"]} if "ORDERWEAVE_SEQUENCE_V62" in os.environ else {}),
                **({"v7":os.environ["ORDERWEAVE_V7"]} if "ORDERWEAVE_V7" in os.environ else {}),
                **({"v8":os.environ["ORDERWEAVE_V8"]} if "ORDERWEAVE_V8" in os.environ else {}),
                **({"v9":os.environ["ORDERWEAVE_V9"]} if "ORDERWEAVE_V9" in os.environ else {}),
                **({"v10":os.environ["ORDERWEAVE_V10"]} if "ORDERWEAVE_V10" in os.environ else {}),
                "amount_format": os.environ.get("ORDERWEAVE_EVAL_AMOUNT_FORMAT", "cents"),
                 "dialogue_limit": int(os.environ.get("ORDERWEAVE_EVAL_MAX_TURNS", "0")),
                "data": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
                "transport": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in common},
                "source": files}
    if path.exists():
        if json.loads(path.read_text("utf-8")) != manifest:
            raise SystemExit("Configuration, code or data changed. Use another run-id.")
    else:
        with path.open("x", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, sort_keys=True)
    cmd = [sys.executable, "-B", str(HERE / "glm_case.py")]
    for name in ("root", "tau", "tau_python", "tau_site", "runs", "run_id", "profile", "key_dpapi", "token_cap"):
        arg = getattr(a, name)
        if arg is not None:
            cmd += ["--"+name.replace("_", "-"), str(arg)]
    def run(pair):
        i, trial = pair
        case = dest / str(i) / f"trial-{trial}"
        if (case / "result.json").exists():
            return True
        if case.exists() or fingerprint(root) != files:
            raise RuntimeError("Incomplete case or changed code; refusing to mix results")
        log = dest / f"case-{i}-{trial}.log"
        with worker_slot(a.runs.resolve()), log.open("w", encoding="utf-8") as f:
            proc = subprocess.run(cmd + ["--task", str(i), "--trial", str(trial)],
                                  stdout=f, stderr=subprocess.STDOUT, timeout=1050)
        ok = proc.returncode == 0 and (case / "result.json").exists()
        if ok:
            result = json.loads((case / "result.json").read_text("utf-8"))
            print(i, trial, result["valid"], result["success"], result["termination"],
                  result["turns"], result["cost"]["total_cny"], flush=True)
        else:
            print(i, trial, "ERROR", log.name, flush=True)
        return ok
    with ThreadPoolExecutor(max_workers=a.parallel) as pool:
        done = list(pool.map(run, [(i, trial) for trial in range(1, a.trials+1) for i in ids]))
    if not all(done):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
