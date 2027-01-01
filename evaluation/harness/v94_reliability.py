"""Per-script reliability on the 32-case synthetic GLM experiment.

Keep the initial results separate. Pairs are scripts, never pooled trials.
No external requests. Refuse missing cells, extra trials or unreconciled usage.
"""

from collections import Counter
from contextlib import closing
from hashlib import sha256
import argparse
import json
from pathlib import Path
import sqlite3

from .plan_audit import require
from .v94_matrix import _check_row, _counts, _pair, verify_records, matrix
from .v94_repeat import jobs, protocol

REPORTS = Path("reports/archive")
ARMS = ("v8", "v9")


def read(p):
    return json.loads(p.read_text("utf8"))


def digest(path):
    return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def reliability(samples):
    """Exactly three outcomes per distinct customer script."""
    ids = [s["id"] for s in samples]
    require(len(set(ids)) == len(ids) > 0, "Empty or duplicate script IDs")
    result = {}
    paired = {}
    for arm in ARMS:
        require(
            all(len(s[arm]) == 3 and all(type(b) is bool for b in s[arm]) for s in samples),
            "Missing observed run",
        )
        rates = [sum(s[arm][n] for s in samples) for n in range(3)]
        result[arm] = dict(
            trials=rates,
            total=sum(rates),
            runs=3 * len(ids),
            first=rates[0],
            all_three=sum(all(s[arm]) for s in samples),
            any_three=sum(any(s[arm]) for s in samples),
            inconsistent=[s["id"] for s in samples if len(set(s[arm])) > 1],
            histogram=[sum(sum(s[arm]) == i for s in samples) for i in range(4)],
        )
    for key, metric in [("first", lambda r: r[0]), ("all_three", all), ("any_three", any)]:
        rows = [
            dict(id=s["id"], **{a: dict(status="success" if metric(s[a]) else "fail") for a in ARMS})
            for s in samples
        ]
        paired[key] = _pair(rows, *ARMS)
    return dict(scripts=len(ids), arms=result, paired=paired)


def summarize(first, extra, engine):
    deck = engine.checked_inputs(None)
    require(list(sorted(extra)) == list(ARMS), "Unexpected versions")
    rows = []
    for arm in ARMS:
        require(len(extra[arm]) == 2, "Repeat twice")
        for later in extra[arm]:
            require(len(later) == len(deck["cases"]), "Incomplete trial")
            for row, case in zip(later, deck["cases"], strict=True):
                _check_row(row, case, engine)
    summaries = {}
    for arm in ARMS:
        sets = [first["arms"][arm]["cases"], *extra[arm]]
        summaries[arm] = [engine.aggregate(r) for r in sets]
    for i, case in enumerate(deck["cases"]):
        entry = dict(id=case["id"], group=case["group"], planned=sum(s["consent"] for s in case["steps"]))
        for arm in ARMS:
            obs = [first["arms"][arm]["cases"][i], *[t[i] for t in extra[arm]]]
            entry[arm] = [r["status"] == "success" for r in obs]
        rows.append(entry)
    return dict(
        all=reliability(rows),
        multi=reliability([r for r in rows if r["planned"] >= 2]),
        rows=rows,
        by_trial=summaries,
    )


def analyze(runs):
    live = protocol()
    engine = live.driver(Path("evaluation/fixtures/v9_blind/final32").resolve())
    prereg = read(REPORTS / "plan-v94-protocol.json")
    first = read(REPORTS / "plan-v94-live.json")
    require(
        prereg["initial"] == digest(REPORTS / "plan-v94-live.json")
        and prereg["code"] == digest(Path(__file__).with_name("v94_repeat.py"))
        and prereg["deck"] == engine.SEALED_DIGEST
        and prereg["applications"] == live.APPLICATIONS,
        "Protocol changed",
    )
    matrix(read(REPORTS / "plan-v94-blind.json"), first, engine.checked_inputs(None))
    verify_records(first, runs)
    db = runs / "usage.sqlite"
    labels = {k for a in ARMS for _, _, k in jobs(a)}
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as con:
        found = {r[0] for r in con.execute("SELECT DISTINCT label FROM usage WHERE label LIKE 'rep94-%'")}
    require(found <= labels, "Foreign trial label")
    extra = {a: [[], []] for a in ARMS}
    usage = {}
    for arm in ARMS:
        counts = Counter(first["usage"][arm])
        folder = runs / ("rep94-" + arm)
        require(
            {p.name for p in folder.glob("*.json")} == {f"{i}-{n}.json" for i, n, _ in jobs(arm)},
            "Unplanned repeat",
        )
        for i, n, key in jobs(arm):
            payload = read(folder / f"{i}-{n}.json")
            row = payload["row"]
            ledger = live.totals(db, key)
            require(ledger == payload["usage"], "Repeat usage mismatch")
            counts.update(_counts(ledger, sum(row["model_calls"].values())))
            extra[arm][n - 2].append(row)
        usage[arm] = dict(counts)
    return dict(
        schema=1,
        protocol=prereg,
        usage=usage,
        extra_trials=extra,
        limits=[
            "Fixed synthetic customer script, three observed trials per application, GLM service only.",
            "First results known before precommitting two repeats. This is not an independent test set.",
            "All three and any of three count scripts. Repeated calls may be correlated.",
        ],
        **summarize(first, extra, engine),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=REPORTS / "plan-v94-reliability.json")
    args = parser.parse_args()
    result = analyze(args.runs.resolve())
    protocol().write(args.out, result)
    print(result["all"]["arms"])
