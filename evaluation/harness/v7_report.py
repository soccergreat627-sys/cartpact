"""Build a self-contained, offline view of the five aligned retail runs."""
import argparse
import json
from pathlib import Path


def dataset(reports):
    def read(key):
        return json.loads((reports/f"plan-v7-{key}.json").read_text(encoding="utf-8"))
    full = read("full")
    if len(full["cases"])!=114 or set(full["summary"])!={"full53","full61","full72","full74","full76"}:
        raise ValueError("Need five complete batches")
    if len({r["task"] for r in full["cases"]})!=114:
        raise ValueError("Task IDs must be unique")
    diagnostics={}
    for v in ("72","74","76"):
        data = read("diagnose-"+v)
        if data["after"]["cases"]!=114 or data["before"]["cases"]!=114:
            raise ValueError("Incomplete diagnostics")
        if diagnostics and diagnostics["full61"] != data["before"]:
            raise ValueError("Mismatched baseline diagnostics")
        diagnostics.update({"full61":data["before"], "full"+v:data["after"]})
    return dict(full=full,diagnostics=diagnostics,experiments=read("experiments"),staged=read("staged"),
                replay={v:read("replay-"+v)["total"] for v in ("72","73","74","75")})


def render(data):
    payload = json.dumps(data,separators=(",",":"),ensure_ascii=False)
    payload = payload.replace("&",r"\u0026").replace("<",r"\u003c").replace(">",r"\u003e")
    return Path(__file__).with_name("v7_template.html").read_text(encoding="utf-8").replace("@@PAYLOAD@@",payload)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--reports",type=Path,required=True)
    opt=parser.parse_args()
    (opt.reports/"plan-v7.html").write_text(render(dataset(opt.reports)),encoding="utf-8")
