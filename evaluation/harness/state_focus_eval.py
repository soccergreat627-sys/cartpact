"""Post-run paired diagnosis of every public multi-write case. Uses no customer text in outputs."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from . import plan_audit
from .flow_compare import trace
from .flow_diagnosis import ledger
from .plan_challenge import read, KINDS
from .state_compare import agenda, replay_amounts

require = plan_audit.require


def evaluate(runs, data, reports):
    design = read(runs/"focus-design.json")
    tasks = {int(t["id"]): [a for a in t["evaluation_criteria"]["actions"] or [] if a["name"] in KINDS]
             for t in read(data/"tasks.json")}
    selected = {k: v for k, v in tasks.items() if len(v) >= 2}
    require(len(selected) == len(design["ids"]) == 44 and set(design["ids"]) == set(selected)
            and sum(map(len, selected.values())) == 116, "Invalid focused sample")
    base, candidate = [plan_audit._manifest(runs, name) for name in ("full53", "focus62")]
    require(candidate["tasks"] == design["ids"] and set(base["tasks"]) == set(tasks)
            and [i for i in base["tasks"] if i in selected] == candidate["tasks"], "Unexpected task order")
    require(candidate.get("sequence_v62") == candidate.get("state_v6") == "1"
            and not base.get("state_v6") and all(base.get(k) == candidate.get(k) for k in (
                "model","data","profile","trials","parallel","transport","guided_tools","dialogue_limit",
                "amount_format","service_v2","tasks_v3","flow_v4","compose_v5")), "Different settings")
    require(candidate["data"]["tasks.json"] == sha256((data/"tasks.json").read_bytes()).hexdigest(), "Wrong dataset")
    seed = (data/"db.json").read_bytes()
    output = {"planned":44, "references":116, "cases":[]}
    cases = {k:dict(task=k, goals=[KINDS[a["name"]] for a in v]) for k,v in selected.items()}
    pair = []
    for name, tag, side, manifest in (("full53","base","before",base),("focus62","focus62","after",candidate)):
        audit = read(reports/f"plan-state-{tag}-outcomes.json")["batches"][name]
        aggregate, by_id, refs = plan_audit.analyze(runs, name, manifest, audit)
        sample = {k:v for k,v in by_id.items() if k[0] in selected}
        pair.append(sample)
        require(len(sample) == 44, "Missing focus result")
        counts = Counter()
        for (key, trial), r in sample.items():
            require(trial == 1, "Unexpected trial")
            folder = runs/name/str(key)/"trial-1"
            turns = [json.loads(line) for line in (folder/"events.jsonl").read_text("utf-8-sig").splitlines()]
            detail = trace(turns, ledger(folder/"retail.sqlite", turns), selected[key])
            amount = replay_amounts(folder, seed) if detail["written"] else "no_writes"
            cases[key][side] = metrics = dict(success=r["success"], aborted=r["aborted"],
                reference_error=refs[key,trial]["reference_error"], matched=detail["matched"],
                written=detail["written"], scopes=agenda(folder, selected[key])["scopes"],
                all_matched=detail["matched"] == len(selected[key]), turns=len(turns),
                subcent_only=amount=="only_subcent", unsubmitted=any(
                    "accepted_without_execution" in (t["response_guard"].get("findings") or []) for t in turns))
            counts.update(metrics)
        output[side] = dict(counts)
        if side == "after":
            output["authorization"] = aggregate["authorization"]
            output["usage"] = aggregate["usage"]
    output["paired"] = plan_audit.paired(*pair)
    output["cases"] = [cases[k] for k in sorted(cases)]
    require(output["before"]["success"] == 1 and output["before"]["reference_error"]
            == output["after"]["reference_error"], "Unpaired verdicts")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for key in ("runs","data","reports"):
        parser.add_argument("--"+key, type=Path, required=True)
    opts = parser.parse_args()
    output = evaluate(opts.runs.resolve(), opts.data.resolve(), opts.reports.resolve())
    (opts.reports/"plan-state-focus62.json").write_text(json.dumps(output, indent=2)+"\n", "utf8", newline="\n")
