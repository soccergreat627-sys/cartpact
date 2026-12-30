"""Publish aggregate effects without exporting private prompts, answers or customer data."""
from __future__ import annotations

import argparse
from collections import Counter
from itertools import product
import json
from pathlib import Path

from evaluation.harness.plan_audit import mcnemar_exact

MODELS = ("glm-4-flashx-250414","glm-4.7-flash")
VIEWS = {"probe":("history","state"), "selection":("state","selection")}
PAIRS = {"blind72a":("A","7.2"), "replay73a":("A","7.3"), "blind73b":("B","7.3"),
         "blind74c1":("C1","7.4"), "blind74c2":("C2","7.4"),
         "blind75d1":("D1","7.5"), "blind75d2":("D2","7.5"),
         "replay76d1":("D1","7.6"), "replay76d2":("D2","7.6"),
         "blind76e":("E","7.6")}


def check(value, message):
    if not value:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def diff(left,right,ids):
    gains = sum(not left[i] and right[i] for i in ids)
    losses = sum(left[i] and not right[i] for i in ids)
    return dict(n=len(ids),gains=gains,losses=losses,delta=gains-losses,
                p=mcnemar_exact(gains,losses) if ids else None)


def matrix(raw,name):
    variants = VIEWS[name]
    expected = [m+"/"+v for m,v in product(MODELS, variants)]
    check(set(raw["arms"])==set(expected),"Wrong arms")
    index = set(range(1,25))
    available, scores, table = {},{},{}
    for key in expected:
        group = raw["arms"][key]
        rows = group["cases"]
        check(len(rows)==24 and {r["id"] for r in rows}==index,"Missing items")
        check(all(type(r["passed"]) is bool for r in rows),"Expected exact-match booleans")
        check(all(r["status"]!="not_run" for r in rows),"Incomplete experiment")
        # A malformed prediction counts as a model failure, including in the
        # matched sample. Only unavailable / unusable API responses are omitted.
        available[key] = {r["id"] for r in rows if r["status"] in ("ok","invalid_prediction")}
        scores[key] = {r["id"]:r["passed"] for r in rows}
        check(sum(scores[key].values())==group["passed"] and
              all(not v or i in available[key] for i,v in scores[key].items()),"Bad counts")
        table[key] = dict(planned=24, passed=group["passed"], available=len(available[key]),
                          malformed=sum(r["status"]=="invalid_prediction" for r in rows),
                          missing=24-len(available[key]))
    common = index.intersection(*available.values())
    for key in table:
        table[key]["common_passed"] = sum(scores[key][i] for i in common)
    effects = []
    for a,b in ((0,1),(2,3),(0,2),(1,3)):
        left,right = expected[a],expected[b]
        use = available[left] & available[right]
        effects.append(dict(left=left,right=right,common=diff(scores[left],scores[right],common),
                            pair=diff(scores[left],scores[right],use),all=diff(scores[left],scores[right],index)))
    return dict(digest=raw["digest"],arms=table,common=len(common),effects=effects,
                attempts=raw["attempts"],tokens=raw["tokens"])


def pair_summary(rows):
    first = {i:r["before"]["success"] for i,r in enumerate(rows)}
    second = {i:r["after"]["success"] for i,r in enumerate(rows)}
    out = diff(first,second,list(first))
    for side in ("before","after"):
        counts = Counter()
        for r in rows:
            x=r[side]
            check(type(x["success"]) is bool and 0<=x["completed"]<=2,"Bad script row")
            for k in ("success","completed","turns","flagged","unexpected"):
                counts[k] += x[k]
        out[side] = dict(counts)
    return out


def challenges(runs):
    totals, original = {}, {}
    for name,(batch,version) in PAIRS.items():
        raw = read(runs/(name+"-result.json"))
        rows=raw["cases"]
        check(raw["planned"]==len(rows)==12 and raw["limit"]==7 and
              {x["task"] for x in rows}==set(range(1,13)),"Missing scripts")
        check(all(len(x["operations"])==2 for x in rows),"Expected double operations")
        counts = pair_summary(rows)
        for side in ("before","after"):
            check(all(raw[side][k]==v for k,v in counts[side].items()),"Count mismatch")
        check(raw["gains"]==counts["gains"] and raw["losses"]==counts["losses"],"Pair mismatch")
        totals[name]=dict(**counts,version=version,batch=batch,digest=raw["tasks"],code=raw["code"])
        original[name]=rows
    check(len({t["code"] for t in totals.values()})==1,"Bench changed")
    check(len({t["digest"] for t in totals.values()})==7,"Grouping error")
    for a,b in (("blind72a","replay73a"),("blind75d1","replay76d1"),("blind75d2","replay76d2")):
        check(totals[a]["digest"]==totals[b]["digest"],"Replay task mismatch")
        check([r["before"] for r in original[a]]==[r["before"] for r in original[b]],
              "Reused control differs")
    totals["blind74c"] = dict(**pair_summary(original["blind74c1"]+original["blind74c2"]),
                              batch="C",version="7.4")
    totals["blind75d"] = dict(**pair_summary(original["blind75d1"]+original["blind75d2"]),
                              batch="D",version="7.5")
    totals["replay76d"] = dict(**pair_summary(original["replay76d1"]+original["replay76d2"]),
                               batch="D",version="7.6")
    effect=[]
    for key in ("1","2"):
        for x,y in zip(original["blind75d"+key],original["replay76d"+key],strict=True):
            check(x["task"]==y["task"],"Mismatched intervention")
            effect.append(dict(before=x["after"],after=y["after"]))
    totals["replay76d"]["vs75"] = pair_summary(effect)
    return totals


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--runs",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    opt=p.parse_args()
    report={name:matrix(read(opt.runs/(name+"-report.json")),name) for name in VIEWS}
    report["scripts"] = challenges(opt.runs)
    with opt.out.open("x", encoding="utf-8") as f:
        json.dump(report,f,ensure_ascii=False,indent=2)
        f.write("\n")


if __name__=="__main__":
    main()
