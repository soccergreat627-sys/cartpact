"""Repeat the candidate side only. Pin the original control, simulator, seed and policy.

Launch this file in place of plan_challenge.py. Scores are recalculated by that
unchanged evaluator. Only three artifacts per baseline trial are needed.
"""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import argparse
import os
import re
import shutil
import subprocess
import sys
import json

import plan_challenge as bench
from glm_batch import worker_slot, fingerprint


def main():
    parser = argparse.ArgumentParser()
    for key in ("tasks","before","after","runs","previous","tau","out","key-dpapi"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--token-cap", type=int, required=True)
    parser.add_argument("--controller", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch("[A-Za-z0-9_-]+", args.label):
        parser.error("Invalid trial label")
    if not args.controller and (os.environ.get("ORDERWEAVE_EXPLICIT_V63") != "1" or os.environ.get("ORDERWEAVE_SEQUENCE_V62") != "1"):
        parser.error("Missing release flags")
    prior, base = args.previous.resolve(), args.runs.resolve()/args.label
    old = bench.read(prior/"manifest.json")
    targets = bench.read(args.tasks)
    before = fingerprint(args.before.resolve())
    flag = "compare_controller" if args.controller else "compare_state"
    if (not old.get(flag) or old["tasks"] != bench.digest(args.tasks)
            or old["code"] != bench.digest(Path(bench.__file__))
            or old["roots"][0] != before or old["limit"] != bench.LIMIT
            or old["seed"] != bench.digest(Path(os.environ["HARNESS_SEED_PATH"]))
            or old["policy"] != bench.digest(Path(os.environ["HARNESS_POLICY_PATH"]))
            or old["count"] != 12 or [t["id"] for t in targets] != list(range(1,13))):
        raise ValueError("Original comparison changed")
    base.mkdir()
    manifest = dict(old, roots=[before,fingerprint(args.after.resolve())],
                    control_source=bench.digest(prior/"manifest.json"), control_reused=True)
    if not args.controller:
        manifest.update(sequence_v62=True, explicit_v63=True)
    bench.dump(base/"manifest.json",manifest)
    for task in targets:
        path = Path("0")/str(task["id"])
        (base/path).mkdir(parents=True)
        for filename in ("events.jsonl","summary.json","final.json"):
            src, dest = prior/path/filename, base/path/filename
            shutil.copyfile(src, dest)
            if bench.digest(src) != bench.digest(dest):
                raise ValueError("Control mismatch")

    def run(task):
        key = str(task["id"])
        dest = base/"1"/key
        dest.mkdir(parents=True)
        cli = [sys.executable, "-B", str(Path(bench.__file__).resolve()), "run", "--"+flag.replace("_","-"),
               "--label", args.label, "--single", key, "1", "--token-cap", str(args.token_cap)]
        for name in ("tasks","before","after","runs","tau","key_dpapi","out"):
            cli.extend(["--"+name.replace("_","-"), str(getattr(args,name).resolve())])
        with worker_slot(args.runs.resolve()), (dest/"worker.log").open("wb") as out:
            result = subprocess.run(cli, stdout=out, stderr=out, timeout=1050)
            print(key, result.returncode, flush=True)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(run, targets))
    print(json.dumps(dict(original_control=manifest["control_source"], count=12)))


if __name__ == "__main__":
    main()
