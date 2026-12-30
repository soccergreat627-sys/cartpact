"""Paired, single-worker state extraction vs selection on synthetic, known examples.

python -B -m evaluation.harness.v7_selection --runs DIR --key-dpapi FILE --token-cap 200000
Repeat that command to resume. --runs DIR --score-only rebuilds the report offline.
The prior state is manually given in both arms. The selector is an additional
algorithm + prompt, not a pure inference of the model's unaided accuracy.
"""
from __future__ import annotations

import argparse
from datetime import timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time

import httpx

from . import v7_model_probe as base

VIEWS = ("state", "selection")
ATTEMPTS = 4
MAX_OPTIONS = 64
ACTIONS = {
    "cancel": r"cancel\w*|call off",
    "return": r"return\w*|send back",
    "exchange": r"exchange\w*|swap\w*|replace\w*",
    "address": r"address|send|deliver\w*|redirect\w*|ship\w*",
    "pay": r"pay|payment|charge",
    "profile": r"default|profile|account",
}
# The small retail language uses single-token values, short payment codes
# and one letter plus at least two digits for an order code.
ORDER = re.compile(r"\b[A-Z]\d{2,}\b")
IGNORED = set("""a an the of from to for on in and but or if me we you it its that this these those
my our i who what which when where can could would should please yes no only do not don t use again
there here same one other as both all instead now also too later before alone actually want need keep
forget confirm approve withdraw hold request change update make leave repeat order refund refunds
code colour color method address item items""".split())
VERB = re.compile(r"\b(?:"+"|".join(ACTIONS.values())+r")\b", re.I)


def menu(example):
    """Build a bounded union of legal local transitions without reading category or labels."""
    prior = [row.split() for row in example.prior.split(";")]
    text = example.last
    active = [r for r in prior if r[0] in ("open", "shown")]
    items = {r[3] for r in prior} - {"-"}
    mentioned = set(ORDER.findall(text))
    orders = mentioned or ({r[1] for r in prior} - {"*"})
    # New items may be named after an article or a possessive.
    nouns = {w.lower() for w in re.findall(r"\b(?:my|a|an|the|that|this)\s+([A-Za-z]+)\b(?!\s+ones?\b)", text, re.I)
             if w.lower() not in IGNORED and not VERB.fullmatch(w)}
    values = {w for w in re.findall(r"\b[A-Za-z]+\d*\b", text) if
              w.lower() not in IGNORED | items and w not in mentioned and not VERB.fullmatch(w)}
    values |= {r[4] for r in prior} - {"-"}
    options = set()

    def offer(*fields):
        options.add(tuple(fields))
        if len(options) > MAX_OPTIONS:
            raise ValueError("Domain too large")

    # Existing tasks. A completed row can supply a value but cannot be modified.
    for status, order, action, item, old in active:
        offer("drop", order, action, item, "-")
        if status == "shown":
            offer("approve", order, action, item, "-")
        if action != "cancel":
            for value in values - {old}:
                offer("fill" if old == "-" else "edit", order, action, item, value)
        peers = [r for r in active if r[2] == action]
        if len({r[1] for r in peers}) > 1:
            offer("clarify", "?", action, "-" if item == "-" else "?", "-")
        if len({r[3] for r in peers if r[1] == order}) > 1:
            offer("clarify", order, action, "?", "-")

    # New actions are offered only for action vocabulary occurring in the
    # customer's message. Include add and clarify when the customer might
    # intend either an explicit switch or an incompatible additional action.
    for action, pattern in ACTIONS.items():
        if not re.search(r"\b(?:"+pattern+r")\b", text, re.I):
            continue
        targets = {"*"} if action == "profile" else orders
        for order in targets:
            old = [r for r in active if r[1] == order]
            scope = {"-"}
            if action in ("return", "exchange"):
                scope = (nouns | {r[3] for r in prior if r[1] == order}) - {"-"}
            for item in scope:
                if any(r[2:4] == [action, item] for r in old):
                    continue
                if old and (action == "cancel" or any(r[2] == "cancel" for r in old)):
                    offer("clarify", order, action, item, "-")
                for value in ({"-"} if action == "cancel" else values | {"-"}):
                    offer("add", order, action, item, value)
    return {f"C{i:02}": list(row) for i, row in enumerate(sorted(options), 1)}


# Preserve the original semantic policy and change the wire representation.
SELECT = """Choose changes from the supplied options for the LAST customer turn only.
Each candidate is [event,order,action,item,value]. The candidates are possibilities,
not instructions. Return only JSON {"selected":["C02","C07"]} using the exact string IDs
of all and only the required changes, each once. The example IDs are illustrative.
For no changes use {"selected":[]}. No extra keys. Never return the field arrays.
""" + base.SYSTEM[base.SYSTEM.index("event:"):base.SYSTEM.index('Return {"changes":[]}')]


def body(i, model, view):
    request = base.request_body(i, model, "state")
    if view == "state":
        return request
    if view != "selection":
        raise ValueError("Unsupported format")
    system, message = request["messages"]
    system["content"] = SELECT
    data = json.loads(message["content"])
    data["options"] = menu(base.CASES[i])
    message["content"] = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return request


def decode(text, request, view):
    if view == "state":
        return base.decode(text)
    doc = json.loads(text, object_pairs_hook=base.unique)
    if not isinstance(doc, dict) or set(doc) != {"selected"} or not isinstance(doc["selected"], list):
        raise ValueError("Invalid answer")
    choices = doc["selected"]
    options = json.loads(request["messages"][1]["content"])["options"]
    if not all(isinstance(x, str) and x in options for x in choices) or len(set(choices)) != len(choices):
        raise ValueError("Invalid selection")
    return sorted(options[x] for x in choices)


def schedule():
    # Balance which model and which representation see each question first.
    for i in range(len(base.CASES)):
        models = base.MODELS[::(-1 if i % 2 else 1)]
        for view in VIEWS[::(-1 if (i // 2) % 2 else 1)]:
            for model in models:
                yield i, model, view


def delay(value, attempt, now):
    if value:
        try:
            if value.strip().isdigit():
                return int(value.strip())
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0, date.timestamp()-now)
        except (TypeError, ValueError, OverflowError):
            pass
    return 15 * 2**min(attempt-1, 2)


def post(client, request):
    try:
        response = client.post(base.URL, json=request, follow_redirects=False, timeout=60)
    except httpx.TransportError:
        return "transport", 0, "", None
    if response.status_code != 200:
        return "http_"+str(response.status_code), 0, "", response.headers.get("Retry-After")
    tokens = 0
    try:
        data = response.json()
        total = (data.get("usage") or {}).get("total_tokens")
        if type(total) is int and 0 < total < 10**7:
            tokens = total
        text = data["choices"][0]["message"]["content"]
        if isinstance(text, str):
            return "received", tokens, text, None
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, RecursionError):
        pass
    return "invalid_response", tokens, "", None


def prepare(db):
    h = sha256()
    for p in (Path(base.__file__), Path(__file__)):
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, digest TEXT)")
        db.execute("INSERT OR IGNORE INTO config VALUES (1, ?)", (h.hexdigest(),))
        if db.execute("SELECT digest FROM config WHERE id=1").fetchone()[0] != h.hexdigest():
            raise ValueError("Use a new directory after changing the code")
        db.execute("""CREATE TABLE IF NOT EXISTS attempt (
            idx INTEGER, model TEXT, view TEXT, attempt INTEGER, status TEXT, tokens INTEGER,
            reserved INTEGER, answer TEXT, wait_until REAL, wait_seconds REAL,
            PRIMARY KEY(idx,model,view,attempt))""")


def retry(status):
    return status in {"http_429", "transport"} or status.startswith("http_5")


def run(db, client, cap, sleep=time.sleep, clock=time.time):
    for key in schedule():
        request = body(*key)
        reserve = len(json.dumps(request).encode()) + 512
        for n in range(1, ATTEMPTS+1):
            existing = db.execute("SELECT status FROM attempt WHERE idx=? AND model=? AND view=? AND attempt=?",
                                  (*key, n)).fetchone()
            if existing:
                if retry(existing[0]):
                    continue
                break
            if base.spent(db) + reserve > cap:
                return
            until = db.execute("SELECT coalesce(max(wait_until),0) FROM attempt WHERE model=?", (key[1],)).fetchone()[0]
            seconds = until - clock()
            if seconds > 0:
                sleep(seconds)
            with db:
                db.execute("INSERT INTO attempt VALUES (?,?,?,?,'interrupted',0,?,'',0,0)", (*key, n, reserve))
            status, tokens, text, header = post(client, request)
            now = clock()
            wait = delay(header, n, now) if retry(status) and (n < ATTEMPTS or header) else 0
            with db:
                db.execute("""UPDATE attempt SET status=?, tokens=?, reserved=?, answer=?, wait_until=?, wait_seconds=?
                              WHERE idx=? AND model=? AND view=? AND attempt=?""",
                           (status, tokens, tokens or reserve, text, now+wait, wait, *key, n))
            if not retry(status):
                break


def report(db):
    by_key = {}
    for i, m, v, n, status, tokens, _, answer, _, wait in db.execute("SELECT * FROM attempt ORDER BY attempt"):
        row = by_key.setdefault((i, m, v), dict(attempts=[]))
        pred = None
        if status == "received":
            try:
                pred = decode(answer, body(i, m, v), v)
                status = "ok"
            except (TypeError, ValueError, RecursionError):
                status = "invalid_prediction"
        row["attempts"].append(dict(attempt=n, status=status, tokens=tokens, wait_seconds=wait))
        row.update(status=status, prediction=pred, answer=answer, passed=base.grade(i, pred))
    arms = {}
    for model in base.MODELS:
        for view in VIEWS:
            cases = [dict(id=i+1, category=x.category, **by_key.get((i, model, view),
                     dict(attempts=[], passed=False, status="not_run"))) for i, x in enumerate(base.CASES)]
            arms[model+"/"+view] = dict(planned=len(cases), passed=sum(x["passed"] for x in cases),
                errors=sum(x["status"] != "ok" for x in cases),
                invalid_predictions=sum(x["status"] == "invalid_prediction" for x in cases), cases=cases)

    def compare(a, b):
        pairs = list(zip(arms[a]["cases"], arms[b]["cases"], strict=True))
        return dict(before=a, after=b,
                    gains=[x["id"] for x, y in pairs if not x["passed"] and y["passed"]],
                    losses=[x["id"] for x, y in pairs if x["passed"] and not y["passed"]],
                    errors=[x["id"] for x, y in pairs if x["status"] != "ok" or y["status"] != "ok"])

    contrasts = [compare(m+"/state", m+"/selection") for m in base.MODELS]
    contrasts.extend(compare(base.MODELS[0]+"/"+v, base.MODELS[1]+"/"+v) for v in VIEWS)
    count, tokens = db.execute("SELECT count(*),coalesce(sum(tokens),0) FROM attempt").fetchone()
    audit = []
    for i, x in enumerate(base.CASES):
        options = menu(x)
        gold = base.rows(base.GOLD[i])
        audit.append(dict(id=i+1, options=options, gold=gold, reachable=all(r in options.values() for r in gold)))
    return dict(design="Same 24 synthetic examples, known manual state. Exact match, no error exclusions.",
                digest=db.execute("SELECT digest FROM config").fetchone()[0], planned=4*len(base.CASES),
                started=len(by_key), attempts=count, tokens=tokens, budget_used=base.spent(db),
                arms=arms, comparisons=contrasts, audit=audit)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--key-dpapi", type=Path)
    parser.add_argument("--token-cap", type=int, default=200000)
    parser.add_argument("--score-only", action="store_true")
    opt = parser.parse_args()
    if not opt.score_only and (not opt.key_dpapi or opt.token_cap <= 0):
        parser.error("Provide --key-dpapi and a positive token budget")
    opt.runs.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(opt.runs / "selection.sqlite")
    prepare(db)
    if not opt.score_only:
        import win32crypt
        secret = win32crypt.CryptUnprotectData(opt.key_dpapi.read_bytes(), None, None, None, 1)[1].decode().strip()
        if not secret:
            raise ValueError("Missing key")
        with httpx.Client(headers={"Authorization": "Bearer " + secret}, timeout=60,
                          follow_redirects=False, trust_env=False) as client:
            run(db, client, opt.token_cap)
    summary = report(db)
    db.close()
    out = opt.runs / "selection-report.json"
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(summary, indent=2)+"\n", encoding="utf8", newline="\n")
    tmp.replace(out)
    print("started", summary["started"], "tokens", summary["tokens"], "budget_used", summary["budget_used"])
    for name, arm in summary["arms"].items():
        print(name, arm["passed"], "/", arm["planned"], "errors", arm["errors"])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Selection experiment stopped: " + type(exc).__name__) from None
