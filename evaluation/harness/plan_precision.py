"""Post-hoc read-only investigation of strict database mismatches. Does not rescore tasks."""
from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path

from .plan_challenge import offline, read

MONEY = {"price", "amount", "balance", "exchange_price_difference"}
CENT = Decimal("0.01")


def money_only(left, right):
    """Return only field names for sub-millionth differences with equal cents. Fail closed on all else."""
    fields = Counter()

    def visit(a, b, last=""):
        if type(a) is not type(b):
            return False
        if a == b:
            return True
        if isinstance(a, dict):
            return a.keys() == b.keys() and all(visit(a[k], b[k], k) for k in a)
        if isinstance(a, list):
            return len(a) == len(b) and all(visit(x, y) for x, y in zip(a, b))
        if last not in MONEY or type(a) is not float:
            return False
        x, y = Decimal(str(a)), Decimal(str(b))
        if not (x.is_finite() and y.is_finite() and abs(x-y) < Decimal("0.000001")
                and x.quantize(CENT, rounding=ROUND_HALF_UP) == y.quantize(CENT, rounding=ROUND_HALF_UP)):
            return False
        fields[last] += 1
        return True

    return dict(fields) if visit(left,right) else {}


def audit(tau, runs, reports):
    from .retail_outcomes import Replay
    offline(tau)
    ref = Replay(tau)
    rows = []
    for side in "abc":
        pair = read(reports/f"plan-{side}-paired.json")
        for r in pair["trial_results"]:
            task = int(r["task"])
            candidates = [s for s in ("before","after")
                          if r[s]["db"]=="fail" and not r[s]["reference_error"]]
            if not candidates:
                continue
            expected, db_hash, errors = ref.reference(task)
            if errors:
                continue
            for arm in candidates:
                name = pair["arms"][arm]
                path = runs/name/str(task)/f"trial-{r['trial']}"/"snapshot-after.json"
                actual, predicted = ref.prediction(path)
                if db_hash == predicted:
                    raise ValueError("Unexpected strict score")
                detail = money_only(expected,actual)
                if detail:
                    rows.append(dict(arm=name, task=task, trial=r["trial"], fields=detail,
                                     aborted=r[arm]["aborted"], nl=r[arm]["nl"]))
    custom = []
    for label, source, suffix in [("challenge-v3b","challenge-source","challenge"),
                                  ("challenge-v3c","challenge-source","challenge-c"),
                                  ("challenge-holdout","holdout-source","holdout"),
                                  ("challenge-repeat","holdout-source","stability")]:
        result = reports/f"plan-{suffix}.json"
        if not result.exists():
            continue
        from .plan_challenge import digest
        tasks = runs/source/"tasks.json"
        paired = read(result)
        if digest(tasks) != paired["tasks"]:
            raise ValueError("Script changed after scoring")
        scripts = {t["id"]: t for t in read(tasks)}
        for r in paired["cases"]:
            for side, name in enumerate(("before","after")):
                if r[name]["completed"] != 2 or r[name]["db"]:
                    continue
                db = ref.seed.model_copy(deep=True)
                env = ref.environment(db=db)
                for g in scripts[r["task"]]["goals"]:
                    env.make_tool_call(tool_name=g["name"],requestor="assistant",**g["args"])
                actual, _ = ref.prediction(runs/label/str(side)/str(r["task"])/"final.json")
                fields = money_only(db.model_dump(),actual)
                if fields:
                    custom.append(dict(batch=label, arm=name, task=r["task"], fields=fields))
    return {"scope":"posthoc_mismatch_diagnostics_only", "rows":rows, "custom":custom}


if __name__=="__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--runs",type=Path,required=True)
    p.add_argument("--tau",type=Path,required=True)
    p.add_argument("--reports",type=Path,default=Path("reports/archive"))
    a = p.parse_args()
    data = audit(a.tau,a.runs,a.reports)
    (a.reports/"plan-precision.json").write_text(json.dumps(data,indent=2)+"\n",encoding="utf8")
