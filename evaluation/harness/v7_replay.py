"""Offline parameter binding diagnostic. No model, business writes or execution privileges."""
from __future__ import annotations
from collections import Counter
from hashlib import sha256
import argparse
import json
from pathlib import Path
import sys
from types import SimpleNamespace


def read(p):
    return json.loads(p.read_text("utf-8-sig"))


def bind_message(db, owner, message, frames):
    from agents.core.planning.tasks import Plan, schedule
    from agents.core.planning.binding import bind
    from agents.core.planning.slots import compile_task, Need
    from agents.retail_dispatch import TOOLS
    class Catalogue:
        def bound_user_id(self, *_):
            return owner

        def get_product_details(self, c, k, product):
            return {"success":True,"product":db["products"][product]}

    user = db["users"][owner]
    orders = {k:db["orders"][k] for k in user["orders"]}
    board = SimpleNamespace(owner=owner,orders=orders,store=Catalogue(),session=("offline","fixture"))
    plan = Plan(owner)
    if frames:
        plan.add_message(message,orders)
    else:
        plan.add_message(message)
    bind(plan,orders,message)
    schedule(plan)
    # Examine parameter completeness even if a dependency would delay execution.
    results = []
    for task in plan.tasks:
        result = compile_task(plan,task,board,user)
        if isinstance(result,Need):
            results.append((task.action,None,result.field))
        else:
            results.append((task.action,result,"ready"))
    return results


def evaluate(db, files, frames):
    from evaluation.harness.plan_challenge import KINDS, canonical
    def key(kind, args):
        return json.dumps([kind,canonical(kind,args)],sort_keys=True)
    result = []
    for batch,path in enumerate(files,1):
        for t in read(path):
            predictions = bind_message(db,t["owner"],t["message"],frames)
            targets = Counter(key(KINDS[g["name"]],g["args"]) for g in t["goals"])
            candidates = Counter(key(kind,args) for kind,args,_ in predictions if args is not None)
            remaining = [field for _,args,field in predictions if args is None]
            result.append(dict(batch=batch,task=t["id"],targets=targets.total(),ready=candidates.total(),
                               matched=(targets & candidates).total(),unmatched=(candidates-targets).total(),
                               exact=candidates==targets,missing=remaining))
    return result


def main():
    p=argparse.ArgumentParser()
    for arg in ("root","seed","sets","out"):
        p.add_argument("--"+arg,type=Path,required=True)
    p.add_argument("--frames",action="store_true")
    args=p.parse_args()
    sys.path.insert(0,str(args.root.resolve()))
    paths=[args.sets/("hidden"+i)/"tasks.json" for i in ("","2","3","4")]
    rows=evaluate(read(args.seed),paths,args.frames)
    if len(rows)!=48 or sum(r["targets"] for r in rows)!=96:
        raise ValueError("Incomplete set")
    meta=dict(frames=args.frames,offline=True,plans=48,customer_known=True,model_calls=0,
              seed=sha256(args.seed.read_bytes()).hexdigest(),
              sets=[sha256(f.read_bytes()).hexdigest() for f in paths],
              total={k:sum(r[k] for r in rows) for k in ("targets","ready","matched","unmatched","exact")},
              rows=rows)
    print(meta["total"])
    with args.out.open("x",encoding="utf8",newline="\n") as output:
        json.dump(meta,output,indent=2)
        output.write("\n")


if __name__=="__main__":
    main()
