"""Run the published offline tests on an isolated V10 application.
Only translate the controller label after checking it. No customer, scoring,
candidate model response or database expectation changes.
"""

import argparse, json, os, sys, importlib.util
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
FIX = HERE.parent / "fixtures/v9_blind"


def module(name):
    spec = importlib.util.spec_from_file_location("offline_driver", name)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(root, group):
    sys.path.insert(0, str(root))
    os.chdir(root)
    os.environ.update(ORDERWEAVE_V10="1", ORDERWEAVE_V9="1", PYTHON_DOTENV_DISABLED="1")
    from agents.retail_agent import RetailService

    f = RetailService.handle_turn
    counter = 0

    async def verify(*args, **kwargs):
        nonlocal counter
        result = await f(*args, **kwargs)
        if result.response_guard["v7"]["path"] != "v10":
            raise RuntimeError("V10 not active")
        result.response_guard["v7"]["path"] = "v9"
        counter += 1
        return result

    with patch.object(RetailService, "handle_turn", verify):
        if group == "multi":
            report = module(HERE / "v9_blind.py").run_arm(root, "v9", FIX / "multi40")
        elif group == "safety":
            report = module(HERE / "v91_blind.py").run_worker(root, FIX / "adversarial56", "v10")
        elif group == "revocation":
            report = module(HERE / "v92_blind.py").worker("candidate")
        else:
            report = module(FIX / "final32/frozen_windows.py").run_arm(root, "v9", None)
    if not counter:
        raise ValueError("Empty replay")
    return dict(version="v10", turns=counter, group=group, summary=report["summary"], details=report)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("group", choices=("multi", "safety", "revocation", "fixed"))
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    dest = args.out.resolve()
    result = run(args.root.resolve(), args.group)
    with dest.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(result, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print(result["summary"])
