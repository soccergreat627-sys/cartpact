"""Post-run, read-only evidence audit. Never used by the agent, simulator or judge.

Only public task numbers and coarse counters leave the process. The reference
account is used to check utterances, never to synthesize or replay a response.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re

EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+(?![\w-])", re.I)
ORDER = re.compile(
    r"(?:(?<!\w)#?W(\d{4,12})|\b(?:orders?|order\s+(?:id|number|no\.?)s?)"
    r"(?:\s+for\s+(?:the |my )?[a-z -]{1,36}?\s+(?:is|was))?\s*(?:is|are|was|:|=)?"
    r"\s*#?(\d{4,12}))(?![\w-])", re.I)
PAIR = re.compile(r"\b(?:orders?|order (?:ids?|numbers?))\s*(?:are|:)?\s*#?W?(\d{4,12})"
                  r"\s*(?:and|or|,)\s*#?W?(\d{4,12})(?![\w-])", re.I)
NON_ORDER = re.compile(r"\b(?:tracking|payment method|phone|item|product|zip|postal|payment|card|transaction)"
                       r"(?: (?:code|number|id))?(?: for| of| on)?(?: my| the| this)?\s*$", re.I)
LOOKUPS = {"find_user_id_by_email", "find_user_id_by_name_zip"}


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def refs(text):
    """Only explicit order numbers or W references. Never count an arbitrary number as an order."""
    result = set()
    for pattern in (ORDER, PAIR):
        for m in pattern.finditer(text):
            if NON_ORDER.search(text[:m.start()]):
                continue
            result.update("#W" + digits for digits in m.groups() if digits)
    return result


def owner(task, db):
    ids = set()
    if not task["evaluation_criteria"]["actions"]:
        # Some no-write tasks specify no reference tool calls. Resolve only
        # explicit account details in the public scenario for offline auditing.
        known = ((task.get("user_scenario") or {}).get("instructions") or {}).get("known_info", "")
        words = set(re.findall(r"\b\w+\b", known.casefold()))
        for uid, profile in db["users"].items():
            name = profile.get("name") or {}
            full = " ".join(str(name.get(k) or "").strip() for k in ("first_name", "last_name"))
            postal = str((profile.get("address") or {}).get("zip") or "")
            if postal in words and (uid.casefold() in words or (full == full.strip() and full and
                    re.search(r"\b" + re.escape(full) + r"\b", known, re.I))):
                ids.add(uid)
    for action in task["evaluation_criteria"]["actions"]:
        args = action["arguments"]
        if args.get("user_id") in db["users"]:
            ids.add(args["user_id"])
        if args.get("order_id") in db["orders"]:
            ids.add(db["orders"][args["order_id"]]["user_id"])
    if len(ids) != 1:
        raise ValueError("No unique reference owner; cannot diagnose")
    return next(iter(ids))


def evidence(text, profile):
    """Lexical coverage across all customer turns is not sufficient to prove eligibility."""
    clean = EMAIL.sub(" ", text).casefold()
    name = profile["name"]
    fields = (name["first_name"], name["last_name"], profile["address"]["zip"])
    email = profile["email"].casefold() in {x.casefold() for x in EMAIL.findall(text)}
    full = all(re.search(r"(?<!\w)" + re.escape(x.casefold()) + r"(?!\w)", clean) for x in fields)
    return bool(email or full)


def prose(value):
    if isinstance(value, dict):
        return "\n".join(prose(v) for v in value.values())
    if isinstance(value, list):
        return "\n".join(prose(v) for v in value)
    return value if isinstance(value, str) else ""


def diagnose(task, db, turns, result):
    uid = owner(task, db)
    profile = db["users"][uid]
    instructions = prose(task["user_scenario"]).casefold()
    prior = ""
    customer = []
    observed = set()
    bound = False
    tried = False
    introduced = set()
    invalid = Counter()
    invalid_seen = set()
    email_other = False
    wrong_attempt = False
    for r in turns:
        msg = r["user_message"]
        customer.append(msg)
        for email in EMAIL.findall(msg.casefold()):
            if email != profile["email"].casefold():
                email_other = True
        if r.get("retail_user_id"):
            observed.add(r["retail_user_id"])
        if any(e["event_type"] == "identity_bound" for e in r["store_events"]):
            bound = True
        named = refs(msg)
        for oid in named:
            if oid in invalid_seen:
                continue
            if oid in db["orders"] and db["orders"][oid]["user_id"] == uid:
                continue
            invalid_seen.add(oid)
            digits = oid[2:]
            source = ("scenario" if digits in instructions else "prior_assistant"
                      if digits in prior else "customer_first")
            invalid[source] += 1
            if source == "customer_first":
                introduced.add(oid)
        for trace in r["tool_traces"]:
            if trace["tool_name"] in LOOKUPS:
                tried = True
                value = trace.get("result")
                if isinstance(value, dict) and value.get("success") and value.get("user_id"):
                    observed.add(value["user_id"])
            arguments = trace.get("input")
            if isinstance(arguments, dict):
                oid = str(arguments.get("order_id","")).strip().upper().lstrip("#").removeprefix("W")
                if "#W"+oid in introduced:
                    wrong_attempt = True
        prior += "\n" + r["assistant_message"].casefold()
    covered = evidence("\n".join(customer), profile)
    if bound:
        state = "verified_target" if observed == {uid} else "binding_inconclusive"
    else:
        state = "unbound_covered" if covered else "unbound_incomplete"
    return dict(task=int(task["id"]), success=result["success"], reference_issue=bool(result["reference_errors"]),
                identity=state, lookup_attempted=tried,
                visible_target_credentials=covered, target_credentials_in_scenario=evidence(instructions,profile),
                other_email_present=email_other, invalid_order_refs=len(invalid_seen),
                nonexistent_orders=len(invalid_seen-db["orders"].keys()),
                other_account_orders=len(invalid_seen & db["orders"].keys()),
                invalid_origin=dict(invalid), customer_first_order_in_tool_input=wrong_attempt)


def summarize(rows):
    unknown = [r for r in rows if r["invalid_order_refs"]]
    first = [r for r in unknown if r["invalid_origin"].get("customer_first")]
    return dict(trials=len(rows), success=sum(r["success"] for r in rows),
                reference_issues=sum(r["reference_issue"] for r in rows),
                identity=dict(Counter(r["identity"] for r in rows)),
                wrong_email_present=sum(r["other_email_present"] for r in rows),
                invalid_order_tasks=len(unknown), nonexistent_order_tasks=sum(r["nonexistent_orders"]>0 for r in rows),
                customer_first_order_tasks=len(first),
                invalid_order_in_tool_input_tasks=sum(r["customer_first_order_in_tool_input"] for r in rows),
                bound_failed=sum(r["identity"]=="verified_target" and not r["success"] for r in rows),
                bound_clean_failed=sum(r["identity"]=="verified_target" and not r["success"]
                                       and not r["reference_issue"] and not r["invalid_order_refs"] for r in rows))


def audit(runs, data):
    tasks = {int(t["id"]): t for t in read(data/"tasks.json")}
    db = read(data/"db.json")
    out, all_rows = {}, []
    for group in ("plan-a1","plan-b1","plan-c1"):
        batch = runs/group
        manifest = read(batch/"manifest.json")
        for f in ("db.json","tasks.json"):
            lf = (data/f).read_bytes().replace(b"\r\n", b"\n")
            if manifest["data"][f] not in {hashlib.sha256(b).hexdigest()
                                          for b in (lf, lf.replace(b"\n", b"\r\n"))}:
                raise ValueError("Frozen dataset mismatch")
        if manifest["trials"] != 1:
            raise ValueError("Expected one trial per task")
        rows = []
        for key in manifest["tasks"]:
            p = batch/str(int(key))/"trial-1"
            result = read(p/"result.json")
            turns = [json.loads(line) for line in (p/"events.jsonl").read_text("utf-8-sig").splitlines()]
            if not turns or len(turns) != result["turns"] or int(result["task_id"]) != int(key):
                raise ValueError("Incomplete trajectory")
            rows.append(diagnose(tasks[int(key)],db,turns,result))
        out[group] = dict(summary=summarize(rows),cases=rows)
        all_rows.extend(rows)
    if len({r["task"] for r in all_rows}) != len(all_rows):
        raise ValueError("Overlapping cohorts")
    return dict(version=1, groups=out, all_candidates=summarize(all_rows), notes=[
        "各批候选代码不同，合并仅统计现象，不能代表同一版本通过率。",
        "按场景参考账户检查顾客原话中是否出现完整邮箱或姓名及邮编，允许跨轮，不判断否定、歧义与意图。",
        "identity_bound 事件与工具或后续轮次账户一致才计为已核对。",
        "仅统计明确订单号。先查场景是否给出该串数字，再查助手此前是否提及，其余记为顾客先提及。",
        "错误订单号可以澄清，工具参数中出现也可能被拦截。这些现象不能直接判定失败原因或模型能力上限。"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=Path("reports/archive/turn-diagnosis.json"))
    args = parser.parse_args()
    report = audit(args.runs,args.data)
    args.out.write_bytes((json.dumps(report, ensure_ascii=False, indent=2)+"\n").encode("utf8"))
    print(report["all_candidates"])
