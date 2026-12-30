"""A small factorial probe of last-turn updates. No benchmark data or agent imports.

Run once with --runs DIR --key-dpapi FILE --token-cap 200000.
Use the same DIR to resume, or --runs DIR --score-only to rebuild the report.
Only one process should work on a run. Never run it against production data.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import time

import httpx

URL = "https://open.bigmodel.cn/api/paas/v4/chat/completions"
MODELS = ("glm-4-flashx-250414", "glm-4.7-flash")
VIEWS = ("history", "state")
SYSTEM = """You extract retail task changes from the LAST customer turn only. Earlier information is
either dialogue or an equivalent task snapshot made BEFORE that turn. Output a JSON object only:
{"changes":[["event","order","action","item","value"]]}.
Every change is exactly five strings. One per affected task. No prose or extra keys.
event: add for a new active request, fill for a missing value, edit for changing an existing value,
drop to withdraw a task, approve for explicit approval of a shown preview, clarify if scope is
ambiguous or a new request conflicts with a live task on the same order.
action: return, exchange, cancel (whole order), address (delivery), pay (change payment), profile
(default address). cancel conflicts with other live actions on that order. An explicit switch
from one action to another drops the old and adds the new, no conflict. An unresolved conflict
outputs only clarify for the new action. Questions, hypotheticals, deferrals, negated approvals
without withdrawal and requests already satisfied or unchanged produce no changes.
Use the exact order code (or * for profile, ? for ambiguous order), item noun in lowercase for
return/exchange, - for inapplicable, ? for ambiguous item. value is ONLY a new or changed
destination, payment code, replacement colour or refund code, spelled as supplied, otherwise -.
For approve/drop/clarify value is always -. Edits supersede approval for the edited task.
A follow-up uses the latest applicable question. If there is no unambiguous target, clarify.
Earlier rows in a snapshot are [status,order,action,item,value], where - means missing or
inapplicable. Separate tasks stay independent. Return {"changes":[]} when nothing changes."""


@dataclass(frozen=True)
class Example:
    category: str
    # Each segment contains a customer utterance and an agent reply.
    history: tuple[tuple[str, str], ...]
    prior: str
    last: str


def case(category, prior, last, *turns):
    return Example(category, tuple(zip(turns[::2], turns[1::2], strict=True)), prior, last)


# Deliberately constructed examples. The only assistant utterance preserved verbatim in
# the compact view is the most recent one. No scoring data enters the request builder.
CASES = (
    case("new", "open R41 return scarf -", "Also cancel Q39, and send N28 to Elm.",
         "Return my scarf on R41.", "Where should the refund go?"),
    case("new", "done A14 cancel - -", "Can I return a blanket later if it wears out?",
         "Cancel A14.", "A14 was cancelled."),
    case("new", "open L68 address - Birch", "Use Spruce as my default address too. Leave L68 alone.",
         "Send L68 to Birch.", "L68 delivery to Birch is pending."),
    case("new", "done D53 return lens P7", "Don't repeat that. Exchange my case on D87 for a green one.",
         "Refund the lens on D53 to P7.", "Your D53 lens return to P7 is complete."),

    case("link", "open H61 return glove -;open D71 return lamp -", "P8, please.",
         "Return the glove in H61.", "Where should the refund go?",
         "First I need to return a lamp in D71 as well.", "Which refund code for the glove?"),
    case("link", "open U19 address - -;open F37 address - -", "For the other order use Maple.",
         "Redirect U19.", "Which address?",
         "Redirect F37 as well.", "What is the address for U19?"),
    case("link", "open G56 exchange belt -;open G56 exchange hat -", "Blue for the hat, red for the belt.",
         "Swap my belt and hat on G56.", "Which colours would you like for each?"),
    case("link", "done K29 pay - P3;open K92 pay - -", "Use the same one as K29.",
         "Change K29 to P3.", "K29 payment was changed to P3.",
         "I need to change payment on K92 as well.", "Which payment code for K92?"),
    case("link", "open Y65 return toy -;open C35 address - -", "Oak there, and P2 for the refund.",
         "Return the toy on Y65.", "Which refund code?",
         "I also need to redirect C35.", "Where should C35 go?"),

    case("edit", "shown T62 address - Fir;open * profile - Ash", "Actually, deliver T62 to Pine. No change to my default.",
         "Set my default to Ash, but T62 goes to Fir.", "Preview: T62 to Fir. Confirm?"),
    case("edit", "open N92 exchange mug yellow;open N37 exchange mug blue", "Make the yellow one green.",
         "Swap my N92 mug for yellow.", "Noted.",
         "Also swap my N37 mug for blue.", "Both swaps are in draft."),
    case("edit", "shown Z44 pay - P3", "Yes, but use P6 instead.",
         "Change Z44 payment to P3.", "Preview: pay for Z44 with P3. Confirm?"),
    case("edit", "open S51 return boot P2", "Forget the return. Exchange that boot for black instead.",
         "Return the boot from S51 to P2.", "The boot return is still a draft."),
    case("edit", "open V79 return bowl P6;open V12 return plate P6", "Send both refunds to P9 instead.",
         "Return V79's bowl to P6.", "Noted.",
         "Return the plate on V12 to P6 too.", "Both refunds are pending."),

    case("consent", "shown B81 cancel - -;shown J73 cancel - -", "Confirm J73 only. Hold B81 for now.",
         "Cancel B81 and J73.", "Preview: cancel B81 and cancel J73. Confirm both?"),
    case("consent", "shown E77 return ring P4;shown A26 return watch P4", "Approve the watch and withdraw the ring request.",
         "Return my E77 ring to P4.", "Ring return noted.",
         "Also the watch in A26, same refund code.", "Preview: ring and watch both to P4. Confirm?"),
    case("consent", "shown I51 pay - P1;shown P31 address - Mill", "Yes to both.",
         "Use P1 to pay for I51, and deliver P31 to Mill.", "Preview: I51 to P1, P31 to Mill. Confirm both?"),
    case("consent", "shown F81 exchange book beige", "Don't approve yet. What if I chose green?",
         "Exchange my F81 book for beige.", "Preview: beige book for F81. Confirm?"),
    case("consent", "done A21 address - Oak;shown G79 address - Hill", "Yes, go ahead.",
         "Send A21 to Oak.", "Done. A21 now goes to Oak.",
         "Send G79 to Hill.", "Preview: G79 delivery to Hill. Confirm?"),

    case("conflict", "open N17 address - Park", "Also cancel N17.",
         "Send N17 to Park.", "Delivery change pending."),
    case("conflict", "open Z58 cancel - -", "Actually, withdraw the cancellation and send it to Marsh.",
         "Cancel Z58.", "Cancellation not yet processed."),
    case("conflict", "open V18 pay - -;open C91 pay - -", "Use P5 for it.",
         "Change the payment method for V18 and C91.", "Which order do you mean?"),
    case("conflict", "open E82 exchange jar -;open E82 exchange box -", "Swap it for a purple one.",
         "Exchange the jar and box on E82.", "Which item on E82 do you mean?"),
    case("conflict", "open J41 cancel - -;open M18 return rug -", "Cancel J41 as before. Use P8 for the rug.",
         "Cancel J41.", "Request recorded.",
         "I also want to return my M18 rug.", "Where should the rug refund go?"),
)


def rows(s):
    return sorted(row.split() for row in s.split(";") if row)


def messages(example, view):
    if view == "history":
        prior = {"history": [dict(customer=u, agent=a) for u, a in example.history]}
    elif view == "state":
        prior = {"tasks": [row.split() for row in example.prior.split(";")], "last_agent": example.history[-1][1]}
    else:
        raise ValueError("Unknown representation")
    payload = json.dumps({"prior": prior, "last_customer": example.last}, ensure_ascii=False)
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": payload}]


# Scoring data. No prior turn or prompt is derived from these labels.
GOLD = (
    "add Q39 cancel - -;add N28 address - Elm", "", "add * profile - Spruce", "add D87 exchange case green",
    "fill H61 return glove P8", "fill F37 address - Maple",
    "fill G56 exchange hat Blue;fill G56 exchange belt red", "fill K92 pay - P3",
    "fill C35 address - Oak;fill Y65 return toy P2",
    "edit T62 address - Pine", "edit N92 exchange mug green", "edit Z44 pay - P6",
    "drop S51 return boot -;add S51 exchange boot black", "edit V79 return bowl P9;edit V12 return plate P9",
    "approve J73 cancel - -", "approve A26 return watch -;drop E77 return ring -",
    "approve I51 pay - -;approve P31 address - -", "", "approve G79 address - -",
    "clarify N17 cancel - -", "drop Z58 cancel - -;add Z58 address - Marsh",
    "clarify ? pay - -", "clarify E82 exchange ? -", "fill M18 return rug P8",
)


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("Duplicate key")
    return dict(items)


def decode(text):
    obj = json.loads(text, object_pairs_hook=unique)
    if not isinstance(obj, dict) or set(obj) != {"changes"} or not isinstance(obj["changes"], list):
        raise ValueError("Bad envelope")
    result = obj["changes"]
    if any(not isinstance(r, list) or len(r) != 5 or any(type(v) is not str for v in r) for r in result):
        raise ValueError("Bad change")
    return sorted(result)


def grade(index, prediction):
    # Exact multiset equality. Duplicates, over-approval and extra edits count as failures.
    return prediction == rows(GOLD[index])


def request_body(i, model, view):
    return dict(model=model, messages=messages(CASES[i], view), temperature=0, max_tokens=256,
                response_format={"type": "json_object"}, thinking={"type": "disabled"}, stream=False)


def query(client, body):
    try:
        reply = client.post(URL, json=body, follow_redirects=False, timeout=60)
    except httpx.TransportError:
        return "transport", 0, None
    if reply.status_code != 200:
        return "http_" + str(reply.status_code), 0, None
    tokens = 0
    try:
        doc = reply.json()
        total = doc.get("usage", {}).get("total_tokens")
        if type(total) is int and 0 < total < 10_000_000:
            tokens = total
        content = doc["choices"][0]["message"]["content"]
        return "ok", tokens, decode(content)
    except (AttributeError, ValueError, KeyError, TypeError, IndexError, RecursionError):
        return "invalid_response", tokens, None


def prepare(db):
    digest = sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS config (id INTEGER PRIMARY KEY, digest TEXT)")
        db.execute("INSERT OR IGNORE INTO config VALUES (1, ?)", (digest,))
        if db.execute("SELECT digest FROM config WHERE id=1").fetchone()[0] != digest:
            raise ValueError("New source needs new run directory")
        db.execute("""CREATE TABLE IF NOT EXISTS attempt (
            idx INTEGER, model TEXT, view TEXT, attempt INTEGER, status TEXT,
            tokens INTEGER, reserved INTEGER, passed INTEGER,
            PRIMARY KEY(idx, model, view, attempt))""")


def schedule():
    arms = [(m, v) for m in MODELS for v in VIEWS]
    for i in range(len(CASES)):
        offset = i % len(arms)
        for model, view in arms[offset:] + arms[:offset]:
            yield i, model, view


def spent(db):
    return db.execute("SELECT coalesce(sum(reserved),0) FROM attempt").fetchone()[0]


def run(db, client, token_cap, sleep=time.sleep):
    for key in schedule():
        body = request_body(*key)
        # Charge a conservative byte-based estimate for timeouts and unmetered replies.
        reserve = len(json.dumps(body).encode()) + 256 + 256
        for attempt in range(1, 4):
            with db:
                existing = db.execute("SELECT status FROM attempt WHERE idx=? AND model=? AND view=? AND attempt=?",
                                      (*key, attempt)).fetchone()
                if not existing:
                    if spent(db) + reserve > token_cap:
                        return
                    db.execute("INSERT INTO attempt VALUES (?,?,?,?, 'interrupted',0,?,0)", (*key, attempt, reserve))
            if existing:
                status = existing[0]
            else:
                status, tokens, prediction = query(client, body)
                passed = int(status == "ok" and grade(key[0], prediction))
                with db:
                    db.execute("""UPDATE attempt SET status=?, tokens=?, reserved=?, passed=?
                               WHERE idx=? AND model=? AND view=? AND attempt=?""",
                               (status, tokens, tokens or reserve, passed, *key, attempt))
            if status not in {"http_429", "transport"} and not status.startswith("http_5"):
                break
            if not existing and attempt < 3:
                sleep(2 ** attempt)


def report(db):
    results = {}
    for i, m, v, n, status, tokens, _, passed in db.execute("SELECT * FROM attempt ORDER BY attempt"):
        info = results.setdefault((i, m, v), dict(attempts=[], passed=False))
        info["attempts"].append(dict(attempt=n, status=status, tokens=tokens))
        info.update(passed=bool(passed), status=status)

    arms = {}
    for model in MODELS:
        for view in VIEWS:
            cases = [dict(id=i+1, category=x.category, **results.get((i, model, view),
                     dict(attempts=[], passed=False, status="not_run"))) for i, x in enumerate(CASES)]
            arms[model+"/"+view] = dict(planned=len(cases), passed=sum(x["passed"] for x in cases),
                errors=sum(x["status"] != "ok" for x in cases), cases=cases)

    def compare(a, b):
        pairs = list(zip(arms[a]["cases"], arms[b]["cases"], strict=True))
        return dict(before=a, after=b,
                    gains=[x["id"] for x, y in pairs if not x["passed"] and y["passed"]],
                    losses=[x["id"] for x, y in pairs if x["passed"] and not y["passed"]],
                    errors=[x["id"] for x, y in pairs if x["status"] != "ok" or y["status"] != "ok"])

    contrasts = [compare(m+"/history", m+"/state") for m in MODELS]
    contrasts.extend(compare(MODELS[0]+"/"+v, MODELS[1]+"/"+v) for v in VIEWS)
    count, tokens = db.execute("SELECT count(*),coalesce(sum(tokens),0) FROM attempt").fetchone()
    return dict(design="24 constructed last-turn changes; manually supplied prior state; one sample per cell",
                digest=db.execute("SELECT digest FROM config").fetchone()[0], planned=4*len(CASES),
                started=len(results), attempts=count, tokens=tokens, budget_used=spent(db),
                arms=arms, comparisons=contrasts)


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
    db = sqlite3.connect(opt.runs / "probe.sqlite")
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
    out = opt.runs / "probe-report.json"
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
        raise SystemExit("Probe stopped: " + type(exc).__name__) from None
