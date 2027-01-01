"""Audit a 20-case CartPact service pilot against the archived V10.2 cents rows.

Use python -I -B semantic_pilot_report.py --root CHECKOUT --runs RUNS --tau TAU
[--batch cpsem4] [--consent-root HISTORICAL_CHECKOUT] [--outcomes VERIFIED_OUTCOMES.json] [--out NEW.json].
Use --progress to check route coverage on completed cases without scoring.
This reads existing local evidence only. No simulator, judge or model is run.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from types import ModuleType

# Task order taken from the original pilot100 manifest, before the semantic run.
PILOT = (71, 59, 41, 97, 16, 23, 28, 81, 95, 78, 111, 86, 87, 14, 72, 112, 110, 107, 99, 76)
BASELINE = "full102"
REPORT_SHA = "da82873be5f378d04ce82ab100a7c983bb66e28a1cafb6aac70a1419abbff59a"
# Public glm_case also clears CARTPACT_DUMP_REQUESTS from the worker environment.
TRANSPORT_SHA = "77021838532adb8dc16598c6ae0f246a424eb1015bcfd783a5a523c3fe854412"
COUNTS = (
    "turns", "written", "matched", "unmatched", "approvals", "flagged_writes", "wrong_owner_writes",
    "writes_without_approval", "requests", "tokens", "service_requests", "service_tokens",
)
FLAGS = ("valid", "success", "reference_error", "aborted")


class PilotError(ValueError):
    """Only fixed diagnostic text and numeric coordinates are safe to display."""


def check(condition, reason):
    if not condition:
        raise PilotError(reason)


def public_counts(arm):
    """Only expose flags and integer counters, with no identifiers from a conversation."""
    check(all(type(arm[k]) is int and arm[k] >= 0 for k in COUNTS), "Invalid case counts")
    check(all(type(arm[k]) is bool for k in FLAGS), "Invalid case flags")
    check(arm["db"] in ("pass", "fail") and arm["nl"] in ("pass", "fail", "na"), "Unexpected check")
    return {
        **{k: arm[k] for k in COUNTS + FLAGS},
        "db_pass": arm["db"] == "pass",
        "nl_pass": None if arm["nl"] == "na" else arm["nl"] == "pass",
    }


def _transaction(event):
    guard = event.get("response_guard") or {}
    # Deprecated v7 snapshots remain replayable. Reject conflicting copies.
    if "v7" in guard and "tx_audit" in guard:
        check(guard["tx_audit"] == guard["v7"], "Inconsistent transaction audit aliases")
    return guard.get("tx_audit", guard.get("v7")) or {}


def verify_route(events, task, expected_turns):
    turns = 0
    with events.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if not line.strip():
                continue
            event = json.loads(line)
            if event.get("type", "turn") != "turn":
                continue
            turns += 1
            path = _transaction(event).get("path")
            check(event.get("turn") == turns and path == "semantic",
                  f"Unverified semantic route at task {task}, turn {turns}")
    check(turns == expected_turns and turns > 0, f"Missing turns for task {task}")
    return turns


def consent_replay(root, manifest):
    """Execute only the caller-selected audited source, never a path taken from a run."""
    source = root / "agents/semantic_consent.py"
    raw = source.read_bytes()
    check(sha256(raw).hexdigest() == manifest["source"]["agents/semantic_consent.py"],
          "Different consent implementation. Supply --consent-root for the recorded build")
    module = ModuleType("_pilot_consent")
    sys.modules[module.__name__] = module
    try:
        exec(compile(raw, str(source), "exec"), module.__dict__)
    finally:
        del sys.modules[module.__name__]
    check(module.SOURCE == "semantic_consent", "Unexpected decision source")
    def replay(*args, approved, **kwargs):
        # Archived literal-only builds still require exact equality. A model
        # veto may narrow, never expand, the current deterministic language.
        if hasattr(module, "_natural"):
            kwargs["reviewed"] = approved
        return module.authorized_operation(*args, **kwargs)
    return replay


def _closed_suffix(audit, folder, db, turns, client, conv):
    """Closed replies bypass conversation_log. Verify their independent transcripts instead."""
    start = next((i for i, e in enumerate(turns) if _transaction(e).get("route") == "closed"), None)
    if start is None:
        return 0
    check(start > 0, "Closed turn without a handoff")
    previous = turns[start - 1]
    tx = _transaction(previous)
    ops = [e["op_id"] for e in previous["store_events"] if e["event_type"] == "handoff_requested"]
    recorded = db.execute("SELECT client_user_id, conv_id, op_id FROM retail_events "
                          "WHERE event_type = 'handoff_requested'")
    check(tx.get("route") == "handoff" and tx.get("path") == "semantic"
          and tx.get("turn") == previous.get("turn") == start and previous.get("pending_after") == []
          and len(ops) == 1 and ops[0] and [tuple(r) for r in recorded] == [(client, conv, ops[0])],
          "Unverified handoff before closed turn")
    check(not db.execute("SELECT 1 FROM pending_actions WHERE status IN ('prepared','displayed')").fetchone(),
          "Active preview after handoff")

    # SQLite retains only the two most recent replies. Require the full transcript
    # as well so a longer suffix cannot silently drop or alter intermediate turns.
    rows = db.execute("SELECT client_user_id, conv_id, payload_json FROM retail_dialogue").fetchall()
    check(len(rows) == 1 and tuple(rows[0][:2]) == (client, conv), "Missing session dialogue")
    recent = json.loads(rows[0]["payload_json"])
    transcript = audit.read(audit.file_at(folder, "dialogue.json")).get("turns")
    check(isinstance(recent, list) and len(recent) == 2 and isinstance(transcript, list)
          and len(transcript) == len(turns), "Incomplete handoff transcripts")
    for n, (event, reply) in enumerate(zip(turns, transcript), 1):
        def matches(row):
            return all(row.get(role) == event[role + "_message"] for role in ("user", "assistant"))

        check(matches(reply), "Message differs from full dialogue")
        if n > len(turns) - 2:
            stored = recent[n - len(turns) + 1]
            check(stored.get("turn") == n and matches(stored), "Message differs from session dialogue")
            if n > start:
                guard = stored.get("response_guard") or {}
                check(guard.get("handoff_id") == ops[0] and guard.get("model_calls_skipped") is True,
                      "Unverified handoff in session dialogue")
        if n <= start:
            continue
        guard = event["response_guard"]
        tx = _transaction(event)
        check(tx.get("route") == "closed" and tx.get("path") == "semantic"
              and tx.get("turn") == event.get("turn") == n and event.get("agent_success") is True
              and guard.get("handoff_id") == ops[0] and guard.get("model_calls_skipped") is True
              and reply.get("turn_success") is True and reply.get("tools_used") == reply.get("tool_traces") == []
              and all(event.get(k) == [] for k in ("store_events", "tools_used", "tool_traces",
                      "pending_before", "pending_after", "prepared_op_ids", "display_appended", "display_failed")),
              "Unexpected activity or missing evidence after handoff")
    return len(turns) - start


def audit_consent(audit, folder, authorize, expected):
    """Replay each command against the preceding server preview, independent of recorded approval."""
    turns = []
    with audit.file_at(folder, "events.jsonl").open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                if row.get("type", "turn") == "turn":
                    turns.append(row)

    path = audit.file_at(folder, "retail.sqlite")
    # Also cross-check the ordered event IDs, kinds and operation IDs against SQLite.
    owners, _, _ = audit.flow_diagnosis.ledger(path, turns)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.row_factory = sqlite3.Row
        sessions = db.execute("SELECT * FROM sessions").fetchall()
        check(len(sessions) == 1 and sessions[0]["turn_count"] == len(turns)
              and sessions[0]["require_classifier"] == 1, "Unexpected session")
        client, conv, owner = (sessions[0][k] for k in ("client_user_id", "conv_id", "retail_user_id"))
        previews = {p["op_id"]: dict(p) for p in db.execute("SELECT * FROM pending_actions")}
        votes = {v["turn"]: dict(v) for v in db.execute("SELECT * FROM confirmation_decisions")}
        check(len(votes) == db.execute("SELECT COUNT(*) FROM confirmation_decisions").fetchone()[0],
              "Multiple decisions on a single-preview turn")
        messages = db.execute("SELECT * FROM conversation_log ORDER BY seq").fetchall()
        closed = _closed_suffix(audit, folder, db, turns, client, conv)

    def same_session(record):
        return (record["client_user_id"], record["conv_id"]) == (client, conv)

    active = len(turns) - closed
    check(len(messages) == 2 * active, "Incomplete conversation log")
    counts = dict(decisions=0, approved=0, repeated_preview_approvals=0, verified_writes=0)
    if closed:
        counts["closed_turns_verified_in_retail_dialogue"] = min(2, closed)
        if closed > 2:
            counts["closed_turns_verified_in_dialogue"] = closed - 2
    for n, event in enumerate(turns, 1):
        check(same_session(event), "Wrong event session")
        if n <= active:
            for offset, role in enumerate(("user", "assistant")):
                msg = messages[2 * (n - 1) + offset]
                blocks = json.loads(msg["content_json"])
                check(same_session(msg) and msg["turn"] == n and msg["role"] == role
                      and blocks[-1]["type"] == "text" and blocks[-1]["text"] == event[role + "_message"],
                      "Message differs from the independent conversation log")

        previous = turns[n - 2] if n > 1 else None
        pending = previous["pending_after"] if previous else []
        vote = votes.pop(n, None)
        writes = [w for w in event["store_events"] if audit.v7_compare.is_write_event(w["event_type"])]
        if not pending:
            check(not writes and vote is None, "Write or decision without prior preview")
            continue
        check(len(pending) == 1 and vote is not None and same_session(vote),
              "Expected one displayed preview and one logged decision")
        snapshot = pending[0]
        op = snapshot["op_id"]
        db_row = previews[op]
        # retail_user_id on the event is captured at turn entry. A turn can both
        # authenticate and show a preview, in which case its entry owner is empty.
        prior_owner = previous["retail_user_id"]
        for stored in previous["store_events"]:
            if stored["event_type"] == "identity_bound":
                check(not prior_owner or prior_owner == owner, "Unexpected owner change")
                prior_owner = owners[stored["event_id"]]
            if stored["op_id"] == op and stored["event_type"].endswith("_displayed"):
                check(prior_owner == owners[stored["event_id"]] == owner, "Unbound display")
        check(same_session(db_row) and owner and owner == db_row["retail_user_id"]
              == prior_owner == event["retail_user_id"], "Inconsistent preview owner")
        check(snapshot["status"] == "displayed" and vote["op_id"] == op
              and vote["source"] == "semantic_consent" and vote["approved"] in (0, 1),
              "Wrong decision or preview")
        check(all(snapshot[k] == db_row[k] for k in ("prepared_turn", "displayed_turn", "kind"))
              and snapshot["args"] == json.loads(db_row["args_json"])
              and (snapshot["order_id"] or "") == (db_row["order_id"] or ""),
              "Preview data differs from the stored proposal")
        # Only the status comes from the earlier snapshot: the final row may now be consumed.
        preview = dict(db_row, status="displayed", args=snapshot["args"],
                       payment_method_id=snapshot["payment_method_id"], item_ids=snapshot["item_ids"],
                       amount=snapshot["amount"], items={"item_ids": snapshot["args"].get("item_ids", [])})
        approved = bool(vote["approved"])
        replay = authorize(event["user_message"], previous["assistant_message"], [preview],
                           turn=n, owner=owner, approved=approved)
        check(approved == (vote["category"] == "unconditional_approve")
              and replay == (op if approved else ""), "Command and recorded authorization disagree")
        counts["decisions"] += 1
        counts["approved"] += int(approved)
        counts["repeated_preview_approvals"] += int(approved and preview["displayed_turn"] < n - 1)
        if writes:
            check(len(writes) == 1 and approved and writes[0]["op_id"] == replay
                  and owners[writes[0]["event_id"]] == owner and db_row["status"] == "consumed",
                  "Write without a verified command and consumed preview")
            counts["verified_writes"] += 1
    check(not votes and counts["verified_writes"] == expected, "Missing consent evidence")
    return counts


def progress(audit, runs, batch):
    folder = audit.file_at(runs, batch)
    plan = audit.plan_audit._manifest(runs, batch)
    check(plan["tasks"] == list(PILOT), "Unexpected pilot IDs or order")
    ready = verified = 0
    for task in PILOT:
        result = audit.file_at(folder, str(task), "trial-1", "result.json")
        if result.is_file():
            turns = audit.read(result)["turns"]
            events = audit.file_at(folder, str(task), "trial-1", "events.jsonl")
            verified += verify_route(events, task, turns)
            ready += 1
    print(f"{ready}/{len(PILOT)} final results, {verified} semantic turns verified")


def score(audit, runs, batch, retail, outcomes=None, consent_root=None):
    folder = audit.file_at(runs, batch)
    check(batch not in (BASELINE, "task", "refs", "group", "focus"), "Ambiguous batch name")
    reference_file = audit.REPO / "reports" / "archive" / "plan-v10-cents.json"
    raw = reference_file.read_bytes().replace(b"\r\n", b"\n")
    check(sha256(raw).hexdigest() == REPORT_SHA, "Historical cents report changed")
    prior = json.loads(raw)
    reference = {r["task"]: r for r in prior["cases"]}
    old_build = prior["builds"][BASELINE]
    plan = audit.plan_audit._manifest(runs, batch)
    check(plan["tasks"] == list(PILOT), "Expected the original pilot100 IDs in order")
    check(plan["data"] == prior["data"][BASELINE], "Retail input fingerprints changed")
    check(audit._sha(plan["transport"]) == TRANSPORT_SHA, "Unexpected pilot transport")
    settings = audit.SETTINGS + audit.FEATURES + ("token_cap",)
    check(all(plan[k] == old_build[k] for k in settings), "Different service or evaluation settings")
    ready = sum(audit.file_at(folder, str(t), "trial-1", "result.json").is_file() for t in PILOT)
    check(ready == len(PILOT), f"Incomplete pilot ({ready}/{len(PILOT)} final results)")

    # Validate the complete published split first, then restrict both arms to the fixed panel.
    all_rows, all_refs = audit._definitions(retail, audit.ANCHOR)
    by_id = {r["task"]: r for r in all_rows}
    rows = [by_id[t] for t in PILOT]
    refs = {t: all_refs[t] for t in PILOT}
    for row in rows:
        old = reference[row["task"]]
        check(old["group"] == row["group"] == "multi" and old["refs"] == row["refs"],
              "Changed reference actions")
        row[BASELINE] = old[BASELINE]
    check(sum(row["refs"] for row in rows) == 51, "Wrong reference total")

    manifest = audit._plan(folder, refs, audit.retail_outcomes._fingerprints(retail))
    check(plan == manifest, "Manifest changed during audit")
    domain = "mcp_tools/retail_domain.py"
    check(sha256((audit.REPO / domain).read_bytes()).hexdigest() == manifest["source"][domain],
          "Different argument canonicalization module")
    authorize = consent_replay(consent_root or audit.REPO, manifest)
    checks, hashes = audit._outcomes([outcomes] if outcomes else [], [batch])
    build = audit._read_arm(folder, batch, manifest, rows, refs, checks.get(batch))
    check(build["tariff_sha256"] == old_build["tariff_sha256"], "Changed tariff")
    verified = 0
    cases = []
    semantic = Counter()
    classifier = Counter()
    for row in rows:
        task = row["task"]
        events = audit.file_at(folder, str(task), "trial-1", "events.jsonl")
        verified += verify_route(events, task, row[batch]["turns"])
        target = row[batch]
        consent = audit_consent(audit, events.parent, authorize, target["written"])
        semantic.update(consent)
        # The archived v7 comparison only recognized source="classifier". Preserve
        # that measurement separately, and count independently replayed approvals
        # for this route before calculating summary statistics or safety flags.
        old = {k: target[k] for k in ("approvals", "approved_without_commit",
                                       "approved_never_committed", "writes_without_approval")}
        classifier.update(old)
        missing = consent["approved"] - consent["verified_writes"]
        check(missing >= 0, "More writes than verified approvals")
        target.update(approvals=consent["approved"], approved_without_commit=missing,
                      approved_never_committed=missing,
                      writes_without_approval=target["written"] - consent["verified_writes"])
        cases.append({"task": task, "refs": row["refs"],
                      BASELINE: public_counts(row[BASELINE]), batch: public_counts(target),
                      "semantic_consent": consent, "legacy_classifier_only": old})
    meter = audit._meter(folder, batch, manifest["token_cap"], rows)
    block = audit._block(rows, (BASELINE, batch))
    now = block["summary"][batch]
    check(now["turns"] == verified and now["requests"] == meter["ok"]
          and now["tokens"] == meter["billed_tokens"], "Meter or turn totals disagree")
    check(meter["shared_cap"] == manifest["token_cap"], "Shared token cap changed")
    check(not set(meter["anomalies"]) - {"rate_limited"}, "Unsettled or unexpected meter entries")
    for totals in block["summary"].values():
        # Keep only normalized terminal codes and avoid treating local tariff estimates as invoices.
        check(set(totals["terminations"]) <= audit.service.ENDINGS.keys(), "Unexpected stop code")
        totals.pop("total_cny")
        totals.pop("service_cny")

    return {
        "version": 1, "protocol": "retail_free_dialogue_pilot20_cents", "arms": [BASELINE, batch],
        "cases": cases, **block,
        "evidence": {
            "baseline_report_sha256": REPORT_SHA, "selection": "pilot100", "ids": list(PILOT),
            "builds": {BASELINE: old_build, batch: build}, "data": prior["data"][BASELINE],
            "semantic_turns_verified": verified, "pilot_meter": meter, "outcome_sha256": hashes,
            "semantic_consent": dict(semantic), "legacy_classifier_only": dict(classifier),
            "consent_source_sha256": manifest["source"]["agents/semantic_consent.py"],
        },
        "limits": [
            "Twenty previously used multi-action tasks. One independently simulated dialogue per arm and task.",
            "The baseline is a subset of the archived full102 report. The semantic run used a later code snapshot.",
            "All planned cases count, including invalid runs. Matching operations and strict task passes differ.",
            "The paired result describes these runs only. It cannot isolate a model or controller effect.",
            "Pilot approvals require a matching recorded decision and a whole-message replay against the prior preview.",
            "legacy_classifier_only ignores semantic_consent by design. Its counts are not used for the pilot safety result.",
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--tau", type=Path)
    parser.add_argument("--batch", default="cpsem4")
    parser.add_argument("--consent-root", type=Path, help="Trusted source snapshot for an older consent policy")
    parser.add_argument("--outcomes", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--progress", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    sys.path.insert(0, str(root))
    from evaluation.harness import v10_audit as audit

    check(audit.REPO == root, "Unexpected checkout")
    if args.progress:
        check(not args.out and not args.outcomes, "Progress mode only checks completed turns")
        return progress(audit, args.runs.resolve(), args.batch)
    check(args.tau is not None, "Full audit requires --tau")
    retail = args.tau.resolve() / "data/tau2/domains/retail"
    report = score(audit, args.runs.resolve(), args.batch, retail, args.outcomes, args.consent_root)
    for name, s in report["summary"].items():
        print(name, f"{s['success']}/{s['planned']} passed, {s['matched']}/{s['reference_operations']} matched, "
                    f"{s['unmatched']} unmatched, {s['tokens']} tokens")
    print("Verified semantic turns:", report["evidence"]["semantic_turns_verified"])
    print("Semantic consent:", report["evidence"]["semantic_consent"])
    if args.out:
        out = args.out.resolve()
        check(out.suffix == ".json" and not out.is_relative_to(args.runs.resolve() / args.batch)
              and not out.is_relative_to(args.tau.resolve()), "Choose a new JSON outside the source files")
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with out.open("x", encoding="utf8", newline="\n") as target:
            target.write(payload)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Diagnostics must not echo untrusted customer text, filesystem paths or malformed records.
        reason = str(exc) if isinstance(exc, PilotError) else type(exc).__name__
        raise SystemExit("Pilot audit stopped. " + reason) from None
