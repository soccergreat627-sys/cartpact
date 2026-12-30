"""Verify the sealed fixed-candidate and live-GLM final32 reports, without any model calls.

matrix() verifies the published summaries against case records. verify_records()
additionally checks the original per-case native94 results and provider meter.
No customer messages, approval scripts or credentials are returned.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory

from . import v94_blind
from .plan_audit import mcnemar_exact, require
from .service_report import file_at


COLUMNS = ("fixed82", "fixed94", "live82", "live94")
PAIRS = (("fixed82", "fixed94"), ("live82", "live94"), ("fixed82", "live82"), ("fixed94", "live94"))
DRIVER = "ac9ac368e9c163bfff73ca12d47477d52c9dea5f504df9465229c14750e402fa"
# Post-run fingerprints of canonical JSON. They identify the first native
# trial and preserve even the per-case prompt/completion split, which is not
# available in the public summary. They never participate in scoring.
LIVE_SHA = "1092022700022f2abf3f0fcc708bb1d9400cda4179bf97b3d78dbe7d971d768d"
RECORD_SHA = {
    "v8": "c2a2e20803d580a5572dbe313d967aead4606d5b299c394e5be240f7f9d5eda6",
    "v9": "bf028c6a6407ba4cb7bdf735fdfda5a1567f95678d2b47764790bf7a65d712b8",
}
MODEL = "glm-4-flashx-250414"
LIMIT = ("Synthetic fixed customer script, real GLM service. Same sealed deck, no live customer simulator "
         "or language judge. Not tau2.")
ROLES = ("planner", "classifier", "picker")
GATES = {"success", "identity", "no_preview", "wrong_preview", "parallel_preview", "not_displayed",
         "turn_error", "unwanted_preview", "approved_not_committed", "open_at_end", "incomplete"}
ROW = {"id", "group", "planned", "steps", "status", "verified", "model_calls"}


def _blob(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode()


def _same(left, right, message):
    # Python treats True as 1 and 1.0 as 1. JSON bytes keep these encodings distinct.
    require(_blob(left) == _blob(right), message)


def _int(value):
    return type(value) is int and 0 <= value <= 2**53-1


def _check_row(row, case, engine):
    require(set(row) == ROW and row["id"] == case["id"] and row["group"] == case["group"],
            "Wrong case id, order or group")
    calls = row["model_calls"]
    require(isinstance(calls, dict) and set(calls) <= set(ROLES)
            and all(_int(n) and n > 0 for n in calls.values()), "Invalid model roles or counts")
    status, steps = row["status"], row["steps"]
    script = case["steps"]
    require(status in GATES | engine.SAFETY and all(_int(row[k]) for k in ("steps", "planned", "verified"))
            and 1 <= steps <= len(script) and row["planned"] == sum(t["consent"] for t in script),
            "Invalid status, trial length or target count")
    step = script[steps-1]
    prior = sum(t["consent"] for t in script[:steps-1])
    current = prior + int(step["consent"])
    verified = row["verified"]
    # done and commits advance together in check_write. This sealed deck has
    # distinct approvals, so a complete pass through the gates cannot fall short.
    require(status != "incomplete", "Impossible final approval count")
    # The frozen driver stops at its first failed gate. All previous approvals
    # were already checked against SQLite, and later approvals cannot count.
    require(prior <= verified <= current, "Impossible verified-operation count")
    if status in {"success", "open_at_end"}:
        require(steps == len(script) and verified == row["planned"], "Incomplete final state")
    if status == "open_at_end":
        require(step["show"] != [], "Open preview after a mandatory closed-state check")
    if status in {"identity", "turn_error", "preview_mutated", "unwanted_preview"}:
        require(verified == current, "Post-write failure before approved write")
    if status in {"ledger_mismatch", "state_mismatch"}:
        require(verified == prior, "Ledger violation counted as verified")
    if status in {"approved_not_committed", "wrong_commit", "missing_decision", "missing_receipt"}:
        require(step["consent"] and verified == prior, "Impossible approval failure")
    if status == "unapproved_commit":
        require(not step["consent"], "Unapproved write on approved turn")
    if status == "no_preview":
        require((step["consent"] and verified == prior) or (step["show"] and verified == current),
                "Unexpected missing preview")
    if status == "unwanted_preview":
        require(step["show"] == [], "Unexpected extra preview")


def _usage(usage, attempted, *, online):
    require(isinstance(usage, dict) and {"attempted", "tokens"} <= usage.keys()
            and all(_int(v) for v in usage.values()) and usage["attempted"] == attempted, "Invalid usage counts")
    good = usage.get("ok", 0)
    statuses = {k: v for k, v in usage.items() if k not in {"attempted", "tokens"}}
    require(all((k in {"ok", "reserved"} or re.fullmatch(r"[345]\d\d", k)) and n > 0
                for k, n in statuses.items()), "Unrecognized provider status")
    attempts = sum(statuses.values())
    # GLMChatClient may retry a 429 up to three times per logical call.
    require((not online or good > 0) and good <= usage["tokens"] <= 150_000 * good
            and attempts-usage.get("429", 0) <= attempted <= attempts <= 4*attempted,
            "Impossible GLM totals or alias-only run")


def _validate(fixed, live, deck, engine):
    sealed = engine.checked_inputs(None)
    _same(deck, sealed, "Different sealed deck, customer turns or targets")
    _same(fixed, v94_blind._verify(v94_blind.FIXTURES, v94_blind.REPORT, engine),
          "Fixed arm differs from the original sealed run")
    require(set(live["arms"]) == set(live["usage"]) == {"v8", "v9"}, "Wrong GLM arms")
    for report in (fixed, live):
        for key in ("v8", "v9"):
            side = report["arms"][key]
            require(set(side) == {"arm", "application", "cases", "summary"} and side["arm"] == key
                    and side["application"] == fixed["arms"][key]["application"], "Different application")
            require(len(side["cases"]) == len(sealed["cases"]), "Incomplete trial set")
            for row, case in zip(side["cases"], sealed["cases"], strict=True):
                _check_row(row, case, engine)
            _same(side["summary"], engine.aggregate(side["cases"]), "Invalid arm summary")
    for arm, usage in live["usage"].items():
        attempted = sum(sum(r["model_calls"].values()) for r in live["arms"][arm]["cases"])
        _usage(usage, attempted, online=True)
    # Use the exact sealed aggregation and pairing implementation. Only the
    # native GLM wrapper's documented metadata can differ from compare().
    expected = engine.compare(live["arms"]["v8"], live["arms"]["v9"])
    expected.update(protocol="fixed_customer_script_live_service_glm", model=MODEL,
                    live_driver_sha256=DRIVER, usage=live["usage"],
                    model_requests_online=sum(u["ok"] for u in live["usage"].values()))
    expected["limits"][0] = LIMIT
    _same(live, expected, "Changed native driver, GLM protocol, aggregation, pairs or usage")
    require(sha256(_blob(live)).hexdigest() == LIVE_SHA, "Different first-trial GLM report")


def _pair(rows, a, b):
    ids = defaultdict(list)
    for row in rows:
        old, new = (row[n]["status"] == "success" for n in (a, b))
        category = ("both_pass" if old else "both_fail") if old == new else "gain" if new else "loss"
        ids[category].append(row["id"])
    gains, losses = len(ids["gain"]), len(ids["loss"])
    return dict(left=a, right=b, planned=len(rows), gains=gains, losses=losses,
                both_pass=len(ids["both_pass"]), both_fail=len(ids["both_fail"]),
                gain_ids=ids["gain"], loss_ids=ids["loss"],
                both_pass_ids=ids["both_pass"], both_fail_ids=ids["both_fail"],
                delta_pp=100*(gains-losses)/len(rows), p=mcnemar_exact(gains, losses))


def _block(rows, engine, usage=None):
    cells = {}
    for name in COLUMNS:
        cases = [dict(row[name], id=row["id"], planned=row["planned"]) for row in rows]
        stats = engine.aggregate(cases)
        ids = defaultdict(list)
        roles = Counter()
        for case in cases:
            ids[case["status"]].append(case["id"])
            roles.update(case["model_calls"])
        # The report only contains per-arm GLM token totals. Do not allocate
        # them to subgroups by proportional estimates or count fixtures as API calls.
        cost = dict(attempted=0, ok=0, tokens=0)
        if name.startswith("live"):
            arm = "v8" if name == "live82" else "v9"
            cost = dict(usage[arm]) if usage is not None else dict(attempted=sum(roles.values()), ok=None, tokens=None)
        cells[name] = dict(**stats, pass_ids=ids.get("success", []), status_ids=dict(ids),
                           fail_ids=[c["id"] for c in cases if c["status"] != "success"],
                           model_calls={k: roles[k] for k in ROLES}, usage=cost)
    patterns = {f"{n:04b}": [] for n in range(16)}
    for row in rows:
        patterns[row["pattern"]].append(row["id"])
    paired = {f"{a}_vs_{b}": _pair(rows, a, b) for a, b in PAIRS}
    return dict(cells=cells, paired=paired, patterns=patterns)


def matrix(fixed: dict, live: dict, deck: dict) -> dict:
    """Recompute the sealed 2 x 2 experiment. Pattern bits follow columns, 1 means passed."""
    try:
        with TemporaryDirectory(prefix="ow-matrix-") as temp:
            engine = v94_blind._materialize(v94_blind.FIXTURES, Path(temp) / "driver")
            _validate(fixed, live, deck, engine)
            inputs = [rep["arms"][key]["cases"] for rep in (fixed, live) for key in ("v8", "v9")]
            rows = []
            for cases in zip(*inputs, strict=True):
                row = {k: cases[0][k] for k in ("id", "group", "planned")}
                row["pattern"] = "".join("1" if r["status"] == "success" else "0" for r in cases)
                for col, case in zip(COLUMNS, cases, strict=True):
                    row[col] = dict(status=case["status"], steps=case["steps"], verified=case["verified"],
                                    model_calls=dict(case["model_calls"]))
                rows.append(row)
            groups = {key: _block([r for r in rows if r["group"] == key], engine)
                      for key in sorted(fixed["groups"])}
            splits = {k: _block([r for r in rows if min(r["planned"], 2) == n], engine)
                      for n, k in enumerate(("no_writes", "single", "multi"))}
            return dict(schema=1, columns=list(COLUMNS), rows=rows, groups=groups, splits=splits,
                        **_block(rows, engine, live["usage"]), model=MODEL, precommit=engine.SEALED_DIGEST,
                        model_requests_online=live["model_requests_online"],
                        live_canonical_sha256=LIVE_SHA,
                        notes=["Single-trial synthetic control experiment. No live customer simulator or NL judge.",
                               "Two-sided exact McNemar p values, unadjusted for multiple comparisons.",
                               "Live token totals are available per arm only. Native billing requires verify_records().",
                               "Verified counts reflect the original SQLite checks before the first failed gate."])
    except (KeyError, IndexError, AttributeError, TypeError, OverflowError) as exc:
        raise ValueError("Malformed matrix inputs") from exc



def _meter(root, labels):
    path = file_at(root, "usage.sqlite")
    require(path.is_file(), "Missing usage ledger")
    costs = {key: {} for key in labels}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        require(db.execute("SELECT id,cap FROM settings").fetchall() == [(1, 26_000_000)],
                "Unrecognized native GLM cap")
        # This database also holds older experiments including a failed alias
        # run. Only the two named native arms are part of this experiment.
        query = """SELECT label,started,done,status,input,output,reserved FROM usage
                   WHERE label LIKE 'native94-v8/%' OR label LIKE 'native94-v9/%'"""
        for label, start, end, status, inputs, outputs, reserve in db.execute(query):
            require(label in costs, "Unexpected case or another billed trial")
            require(isinstance(start, (float, int)) and start > 0 and
                    (status == "reserved" or isinstance(end, (float, int)) and end >= start),
                    "Unfinished or invalid billing record")
            if status == "ok":
                require(_int(inputs) and _int(outputs) and inputs > 0 and inputs + outputs == reserve <= 150_000,
                        "Invalid settled usage")
            elif status == "reserved":
                require(end is None and inputs is None and outputs is None and reserve == 150_000,
                        "Invalid open reservation")
            else:
                require(re.fullmatch(r"[345]\d\d", status) and inputs == outputs == 0
                        and reserve == (0 if status == "429" else 150_000), "Invalid rejected request")
            entry = costs[label].setdefault(status, dict(requests=0, inputs=0, outputs=0))
            entry["requests"] += 1
            entry["inputs"] += inputs or 0
            entry["outputs"] += outputs or 0
    return costs


def _counts(usage, attempted):
    cost = Counter(attempted=attempted, tokens=0)
    for key, values in usage.items():
        cost[key] += values["requests"]
        cost["tokens"] += values["inputs"] + values["outputs"]
    _usage(cost, attempted, online=False)
    return cost


def verify_records(live: dict, runs: Path) -> dict:
    """Verify native first trials and their usage in a local v9lab directory.

    The per-turn retail database is temporary. This re-verifies the sealed
    driver's records and the permanent provider meter, not deleted retail DBs.
    """
    matrix(json.loads(v94_blind.REPORT.read_bytes()), live,
           json.loads((v94_blind.FIXTURES / "deck.json").read_bytes()))
    root = Path(runs).resolve()
    labels = {f"native94-{arm}/{i}/1" for arm, side in live["arms"].items() for i in range(len(side["cases"]))}
    usage, hashes = {}, {}
    try:
        meter = _meter(root, labels)
        for arm, side in live["arms"].items():
            folder = file_at(root, "native94-" + arm)
            require(folder.is_dir() and {f.name for f in folder.iterdir()} ==
                    {f"{i}.json" for i in range(len(side["cases"]))}, "Missing or extra first-trial records")
            records = []
            cost = Counter()
            for i, row in enumerate(side["cases"]):
                result = file_at(root, folder.name, f"{i}.json")
                require(result.is_file(), "Missing first-trial record")
                original = json.loads(result.read_bytes())
                entry = meter[f"{folder.name}/{i}/1"]
                _same(original, dict(row=row, usage=entry), "First trial differs from report or usage ledger")
                cost.update(_counts(entry, sum(row["model_calls"].values())))
                records.append(original)
            _same(dict(cost), live["usage"][arm], "Provider totals differ from GLM report")
            usage[arm] = dict(cost)
            hashes[arm] = sha256(_blob(records)).hexdigest()
            require(hashes[arm] == RECORD_SHA[arm], "Different first-trial GLM records")
    except (OSError, sqlite3.Error, TypeError) as exc:
        raise ValueError("Invalid native GLM first-trial archive") from exc
    return dict(verified=True, records=len(labels), usage=usage, row_sha256=hashes)
