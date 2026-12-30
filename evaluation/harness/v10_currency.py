"""Read-only currency replay of actual RetailStore commits.

Run python -m evaluation.harness.v10_currency --runs BATCH [--compare OTHER]
[--expect cents] [--compare-expect tau2-float] [--count 114] [--out NEW.json].
Each input is a completed batch with numeric case/trial-N/retail.sqlite files.
The only data inputs are the original retail seed and those business ledgers.
This audit makes no inference about task correctness, rewards or success.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3

from mcp_tools import retail_domain as domain

DEFAULT_SEED = (
    Path(__file__).resolve().parents[1] / "data/tau_retail/upstream_data/tau2/domains/retail/db.json"
)
FORMATS = ("cents", "tau2-float")
MONEY = {
    "modify_items": "price_difference",
    "exchange": "price_difference",
    "return": "refund_amount",
    "cancel": "refund_amount",
    "modify_payment": "amount",
}
CENT = Decimal("0.01")


class AuditError(ValueError):
    """An invariant could not be established. Reasons never contain customer data."""


def require(ok, reason):
    if not ok:
        raise AuditError(reason)


def amount(value):
    require(type(value) in (float, int) and math.isfinite(value), "Invalid currency value")
    return Decimal(str(value))


def stable(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Commit:
    kind: str
    owner: str
    args: dict
    preview: dict
    text: str
    refund_cents: int | None


def _visible(db, preview):
    fields = (preview["client_user_id"], preview["conv_id"], preview["displayed_turn"])
    rows = db.execute(
        "SELECT content_json FROM conversation_log WHERE client_user_id=? AND conv_id=? AND turn=? AND kind='assistant'",
        fields,
    )
    for row in rows:
        content = json.loads(row["content_json"])
        text = (
            content
            if isinstance(content, str)
            else "".join(block.get("text", "") for block in content if isinstance(block, dict))
        )
        if preview["display_text"] and preview["display_text"] in text:
            return True
    return False


def _commits(db):
    """Follow database execution order, including repeated item IDs without sorting."""
    receipts = {r["op_id"]: r for r in db.execute("SELECT * FROM action_operations")}
    pending = {r["op_id"]: r for r in db.execute("SELECT * FROM pending_actions WHERE status='consumed'")}
    require(receipts.keys() == pending.keys(), "Receipt and consumed-preview sets disagree")
    calls = []
    owners = {}
    bindings = ("client_user_id", "conv_id", "retail_user_id", "order_id")
    events = db.execute("SELECT * FROM retail_events ORDER BY event_id")
    for event in events:
        name = event["event_type"]
        session = (event["client_user_id"], event["conv_id"])
        if name == "identity_bound":
            owners[session] = event["retail_user_id"]
        if not (name.endswith("_executed") or name == "return_requested"):
            continue
        op = event["op_id"]
        require(op in receipts, "Duplicate or orphan execution event")
        record = receipts.pop(op)
        require(owners.get(session) == record["retail_user_id"], "Execution has no matching account binding")
        view = pending[op]
        kind = record["kind"]
        args = json.loads(record["args_json"])
        payload = json.loads(event["payload_json"])
        require(
            kind in domain.WRITE_KINDS.values() and domain.canonical_args(kind, args) == args,
            "Unknown action or noncanonical payload",
        )
        require(
            name == ("return_requested" if kind == "return" else kind + "_executed")
            and all(record[k] == view[k] == event[k] for k in bindings)
            and record["order_id"] == args.get("order_id")
            and record["kind"] == view["kind"] == payload["kind"]
            and args == json.loads(view["args_json"]) == payload["args"],
            "Execution identity or payload mismatch",
        )
        prepared = list(
            db.execute("SELECT * FROM retail_events WHERE op_id=? AND event_type=?", (op, kind + "_prepared"))
        )
        require(
            len(prepared) == 1
            and all(view[k] == prepared[0][k] for k in bindings)
            and json.loads(prepared[0]["payload_json"])["args"] == args,
            "Prepared operation differs",
        )
        seen = list(
            db.execute(
                "SELECT * FROM retail_events WHERE op_id=? AND event_type=?", (op, kind + "_displayed")
            )
        )
        require(
            len(seen) == 1
            and prepared[0]["event_id"] < seen[0]["event_id"] < event["event_id"]
            and all(view[k] == seen[0][k] for k in bindings)
            and json.loads(seen[0]["payload_json"])["turn"] == view["displayed_turn"]
            and _visible(db, view),
            "No matching earlier displayed preview",
        )
        decision = db.execute(
            "SELECT turn,approved,category FROM confirmation_decisions "
            "WHERE client_user_id=? AND conv_id=? AND op_id=? AND created_at<=? ORDER BY turn DESC LIMIT 1",
            (record["client_user_id"], record["conv_id"], op, view["consumed_at"]),
        ).fetchone()
        require(
            decision
            and view["prepared_turn"] <= view["displayed_turn"] < decision["turn"]
            and decision["approved"] == 1
            and decision["category"] == "unconditional_approve",
            "Missing later approval for consumed preview",
        )
        calls.append(
            Commit(
                kind,
                record["retail_user_id"],
                args,
                json.loads(view["preview_json"]),
                view["display_text"],
                view["amount_cents"],
            )
        )
    require(not receipts, "Receipts without execution events")
    return calls


def _money_check(call, preview):
    """Validate the structured amount and the English quote when the UI renders one."""
    field = MONEY.get(call.kind)
    if field is None:
        require(call.refund_cents is None, "Unexpected monetary metadata")
        return
    value = amount(preview[field])
    require(value == value.quantize(CENT) and value == amount(call.preview[field]), "Preview amount mismatch")
    expected = int(value * 100) if field == "refund_amount" else None
    require(call.refund_cents == expected, "Refund metadata disagrees")
    if field == "amount":
        # Payment-method previews name the old/new methods but don't render a sum.
        return
    if field == "price_difference":
        label = "Price difference"
        direction = " to pay" if value > 0 else " to refund" if value < 0 else ""
    else:
        label = "Estimated refund amount" if call.kind == "return" else "Refund amount"
        direction = ""
    prefix = label + ": $"
    lines = [s.strip() for s in call.text.splitlines() if s.startswith(prefix)]
    require(len(lines) == 1, "Missing or ambiguous rendered monetary line")
    line = lines[0][len(prefix) :]
    match = re.fullmatch(r"(\d+(?:,\d{3})*\.\d{2})(.*)", line)
    require(match and Decimal(match[1].replace(",", "")) == abs(value), "Displayed monetary value differs")
    if field == "price_difference":
        require(match[2] == direction, "Displayed charge direction differs")


def _same_except_posting(cents, native, order, kind):
    """Only a newly appended transaction's raw amount may change, never the settlement."""
    if cents == native:
        return Decimal(0)
    require(kind == "modify_items" and order is not None, "Unexpected non-item currency delta")
    i = len(order["payment_history"])
    left, right = cents["payment_history"], native["payment_history"]
    require(len(left) == len(right) == i + 1, "Posting history changed")
    x, y = amount(left[i]["amount"]), amount(right[i]["amount"])
    # Compare the entire new order after neutralizing exactly one allowed scalar.
    fixed = {**native, "payment_history": [*right[:i], {**right[i], "amount": left[i]["amount"]}]}
    require(cents == fixed, "Non-amount order fields changed")
    gap = abs(x - y)
    require(
        x > 0 and y > 0 and x == y.quantize(CENT) and gap <= Decimal("1e-8"),
        "Changed sign, zero boundary or settlement",
    )
    return gap


def replay(seed, calls):
    """Apply the *same* account, arguments, multiplicities and execution order twice."""
    # domain.apply_write works on copies of the order and user. The catalogue is read-only.
    states = {mode: {k: dict(v) for k, v in seed.items()} for mode in FORMATS}
    gaps = []
    for call in calls:
        oid = call.args.get("order_id")
        old = states["cents"]["orders"].get(oid)
        require(
            call.owner in seed["users"]
            and (
                (call.kind == "modify_user_address" and oid is None) or (old and old["user_id"] == call.owner)
            ),
            "Invalid owner or order",
        )
        prior_histories = (
            {mode: state["orders"][oid]["payment_history"] for mode, state in states.items()} if oid else {}
        )
        produced = []
        for mode, state in states.items():
            prior = state["orders"].get(oid)
            # Previously introduced sub-cent values may persist in later address edits.
            order, user, preview = domain.apply_write(
                call.kind, call.args, prior, state["users"][call.owner], state["products"], amount_format=mode
            )
            state["users"][call.owner] = user
            if oid is not None:
                state["orders"][oid] = order
            produced.append((order, user, preview))
        (a, user_a, quote_a), (b, user_b, quote_b) = produced
        require(user_a == user_b and quote_a == quote_b, "Balance, user or confirmation changed")
        _money_check(call, quote_a)
        if call.kind == "modify_address":
            # A later edit must not erase, create or change a previous payment difference.
            for mode, after in zip(FORMATS, (a, b), strict=True):
                require(after["payment_history"] == prior_histories[mode], "Address edit changed payments")
            b = {**b, "payment_history": a["payment_history"]}
        gap = _same_except_posting(a, b, old, call.kind)
        if gap:
            gaps.append(gap)
    return states, gaps


def _terminal(db, state):
    for table, key in (("orders", "order_id"), ("users", "user_id"), ("products", "product_id")):
        source = state[table]
        seen = set()
        fields = {"orders": ",status,user_id", "users": ",zip", "products": ""}[table]
        for record in db.execute(f"SELECT {key},payload{fields} FROM {table}"):
            id_ = record[key]
            row = json.loads(record["payload"])
            require(
                id_ in source and id_ not in seen and row == source[id_],
                "Observed business data cannot be reproduced from ordered commits",
            )
            if table == "orders":
                require(
                    record["status"] == row["status"] and record["user_id"] == row["user_id"],
                    "Order index disagrees with stored order",
                )
                require(
                    stable(row["payment_history"]) == stable(source[id_]["payment_history"]),
                    "Serialized payment history changed",
                )
            if table == "users":
                require(record["zip"] == str(row["address"]["zip"]), "Address index differs")
            seen.add(id_)
        require(seen == source.keys(), "Missing business rows")


def _closed_file(path):
    require(path.is_file() and not path.is_symlink(), "Missing or redirected retail database")
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        require(not sidecar.exists() or not sidecar.stat().st_size, "Audit requires a checkpointed database")
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def audit_case(path, seed, seed_digest, expected=None):
    path = Path(path)
    before = _closed_file(path)
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        meta = {r["key"]: r["value"] for r in db.execute("SELECT key,value FROM meta")}
        mode = meta["amount_format"]
        require(
            mode in FORMATS and (expected is None or mode == expected), "Unexpected recorded currency mode"
        )
        require(meta["seed_sha256"] == seed_digest, "Seed digest mismatch")
        calls = _commits(db)
        states, gaps = replay(seed, calls)
        _terminal(db, states[mode])
    require(_closed_file(path) == before, "Database changed while being audited")
    # Internal-only comparison token. Never serialize action arguments or customer-specific digests.
    ordered = tuple(
        (c.kind, c.owner, stable(c.args), stable({k: c.preview[k] for k in MONEY.values() if k in c.preview}))
        for c in calls
    )
    report = dict(
        mode=mode,
        operations=len(calls),
        kinds=dict(Counter(c.kind for c in calls)),
        amount_previews=sum(c.kind in MONEY for c in calls),
        amount_rendered=sum(c.kind in MONEY and c.kind != "modify_payment" for c in calls),
        status="no_writes" if not calls else "subcent_only" if gaps else "identical",
        changed_postings=len(gaps),
        max_abs_gap=str(max(gaps, default=Decimal(0))),
    )
    return report, ordered


def inventory(root):
    root = Path(root)
    require(root.is_dir(), "Batch directory not found")
    paths = {}
    for case in root.iterdir():
        if not case.name.isdecimal() or not case.is_dir():
            continue
        trials = list(case.glob("trial-*"))
        require(trials, "Case has no trial directory")
        for folder in trials:
            m = re.fullmatch(r"trial-(\d+)", folder.name)
            require(
                m and folder.is_dir() and not folder.is_symlink() and not case.is_symlink(),
                "Invalid trial path",
            )
            key = (int(case.name), int(m[1]))
            require(key not in paths, "Duplicate case and trial")
            paths[key] = folder / "retail.sqlite"
    require(paths, "No completed trials")
    return paths


def batch(paths, seed, digest, expected):
    cases = []
    traces = {}
    modes = set()
    for (case, trial), path in sorted(paths.items()):
        try:
            row, trace = audit_case(path, seed, digest, expected)
        except AuditError as exc:
            raise AuditError(f"Case {case} trial {trial}: {exc}") from None
        except (
            sqlite3.Error,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            ArithmeticError,
            domain.DomainError,
        ):
            raise AuditError(f"Case {case} trial {trial}: invalid business records") from None
        cases.append(dict(case=case, trial=trial, **row))
        traces[case, trial] = trace
        modes.add(row["mode"])
    require(len(modes) == 1, "Mixed currency formats within one batch")
    counts = Counter(r["status"] for r in cases)
    totals = {
        k: sum(r[k] for r in cases)
        for k in ("operations", "amount_previews", "amount_rendered", "changed_postings")
    }
    summary = dict(
        cases=len(cases),
        mode=next(iter(modes)),
        outcomes=dict(counts),
        **totals,
        max_abs_gap=str(max(Decimal(r["max_abs_gap"]) for r in cases)),
    )
    return dict(summary=summary, cases=cases), traces


def audit(runs, *, seed=DEFAULT_SEED, compare=None, expect=None, compare_expect=None, count=None):
    """Fail closed on incomplete records. Returns no customer values or official score."""
    raw = Path(seed).read_bytes()
    digest = sha256(raw).hexdigest()
    db = json.loads(raw)
    paths = inventory(runs)
    require(count is None or len(paths) == count, "Unexpected number of trials")
    require(compare is not None or compare_expect is None, "Missing second batch")
    first, left = batch(paths, db, digest, expect)
    output = dict(
        schema=1,
        seed_sha256=digest,
        first=first,
        method="observed_commits_only",
        limits=[
            "No task data, grading output, or reference actions are used.",
            "Both serializations replay the same observed actions in event order.",
            "Sub-cent differences are restricted to new item-change payment amounts.",
            "A successful audit validates consistency only. It does not imply task success.",
            "Payment-method changes have a structured amount but no rendered price line.",
        ],
    )
    if compare is not None:
        other = inventory(compare)
        require(paths.keys() == other.keys(), "Batch trial sets differ")
        output["second"], right = batch(other, db, digest, compare_expect)
        paired = {"same_empty": [], "same_actions": [], "different_actions": []}
        for key in sorted(paths):
            group = (
                "different_actions"
                if left[key] != right[key]
                else "same_actions" if left[key] else "same_empty"
            )
            paired[group].append(dict(case=key[0], trial=key[1]))
        output["paired"] = paired
    return output


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--runs", required=True, type=Path)
    cli.add_argument("--compare", type=Path)
    cli.add_argument("--seed", type=Path, default=DEFAULT_SEED)
    cli.add_argument("--expect", choices=FORMATS)
    cli.add_argument("--compare-expect", choices=FORMATS)
    cli.add_argument("--count", type=int)
    cli.add_argument("--out", type=Path)
    args = cli.parse_args(argv)
    if args.out and (args.out.suffix != ".json" or args.out.exists()):
        cli.error("Use an unused JSON report path")
    result = audit(
        args.runs,
        seed=args.seed,
        compare=args.compare,
        expect=args.expect,
        compare_expect=args.compare_expect,
        count=args.count,
    )
    if args.out:
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(
        json.dumps({k: v["summary"] for k, v in result.items() if k in ("first", "second")}, sort_keys=True)
    )


if __name__ == "__main__":
    main()
