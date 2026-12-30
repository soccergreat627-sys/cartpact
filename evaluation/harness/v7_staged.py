"""Paired sensitivity check: separate the supplied credentials, preserve the seven-turn cap."""
import argparse
from pathlib import Path

from evaluation.harness.v7_experiments import check, pair_summary, read
from evaluation.harness.plan_challenge import digest, dump

MAPPING=(("replay76d1","stageD1"),("replay76d2","stageD2"),("blind76e","stageE"))


def compare(runs):
    staged,original = [],[]
    results={}
    for name,alt in MAPPING:
        baseline=read(runs/(name+"-result.json"))
        test=read(runs/(alt+"-result.json"))
        check(test["identity_first"] and not baseline.get("identity_first"),"Contrast absent")
        check(test["code"]==digest(Path(__file__).with_name("plan_challenge.py")),"Unexpected evaluator")
        a,b=[read(runs/n/"manifest.json") for n in (name,alt)]
        for k in ("roots","seed","policy","tasks","count","limit","compare_controller"):
            check(a[k]==b[k],"Different settings")
        check(test["tasks"]==baseline["tasks"]==a["tasks"],"Changed scripts")
        check(test["limit"]==baseline["limit"]==7 and test["planned"]==baseline["planned"]==12,
              "Wrong evaluation limits")
        for x,y in zip(baseline["cases"],test["cases"],strict=True):
            check(x["task"]==y["task"] and x["operations"]==y["operations"],"Mismatched task")
            check(all(z[s]["end"]!="worker_error" for z in (x,y) for s in ("before","after")),"Worker failure")
        original.extend(baseline["cases"])
        staged.extend(test["cases"])
        results[alt]=pair_summary(test["cases"])
    check(len(staged)==36,"Missing trials")
    results.update(original=pair_summary(original),separated=pair_summary(staged))
    for side in ("before","after"):
        rows=[dict(before=x[side],after=y[side]) for x,y in zip(original,staged,strict=True)]
        for label in ("before","after"):
            results["original" if label=="before" else "separated"][side]["bound"]=sum(
                bool(r[label]["bound"]) for r in rows)
        results["effect_"+side]=pair_summary(rows)
    return results


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--runs",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    opt=p.parse_args()
    dump(opt.out,compare(opt.runs))
