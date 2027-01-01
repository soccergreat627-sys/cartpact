"""Build a self-contained comparison from audited batches. No raw conversations."""

from pathlib import Path
import argparse
import json

REPORTS = Path(__file__).resolve().parents[2] / "reports" / "archive"
FILES = ("cents", "native", "iteration", "first")
FIELDS = (
    "success",
    "valid",
    "db",
    "nl",
    "turns",
    "written",
    "matched",
    "unmatched",
    "no_preview",
    "reference_error",
    "service_requests",
    "service_tokens",
    "writes_without_approval",
    "wrong_owner_writes",
)


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def audit_block(data):
    arms = data["arms"]
    if len(arms) != 2 or len(set(arms)) != 2:
        raise ValueError("Need a pair")
    left, right = arms
    cases = data["cases"]
    if len({r["task"] for r in cases}) != 114 or len(cases) != 114:
        raise ValueError("Incomplete batch")
    if sum(r["group"] == "multi" for r in cases) != 44:
        raise ValueError("Different cohort")
    if any((r["refs"] >= 2) != (r["group"] == "multi") for r in cases):
        raise ValueError("Incorrect cohort label")
    pvals = {}
    for label, subset in [("all", data), *data["groups"].items()]:
        if label not in ("all", "multi", "one", "zero"):
            continue
        selected = [c for c in cases if label == "all" or c["group"] == label]
        for arm in arms:
            summary = subset["summary"][arm]
            if summary["planned"] != len(selected) or any(
                sum(c[arm][k] for c in selected) != summary[k]
                for k in ("success", "written", "matched", "turns")
            ):
                raise ValueError("Invalid audit totals")
        pvals[label] = subset["paired"][left + "_vs_" + right]["p"]
    return dict(
        arms=arms,
        p=pvals,
        rows=[
            dict(
                id=r["task"],
                refs=r["refs"],
                group=r["group"],
                error=r["reference_error"],
                sides=[{k: r[a][k] for k in FIELDS} for a in arms],
            )
            for r in cases
        ],
    )


def fixtures(base):
    old = read(base / "plan-v94-live.json")
    new = read(base / "plan-v10-live.json")
    latest = read(base / "plan-v10-fixed.json")
    fixed = [r for r in latest["details"]["cases"] if r["planned"] > 1]
    if len(fixed) != 24:
        raise ValueError("Unexpected fixed split")
    if set(new["arms"]) != {"v94", "v10"}:
        raise ValueError("Wrong sealed arms")
    blind = [new["arms"][a].get("summary", new["arms"][a])["passed"] for a in ("v94", "v10")]
    old_multi = [r for r in old["arms"]["v9"]["cases"] if r["planned"] > 1]
    if len(old_multi) != 24:
        raise ValueError("Unexpected legacy cohort")
    return dict(
        blind=blind,
        old=sum(r["status"] == "success" for r in old_multi),
        offline=sum(r["status"] == "success" for r in fixed),
    )


def stages(disclosure):
    index = {}
    for k, n in (("first", 5), ("later", 21), ("partial", 14), ("conflict", 4)):
        ids = disclosure["free"]["by_stage"][k]["ids"]
        if len(ids) != n or any(type(i) is not int for i in ids):
            raise ValueError("Invalid disclosure split")
        for i in ids:
            if i in index:
                raise ValueError("Disclosure splits overlap")
            index[i] = k
    if set(index) != set(disclosure["free"]["ids"]):
        raise ValueError("Disclosure input incomplete")
    return index


def build(base):
    data = {k: audit_block(read(base / f"plan-v10-{k}.json")) for k in FILES}
    data["experiments"] = fixtures(base)
    data["timeline"] = read(base / "plan-v10-traces.json")
    data["stage"] = stages(read(base / "plan-v10-disclosure.json"))
    if any(
        {r["id"] for r in data[k]["rows"] if r["group"] == "multi"} != set(data["stage"]) for k in FILES
    ):
        raise ValueError("Inconsistent multi-task split")
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace(
        "<", r"\u003c"
    )
    template = Path(__file__).with_name("v10_view.html").read_text("utf8")
    if template.count("/*AUDITS*/") != 1:
        raise ValueError("Invalid embedded data slot")
    return template.replace("/*AUDITS*/", body)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--reports", type=Path, default=REPORTS)
    args = ap.parse_args()
    html = build(args.reports)
    (args.reports / "plan-v10.html").write_text(html, encoding="utf-8", newline="\n")
    print("Verified 4 paired reports, 114 tasks each.")


if __name__ == "__main__":
    main()
