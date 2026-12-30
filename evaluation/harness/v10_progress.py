"""Where did a free-dialogue task get lost? Condition only on the *old* disclosure tags.

This is a retrospective partition, not an assertion about what another simulated user
said. Keep all tasks. One customer can have many actions, so all changes including the
descriptive two-sided sign test are calculated over paired tasks.
"""

import json
from collections import Counter
from math import comb
from evaluation.harness.v10_report import FILES, REPORTS, read, stages


def loss(record, refs):
    if record["success"]:
        return "passed"
    if not record["valid"]:
        return "incomplete"
    if record["reference_error"]:
        return "reference_error"
    if record["db"] == "pass":
        return "language" if record["nl"] == "fail" else "other"
    if not record["matched"]:
        return "no_match"
    if record["matched"] < refs:
        return "partial_match"
    if record["unmatched"]:
        return "extra_write"
    return "db_despite_exact"


def signed(diffs):
    pos = sum(d > 0 for d in diffs)
    neg = sum(d < 0 for d in diffs)
    n = pos + neg
    p = min(1.0, 2 * sum(comb(n, x) for x in range(min(pos, neg) + 1)) / (2**n))
    return dict(higher=pos, lower=neg, tied=len(diffs) - n, sign_p=p)


def group(cases, arms):
    left, right = arms
    result = {"n": len(cases), "references": sum(c["refs"] for c in cases)}
    for arm in arms:
        if any(
            not (
                0 <= c[arm]["matched"] <= c["refs"]
                and c[arm]["matched"] + c[arm]["unmatched"] == c[arm]["written"]
            )
            for c in cases
        ):
            raise ValueError("Inconsistent number of writes")
        counts = Counter(loss(c[arm], c["refs"]) for c in cases)
        result[arm] = dict(
            passed=sum(c[arm]["success"] for c in cases),
            db_pass=sum(c[arm]["db"] == "pass" for c in cases),
            matched=sum(c[arm]["matched"] for c in cases),
            unmatched=sum(c[arm]["unmatched"] for c in cases),
            matched_all=sum(c[arm]["matched"] == c["refs"] for c in cases),
            failure_partition=dict(counts),
        )
    result["gain_ids"] = sorted(
        c["task"] for c in cases if c[right]["success"] and not c[left]["success"]
    )
    result["loss_ids"] = sorted(
        c["task"] for c in cases if c[left]["success"] and not c[right]["success"]
    )
    result["matched_change"] = signed([c[right]["matched"] - c[left]["matched"] for c in cases])
    return result


def build(base=REPORTS):
    by_id = stages(read(base / "plan-v10-disclosure.json"))
    report = {}
    for name in FILES:
        pair = read(base / f"plan-v10-{name}.json")
        rows = [c for c in pair["cases"] if c["group"] == "multi"]
        if len(rows) != len(by_id) or {c["task"] for c in rows} != set(by_id):
            raise ValueError("Expected the original 44 tasks")
        if sum(c["refs"] for c in rows) != 116 or any(c["refs"] < 2 for c in rows):
            raise ValueError("Different reference actions")
        result = {"all": group(rows, pair["arms"])}
        for stage in sorted(set(by_id.values())):
            result[stage] = group([c for c in rows if by_id[c["task"]] == stage], pair["arms"])
        report[name] = result
    return dict(
        notes=[
            "Groups are fixed using the historical V9.4 cents run only. Later runs use fresh customer conversations.",
            "Failure priority: strict pass, invalid, reference error, DB pass but language/other issue, "
            "then no match, partial, extra, exact actions but database mismatch.",
            "The descriptive exact sign test counts tasks with more or fewer matched actions and excludes ties. "
            "It does not estimate the probability of passing. Multiple exploratory tests are not adjusted.",
        ],
        pairs=report,
    )


if __name__ == "__main__":
    (REPORTS / "plan-v10-progress.json").write_text(
        json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf8", newline="\n"
    )
