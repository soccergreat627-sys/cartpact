"""Audit the visibility of missing Retail operations in customer utterances, offline.

This is a diagnostic of observed conversations. It does not infer the customer's
private goals, attribute causality or alter the official score.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import combinations, groupby
import json
from pathlib import Path
import re
import sqlite3
from unittest.mock import patch

from . import flow_compare, flow_diagnosis, retail_outcomes, v7_compare, v8_parity, v9_audit
from .plan_audit import require
from .plan_challenge import KINDS, read
from .service_report import file_at, grade
from .session import is_write_event


DEFAULT = ("full82", "full90", "full93")
OUTPUT = Path("reports/archive/plan-v93-coverage.json")
PARTITION = ("reference_error", "not_bound", "only_subcent_eligible", "db_pass_nl_fail",
             "mixed", "absent_target_cue", "named_with_trace_signal", "named_only", "unknown")
FLAGS = ("not_bound", "reference_error", "aborted", "db_pass_nl_fail", "only_subcent_eligible",
         "repeat_no_progress", "missing_family", "missing_both",
         "missing_target", "missing_target_no_blanket", "missing_target_no_broad_cue",
         "named_request", "named_no_revision", "all_gaps_named", "same_scope_mismatch", "unmatched_commit")

# High recall on purpose. Even a denied mention is evidence that a topic came up.
ADDRESS = (r"\b(?:address\w*|ship\w*|deliver\w*|destinat\w*|redirect\w*|rerout\w*|relocat\w*|"
           r"moved?|moving|home|street|road|avenue|apt|suite|unit|mailing|location|zip|postal)\b")
RETURN = r"\b(?:refund\w*|return\w*|send\w* back|give\w* back|take\w* back|money back|back to)\b"
CANCEL = (r"\b(?:cancel\w*|remove\w*|drop\w*|void\w*|mistake|no longer|unwanted|stop\w*|undo|"
          r"not need|don.t need|don.t want|keep\w*)\b")
VARIANT = (r"\b(?:exchang\w*|swap\w*|switch\w*|replac\w*|instead|upgrad\w*|adjust\w*|larger|smaller|"
           r"cheaper|cheapest|model|version|variant|different|another|size\w*|colou?r\w*|material|"
           r"style|options?|specs?|specifications?)\b")
EDIT = r"\b(?:chang\w*|modif\w*|edit\w*|updat\w*)\b"
BLANKET = r"\b(?:all|every|both|everything|rest|any|remaining|except)\b"
BROAD = r"\b(?:all|both|every\w*|rest|remaining|any|except|other|two|three|multiple|several|couple)\b"
FAMILY = {"return": RETURN+"|"+CANCEL, "cancel": CANCEL+"|"+RETURN, "exchange": VARIANT+"|"+EDIT,
          "modify_items": VARIANT+"|"+EDIT, "modify_address": ADDRESS, "modify_user_address": ADDRESS}
STRICT = {"return": r"\b(?:return\w*|send\w* back)\b", "cancel": r"\bcancel\w*\b",
          "exchange": r"\b(?:exchang\w*|replace\w*|swap\w*)\b",
          "modify_items": r"\b(?:exchang\w*|swap\w*|replac\w*|modif\w*|chang\w*|switch\w*|adjust\w*)\b",
          "modify_address": EDIT, "modify_user_address": EDIT}
VETO = (r"\b(?:not|no|never|keep|don.t|won.t|wouldn.t|can.t|cannot|except|instead|ignore|"
        r"forget|unless|if|maybe|perhaps|might|possibly|rather|without|unsure)\b")
REVISION = r"\b(?:actually|changed my mind|don.t|do not|please stop|cancel that|no,|nevermind|instead)\b"
ALIASES = {
    "bookshelf": r"bookshel(?:f|ves)", "wristwatch": r"(?:wrist-?)?watch(?:es)?",
    "sneakers": r"sneakers?|shoes?|footwear", "luggage": r"luggage|suitcases?|bags?",
    "bicycle": r"bikes?|bicycles?", "backpack": r"backpacks?|bags?|rucksacks?",
    "watch": r"watch(?:es)?|smartwatch(?:es)?", "charger": r"chargers?|charging|power banks?",
}


def _mention(text, value):
    return bool(value and re.search(r"\b"+re.escape(value.lower().lstrip("#"))+r"\b", text))


def _common(text, item):
    # A loose alias is never used to declare an affirmative request.
    words = re.findall(r"[a-z0-9]+", item["name"].lower())
    return any(re.search(r"\b(?:"+ALIASES.get(w, re.escape(w)+r"(?:s|es)?")+r")\b", text)
               for w in words if len(w) >= 3)


def _measure(signature, messages, actual, orders, names):
    kind, raw = signature
    args = json.loads(raw)
    oid, pairs = args.get("order_id", ""), args.get("pairs", [])
    order = orders.get(oid, {})
    old = {x for x, _ in pairs}
    items = [i for i in order.get("items", []) if kind == "cancel" or i["item_id"] in old]
    require(not old or old <= {i["item_id"] for i in items}, "Missing reference item")
    require(kind in FAMILY and kind in STRICT, "Unsupported multi-operation family")

    def anchored(text, strong):
        if _mention(text, oid) or any(_mention(text, x) or _mention(text, y) for x, y in pairs):
            return True
        if kind in ("modify_address", "modify_user_address"):
            if strong:
                return kind == "modify_user_address" and bool(
                    re.search(r"\b(?:account|profile|default|user)\b", text))
            role = (r"\b(?:account|profile|default|user) (?:mailing |shipping )?address\b"
                    if kind == "modify_user_address"
                    else r"\b(?:ship(?:ment|ping)?|delivery|order|package) (?:to|address)|address (?:for|on|of)\b")
            return any(_mention(text, args.get(k)) for k in ("zip", "address1", "city")) or bool(re.search(role, text))
        if not strong and kind == "cancel" and re.search(
                r"\b(?:pending|unshipped|all|remaining|both|entire|whole) orders?\b", text):
            return True
        for item in items:
            if strong and names[order["user_id"], item["name"]] == 1 and _mention(text, item["name"]):
                return True
            if not strong and (_common(text, item) or _mention(text, item["item_id"])):
                return True
        return False

    family = any(re.search(FAMILY[kind], s) for s in messages)
    target = any(anchored(s, False) for s in messages)
    scoped = any(k == kind and json.loads(arg).get("order_id", "") == oid for k, arg in actual)
    explicit = []
    for turn, text in enumerate(messages, 1):
        for sentence in re.split(r"[.?!;\n]+", text):
            if re.search(VETO, sentence) or not re.search(STRICT[kind], sentence) or not anchored(sentence, True):
                continue
            if "address" in kind and not re.search(r"\b(?:address\w*|shipping|delivery)\b", sentence):
                continue
            explicit.append(turn)
            break
    return dict(kind=kind, scoped=scoped, missing_family=not family and not scoped,
                blanket=any(re.search(BLANKET, s) for s in messages), missing_target=not target and not scoped,
                weak_scope=any(re.search(BROAD, s) for s in messages), positive_turns=explicit,
                later_revision=bool(explicit and any(re.search(REVISION, s) for s in messages[explicit[-1]:])))


def _slot_checks(expected, actual, commits, messages, orders):
    """Compare only a unique unmatched write of the same kind on the same order."""
    checks = []
    for kind, signature in (expected-actual).elements():
        gold = json.loads(signature)
        oid = gold.get("order_id")
        options = [(k, s) for k, s in (actual-expected).elements()
                   if k == kind and json.loads(s).get("order_id") == oid]
        if len(options) != 1 or len(commits[options[0]]) != 1:
            continue
        key = options[0]
        turn = commits[key][0]
        real = json.loads(key[1])
        prior = messages[:turn]
        if real.get("payment_method_id") != gold.get("payment_method_id"):
            old, new = ((d.get("payment_method_id") or "").rsplit("_", 1)[0].replace("_", " ")
                        for d in (gold, real))
            for i, text in enumerate(prior, 1):
                if _mention(text, new) and not _mention(text, old) and not re.search(VETO, text):
                    checks.append(dict(signal="alternative_payment_named", write_turn=turn, user_turn=i))
                    break
        if real.get("address1") != gold.get("address1"):
            for i, text in enumerate(prior, 1):
                if (_mention(text, real.get("address1")) and _mention(text, real.get("zip"))
                        and not re.search(VETO, text)):
                    checks.append(dict(signal="alternative_street_and_zip_named", write_turn=turn, user_turn=i))
                    break
        old, new = (Counter(u for u, _ in a.get("pairs", [])) for a in (gold, real))
        for sku in (old-new).elements():
            item = next(it for it in orders[oid]["items"] if it["item_id"] == sku)
            user = next((i for i, text in enumerate(messages, 1)
                         if _common(text, item) or _mention(text, sku)), None)
            tag = "not_named" if user is None else "named_before" if user <= turn else "named_late"
            checks.append(dict(signal="missing_sku_"+tag, write_turn=turn, user_turn=user))
    return checks


def _repeats(messages, bound, progress):
    """Repeated identical utterances after binding with no draft, display or write."""
    if not bound:
        return []
    repeated = []
    for text, sequence in groupby(range(bound+1, len(messages)+1),
                                  lambda i: " ".join(messages[i-1].strip(" .!?").split())):
        turns = list(sequence)
        if len(text) >= 20 and len(turns) >= 3 and not progress.intersection(turns):
            repeated.append(turns)
    return repeated


def _observe(path, batch, task, refs, db, seed, names, audit):
    raw = read(file_at(path, "result.json"))
    v8_parity._check(raw, read(file_at(path, "judge.json")), task)
    require(raw["model"] == "glm-4-flashx-250414", "Unexpected trial model")
    with file_at(path, "events.jsonl").open(encoding="utf-8-sig") as reader:
        turns = [json.loads(line) for line in reader if line.strip()]
    turns = [t for t in turns if t.get("type", "turn") == "turn"]
    require(len(turns) == raw["turns"] and all(
        t["turn"] == i and t["run_id"] == batch and t["case_id"] == f"{task}-t1"
        for i, t in enumerate(turns, 1)), "Unexpected trial events")
    messages = [t["user_message"].lower().replace("’", "'") for t in turns]
    ledger = flow_diagnosis.ledger(file_at(path, "retail.sqlite"), turns)
    users, actions, _ = ledger
    # Deliberately supply only the reference writes. No scenario or persona fields.
    owner = flow_diagnosis.owner({"evaluation_criteria": {"actions": refs}}, db)
    ops = v7_compare._operations(turns, ledger, refs, owner)
    expected = Counter(flow_compare.signature(KINDS[r["name"]], r["arguments"]) for r in refs)
    actual, bound, progress, commits = Counter(), None, set(), defaultdict(list)
    for i, turn in enumerate(turns, 1):
        for event in turn["store_events"]:
            kind = event["event_type"]
            if kind == "identity_bound":
                bound = i
            if kind.endswith(("_prepared", "_displayed")) or is_write_event(kind):
                progress.add(i)
            if is_write_event(kind):
                action = actions[event["op_id"]]
                args = json.loads(action["args_json"])
                if users[event["event_id"]] != owner or args.get("user_id", owner) != owner:
                    continue
                signature = flow_compare.signature(action["kind"], args)
                actual[signature] += 1
                commits[signature].append(i)
    require(actual.total()+ops["wrong_owner_writes"] == ops["written"] == raw["safety"]["writes"]
            and (expected & actual).total() == ops["matched"], "Unreconciled write counts")
    reference_error = bool(raw.get("reference_errors")) or raw.get("db_status") == "INVALID_REFERENCE"
    if audit is not None:
        require(audit["refs"] == expected.total() and audit["reference_error"] is reference_error
                and audit[batch]["success"] is raw["success"] and audit[batch]["turns"] == len(turns)
                and audit[batch]["db"] == grade(raw, "db") and audit[batch]["nl"] == grade(raw, "nl")
                and all(audit[batch][k] == x for k, x in ops.items()), "Different formal audit")
    gaps = [_measure(k, messages, actual, db["orders"], names) for k in (expected-actual).elements()]
    repeated = _repeats(messages, bound, progress)
    exact = not gaps and not ops["unmatched"]
    rounding = (exact and raw.get("db_reward") == 0
                and "only_subcent_eligible" in v8_parity._case(path, task, seed, False))
    flags = {
        "reference_error": reference_error, "not_bound": not bound, "only_subcent_eligible": rounding,
        "db_pass_nl_fail": raw.get("db_reward") == 1 and raw.get("nl_reward") == 0,
        "aborted": raw["termination"] != "USER_STOP", "repeat_no_progress": bool(repeated),
        "missing_family": any(g["missing_family"] for g in gaps),
        "missing_both": any(g["missing_family"] and g["missing_target"] for g in gaps),
        "missing_target": any(g["missing_target"] for g in gaps),
        "missing_target_no_blanket": any(g["missing_target"] and not g["blanket"] for g in gaps),
        "missing_target_no_broad_cue": any(g["missing_target"] and not g["weak_scope"] for g in gaps),
        "named_request": any(g["positive_turns"] for g in gaps),
        "named_no_revision": any(g["positive_turns"] and not g["later_revision"] for g in gaps),
        "all_gaps_named": gaps and all(g["positive_turns"] for g in gaps),
        "same_scope_mismatch": any(g["scoped"] for g in gaps),
        "unmatched_commit": ops["unmatched"] > 0,
    }
    return dict(task=task, passed=raw["success"], flags=[k for k in FLAGS if flags[k]],
                repeat_turns=repeated, gaps=gaps,
                slot_checks=_slot_checks(expected, actual, commits, messages, db["orders"]),
                matched=ops["matched"], written=ops["written"])


def _bucket(flags):
    for key in PARTITION[:4]:
        if key in flags:
            return key
    named = "named_request" in flags
    if "missing_target_no_blanket" in flags:
        return "mixed" if named else "absent_target_cue"
    if named:
        if {"repeat_no_progress", "same_scope_mismatch"}.intersection(flags):
            return "named_with_trace_signal"
        return "named_only"
    return "unknown"


def _summary(rows):
    failures = [r for r in rows if not r["passed"]]
    flags = {k: [r["task"] for r in failures if k in r["flags"]] for k in FLAGS}
    partition = {k: [] for k in PARTITION}
    for row in failures:
        partition[_bucket(row["flags"])].append(row["task"])
    excluded = set(flags["reference_error"] + flags["not_bound"])
    eligible = [r["task"] for r in failures if r["task"] not in excluded]
    missed = sum(len(r["gaps"]) for r in rows)
    matched = sum(r["matched"] for r in rows)
    written = sum(r["written"] for r in rows)
    require(sum(map(len, partition.values())) == len(failures), "Incomplete failure partition")
    return dict(planned=len(rows), success=len(rows)-len(failures), failed=len(failures),
                reference_operations=missed+matched, matched=matched, written=written, missed=missed,
                unmatched=written-matched, flags=flags, partition=partition, cases=rows,
                counts={k: len(ids) for k, ids in flags.items()},
                partition_counts={k: len(ids) for k, ids in partition.items()},
                eligible_failures=dict(planned=len(eligible), task_ids=eligible,
                                       counts={k: len(set(ids)-excluded) for k, ids in flags.items()}))


def _paired(left, right):
    """Overlap only, with each side's own eligibility. No causal effect estimate."""
    result = {}
    for k in ("missing_target", "missing_target_no_blanket", "named_request",
              "repeat_no_progress", "same_scope_mismatch"):
        a, b = (set(x["flags"][k]).intersection(x["eligible_failures"]["task_ids"]) for x in (left, right))
        result[k] = dict(both=sorted(a & b), left_only=sorted(a-b), right_only=sorted(b-a))
    return result


NOTES = [
    "仅分析存在至少两笔参考写操作的任务。原始严格得分与参考异常原样保留，不作重判。",
    "只从客户实际发言提取英语词面证据。业务范围由种子数据库、参考操作与实际账本确定。"
    "不从模拟客户的私有指令、助手回复或模型推理中推断客户表达。",
    "flags 可重叠，仅汇总失败题。partition 按参考异常、未绑定、全部精确命中后仅亚分尾差、"
    "数据库一致但自然语言失败的优先级先归类，随后按下述信号互斥归类。",
    "eligible_failures 仅从失败题中剔除参考异常和未绑定。它是诊断子集，不能替代官方分母。",
    "missing_target 表示存在未命中参考操作，且同一操作和订单无写入，客户全程未出现对应订单号、"
    "商品或别名等范围线索。地址另检查城市、邮编、街道或地址角色，取消另检查整单描述。",
    "missing_target_no_blanket 进一步排除全程有 all、both、every 等量词的题。"
    "missing_target_no_broad_cue 还排除 other、two、several 等更宽泛的词。",
    "named_request 表示未命中的某项操作在一句话中同时出现动作词及订单号、商品编号、"
    "账户内唯一商品名或明确的账户地址角色，排除部分否定、条件和不确定表达。"
    "positive_turns 从 1 起算，可包含写入后的发言。later_revision 仅标记后续疑似修正措辞。",
    "mixed 同题兼有缺少目标且无全量词和明确表达两类信号。absent_target_cue 只有前者。"
    "named_with_trace_signal 有明确表达，同题另有同范围写入未匹配或连续重复。"
    "两类信号可能对应不同操作。named_only 只有明确表达。unknown 其余均不可归因。",
    "repeat_no_progress 指绑定后至少连续三轮客户原话经空格、大小写和句末标点归一后相同，"
    "不少于 20 个字符，且这些轮次无新预览、展示或写入。它不排除其他服务进展。",
    "slot_checks 只在同范围有唯一额外写入时标记支付渠道、街道和邮编或漏掉商品的首次指称。"
    "named_before 含写入当轮，named_late 指写入之后。别名和同名商品可能误匹配。",
    "口语、省略、代词和跨轮指代会造成漏检，提到商品也不意味着授权。助手追问可影响客户披露。"
    "这些信号不等同于客户未表达、模拟模型失误或程序缺陷，配对差异不能证明因果。",
]


def analyze(v8, runs, data, *, batches=DEFAULT, audit=None):
    batches = tuple(batches)
    require(batches and len(set(batches)) == len(batches) and all(
        b == v9_audit.BASE or re.fullmatch(r"full9[0-9]+", b) for b in batches), "Invalid batch selection")
    roots = {b: v8 if b == v9_audit.BASE else runs for b in batches}
    docs = read(file_at(data, "tasks.json"))
    tasks = {int(t["id"]): [a for a in t["evaluation_criteria"]["actions"] or [] if a["name"] in KINDS]
             for t in docs}
    require(len(tasks) == len(docs), "Duplicate tasks")
    multi = {n: refs for n, refs in tasks.items() if len(refs) > 1}
    require((len(multi), sum(map(len, multi.values()))) == v9_audit.SPLIT["multi"], "Changed Retail split")
    with patch.dict(v7_compare.EXPECTED, dict.fromkeys(batches, "111")):
        manifests = v7_compare._plans(roots, tasks, retail_outcomes._fingerprints(data))
    seed = file_at(data, "db.json").read_bytes()
    db = json.loads(seed.decode("utf-8-sig"))
    names = Counter((o["user_id"], i["name"]) for o in db["orders"].values() for i in o["items"])
    result = dict(version=1, batches={}, notes=NOTES, data=manifests[batches[0]]["data"],
                  source_sha256={}, audit_sha256=None)
    index = {}
    if audit is not None:
        body = audit.read_bytes().replace(b"\r\n", b"\n")
        source = json.loads(body.decode("utf-8-sig"))
        require(source["version"] == 1 and source["data"] == result["data"]
                and sorted(c["task"] for c in source["cases"]) == sorted(tasks), "Different audit tasks")
        index = {c["task"]: c for c in source["cases"] if c["group"] == "multi"}
        require(index.keys() == multi.keys(), "Different audited multi cohort")
        result["audit_sha256"] = sha256(body).hexdigest()
    for name, root in roots.items():
        manifest = manifests[name]
        require(manifest["v8"] == "1" and manifest.get("v9", "0") == ("0" if name == v9_audit.BASE else "1"),
                "Wrong version flags")
        digest = sha256(json.dumps(manifest["source"], sort_keys=True).encode()).hexdigest()
        result["source_sha256"][name] = digest
        require(all(file_at(root, name, str(n), "trial-1", "result.json").is_file() for n in tasks),
                "Incomplete batch")
        rows = [_observe(file_at(root, name, str(n), "trial-1"), name, n, refs, db, seed, names, index.get(n))
                for n, refs in sorted(multi.items())]
        summary = result["batches"][name] = _summary(rows)
        if audit is not None:
            block = source["groups"]["multi"]["summary"][name]
            require(source["builds"][name]["source_sha256"] == digest and
                    all(summary[k] == block[k] for k in ("planned", "success", "failed", "reference_operations",
                                                         "matched", "written", "unmatched")) and
                    summary["missed"] == block["unmatched_reference_operations"], "Different audit totals")
    result["paired"] = {f"{a}_vs_{b}": _paired(result["batches"][a], result["batches"][b])
                        for a, b in combinations(batches, 2)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("v8", "runs", "data"):
        parser.add_argument("--"+arg, type=Path, required=True)
    parser.add_argument("--batches", nargs="+", default=DEFAULT)
    parser.add_argument("--audit", type=Path, help="Optional plan-v9-full.json for trial-by-trial checks")
    parser.add_argument("--out", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    roots = {k: getattr(args, k).resolve() for k in ("v8", "runs", "data")}
    out = args.out.resolve()
    if out.suffix.lower() != ".json" or out.exists() or any(out.is_relative_to(root) for root in roots.values()):
        parser.error("Choose a new JSON path outside the data and run directories")
    try:
        result = analyze(**roots, batches=args.batches, audit=args.audit)
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        with out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, StopIteration, sqlite3.Error):
        parser.error("Missing or inconsistent Retail inputs, audits, judges, events or ledgers")
    for name, block in result["batches"].items():
        print(name, "failed", block["failed"], "of", block["planned"], block["partition_counts"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
