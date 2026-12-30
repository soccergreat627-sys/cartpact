"""Read-only post-run diagnostics for 114 public Retail tasks.

Only numeric task indices, flags, counts and fixed labels leave this module.
No private identifiers, customer messages or model output are serialized.
--partial reports only the intersection of finalized cases for a live batch.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import re
import unicodedata

from .dialogue_diagnosis import EMAIL, LOOKUPS, owner, read

IDS = set(range(114))
SLOTS = ("items", "address", "options", "scope", "reason", "payment", "order", "conflict", "unknown")
LEGACY = {
    "task_questions": "unknown", "clarify_refund": "payment", "ask_reason": "reason",
    "partial_cancellation": "scope", "incomplete_group": "items", "partial_item": "items",
    "address_selection": "address", "item_lookup": "items", "variant_options": "options",
    "unknown_order": "order",
}


def require(ok):
    if not ok:
        raise ValueError("Incomplete or inconsistent input")


def norm(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def coverage(messages, profile):
    """Literal matches only. Full fields may occur on separate turns."""
    address = profile["email"].strip().casefold()
    fields = [profile["name"]["first_name"], profile["name"]["last_name"], profile["address"]["zip"]]
    require(address and all(isinstance(x, str) and x.strip() for x in fields))
    tokens = [re.compile(r"(?<![\w'’-])"+re.escape(norm(f))+r"(?![\w'’-])") for f in fields]
    seen = set()
    email = same = False
    first = 0
    for i, raw in enumerate(messages, 1):
        text = norm(raw)
        email |= address in {x.casefold() for x in EMAIL.findall(text)}
        text = EMAIL.sub(" ", text)
        found = {n for n, rx in enumerate(tokens) if rx.search(text)}
        same |= len(found) == 3
        seen |= found
        if not first and (email or len(seen) == 3):
            first = i
    return dict(email=email, name_zip=len(seen) == 3, name_zip_one_turn=same,
                name_zip_only_split=len(seen) == 3 and not same, first_evidence_turn=first)


def labels(turn):
    """Match instrumented controller routes only. Legacy flags aren't identical."""
    guard = turn["response_guard"]
    info = guard.get("v7") or {}
    if info:
        route = info.get("route")
        slot = info.get("slot") if route == "collect" else "conflict" if route == "conflict" else None
        return (route in {"identity", "identity_retry"},
                {slot if slot in SLOTS else "unknown"} if route in {"collect", "conflict"} else set())
    route = guard.get("service_path")
    missing = (guard.get("service_audit") or {}).get("missing_fields") or []
    slots = {v if v in SLOTS else "unknown" for v in missing}
    if route in LEGACY and (not slots or LEGACY[route] != "unknown"):
        slots.add(LEGACY[route])
    return route == "ask_identity", slots


def summarize(turns, reference, users):
    """A binding needs an actual store event, not an assistant claim."""
    known = reference is not None
    messages = [t["user_message"] for t in turns]
    seen = coverage(messages, users[reference]) if known else {}
    offered = bool(seen.get("first_evidence_turn"))
    questions, replies, identity_text = set(), set(), set()
    last_pending, last_slots = set(), set()
    last_reply = None
    active = set()
    stats = Counter()
    slots = Counter()
    first_bound = 0
    binding = set()
    for i, turn in enumerate(turns, 1):
        require(turn["turn"] == i)
        if turn.get("retail_user_id"):
            # This is the account at turn start. Audit against the earlier event.
            require(turn["retail_user_id"] in binding)
        events = turn["store_events"]
        lookups = [r for r in turn["tool_traces"] if r["tool_name"] in LOOKUPS]
        stats["lookup_attempts"] += len(lookups)
        if any(e["event_type"] == "identity_bound" for e in events):
            successful = [r["result"] for r in lookups if isinstance(r.get("result"), dict)
                          and r["result"].get("success") is True]
            resolved = {r.get("user_id") for r in successful}
            require(len(resolved) == 1 and resolved <= users.keys())
            binding.update(resolved)
            first_bound = first_bound or i

        text = turn["assistant_message"]
        reply = norm(text)
        # Count each normalized question sentence once per turn, even if a
        # different answer or additional sentences accompany it later.
        current = {norm(q) for q in re.split(r"(?<=[.!?])\s+|\n", text)
                   if q.strip().endswith("?") and re.search("[a-zA-Z]", q)}
        stats["repeat_questions"] += len(questions & current)
        stats["repeat_question_turns"] += int(bool(questions & current))
        questions.update(current)
        stats["repeat_replies"] += int(bool(reply) and reply in replies)
        stats["repeat_adjacent_replies"] += int(bool(reply) and reply == last_reply)
        last_reply = reply
        replies.add(reply)
        identity, active = labels(turn)
        if identity:
            stats["identity_prompts"] += 1
            stats["identity_repeat_replies"] += int(bool(reply) and reply in identity_text)
            stats["identity_prompts_after_evidence"] += int(offered and i >= seen["first_evidence_turn"])
            identity_text.add(reply)
        slots.update(active)
        stats["slot_turns"] += int(bool(active))
        stats["slot_consecutive_turns"] += int(bool(active & last_slots))
        last_slots = active
        pending = {p["op_id"] for p in turn["pending_after"] if p["status"] == "displayed"}
        stats["displayed_turns"] += int(bool(pending))
        stats["same_pending_turns"] += int(bool(last_pending & pending))
        stats["accepted_without_execution_turns"] += int(
            "accepted_without_execution" in (turn["response_guard"].get("findings") or []))
        last_pending = pending

    metrics = {k: stats[k] for k in (
        "lookup_attempts", "identity_prompts", "identity_repeat_replies", "identity_prompts_after_evidence",
        "repeat_questions", "repeat_question_turns", "repeat_replies", "repeat_adjacent_replies",
        "slot_turns", "slot_consecutive_turns", "displayed_turns", "same_pending_turns",
        "accepted_without_execution_turns")}
    wrong = bool(known and binding - {reference})
    matched = bool(known and reference in binding)
    return dict(turns=len(turns), reference_known=known, bound=bool(binding), first_bound_turn=first_bound,
                bound_reference=matched, bound_other=wrong, reference_not_bound=known and not matched,
                evidence=offered, no_evidence=known and not offered,
                evidence_without_binding=offered and not matched,
                no_evidence_unbound=known and not offered and not matched,
                no_evidence_bound=known and not offered and matched,
                email=seen.get("email", False), name_zip=seen.get("name_zip", False),
                name_zip_one_turn=seen.get("name_zip_one_turn", False),
                name_zip_only_split=seen.get("name_zip_only_split", False),
                first_evidence_turn=seen.get("first_evidence_turn", 0),
                slots={k: slots[k] for k in SLOTS}, **metrics,
                ends_with_slot=bool(active), ends_displayed=bool(last_pending),
                repeated_question=bool(stats["repeat_questions"]), repeated_reply=bool(stats["repeat_replies"]),
                repeated_identity=stats["identity_prompts"] > 1, repeated_slot=bool(stats["slot_consecutive_turns"]),
                repeated_pending=bool(stats["same_pending_turns"]))


def reference_account(task, db):
    try:
        return owner(task, db)
    except ValueError:
        # Never infer an unambiguous identity from a name alone.
        return None


def aggregate(rows):
    out = {k: sum(r[k] for r in rows) for k in rows[0] if k not in {
        "slots", "first_bound_turn", "first_evidence_turn"}}
    out["slot_turns_by_type"] = {k: sum(r["slots"][k] for r in rows) for k in SLOTS}
    out["slot_cases_by_type"] = {k: sum(r["slots"][k] > 0 for r in rows) for k in SLOTS}
    out["cases"] = len(rows)
    return out


def finalized(batch):
    files = {}
    for f in batch.glob("*/trial-*/result.json"):
        raw = f.parent.parent.name
        require(raw.isdigit() and str(int(raw)) == raw and int(raw) in IDS and f.parent.name == "trial-1")
        files[int(raw)] = f
    return files


def load_turns(path, key):
    result = read(path)
    require(int(result["task_id"]) == key and int(result["trial"]) == 1)
    turns = [json.loads(line) for line in path.with_name("events.jsonl").read_text("utf-8-sig").splitlines()]
    require(len(turns) == int(result["turns"]) and all(t["case_id"] == f"{key}-t1" for t in turns))
    return turns


def batches(before, after, data, partial=False):
    require(before.resolve() != after.resolve())
    manifests = [read(p/"manifest.json") for p in (before, after)]
    for m in manifests:
        require(m["trials"] == 1 and len(m["tasks"]) == len(IDS) and set(m["tasks"]) == IDS)
        for name in ("tasks.json", "db.json"):
            raw = (data/name).read_bytes()
            require(m["data"][name] in {sha256(b).hexdigest() for b in (raw, raw.replace(b"\r\n", b"\n"))})
    tasks = {int(t["id"]):t for t in read(data/"tasks.json")}
    require(tasks.keys() == IDS)
    db = read(data/"db.json")
    sides = {"before": finalized(before), "after": finalized(after)}
    common = sides["before"].keys() & sides["after"].keys()
    require(common and (partial or common == IDS))
    cases = []
    for key in sorted(common):
        ref = reference_account(tasks[key], db)
        row = dict(task=key)
        for side, files in sides.items():
            row[side] = summarize(load_turns(files[key], key), ref, db["users"])
        cases.append(row)
    return dict(version=1, planned=len(IDS), complete=common == IDS, paired=len(cases),
                finalized={side: len(files) for side, files in sides.items()},
                cases=cases, **{side:aggregate([c[side] for c in cases]) for side in sides},
                notes=[
                    "Only finalized paired trials. No score changes. Task is a public numeric index.",
                    "Reference resolved from actions or uniquely attributable scenario details. Unknowns are excluded from evidence counts.",
                    "Evidence is an exact email or all three literal name and ZIP fields across customer turns, excluding emails from field matching.",
                    "Literal matches may be unrelated or negated. Absence does not imply impossibility. Split fields may occur on different turns.",
                    "Binding requires a store event and successful lookup. First-turn indices start at 1, zero means unobserved.",
                    "Repeated questions end with a question mark. Repeated replies include imperative prompts. Case and whitespace are normalized.",
                    "Legacy missing fields and service routes differ from controller slots. Consecutive slots may involve different orders.",
                    "Same pending counts turns carrying a displayed operation from the previous turn. Waiting does not prove a deadlock."])


def main():
    parser = argparse.ArgumentParser()
    for key in ("before", "after", "data", "out"):
        parser.add_argument("--"+key, type=Path, required=True)
    parser.add_argument("--partial", action="store_true")
    args = parser.parse_args()
    if any(args.out.resolve().is_relative_to(p.resolve()) for p in (args.before, args.after, args.data)):
        parser.error("Choose a separate report location")
    result = batches(args.before, args.after, args.data, args.partial)
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(result, stream, indent=2)
        stream.write("\n")
    print("paired", result["paired"], "complete", result["complete"])


if __name__ == "__main__":
    main()
