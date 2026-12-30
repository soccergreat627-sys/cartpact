"""Full retail transaction interoperability check, independent of the agent and scorer.

Use the official checkout's interpreter or provide its dependency directory via
--site-packages. The one-shot CLI forbids network connections. No trajectories,
evaluation outputs, private service data, API keys or LLMs are needed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys

from mcp_tools import retail_domain as domain

CENT = Decimal("0.01")
BUCKETS = ("reference_error", "no_write", "local_rejected", "strict_match",
           "subcent_amount_only", "structure_or_value_difference")
READ_TOOLS = {"find_user_id_by_name_zip", "find_user_id_by_email", "get_user_details",
              "get_order_details", "get_product_details", "get_item_details", "calculate",
              "transfer_to_human_agents"}


def official_replay(env, actions):
    """Follow EnvironmentEvaluator's gold branch, including continuing after an exception."""
    valid, errors = [], []
    for index, action in enumerate(actions):
        if action.name not in domain.WRITE_KINDS and action.name not in READ_TOOLS:
            raise ValueError("Unclassified public tool")
        try:
            env.make_tool_call(tool_name=action.name, requestor=action.requestor,
                               **deepcopy(action.arguments))
        except Exception as exc:
            # Reference errors are first-class outcomes, never invisible successes.
            errors.append((index, action.name, type(exc).__name__))
        else:
            if action.name in domain.WRITE_KINDS:
                valid.append((index, action.name, deepcopy(action.arguments)))
    return valid, errors


def local_replay(seed, writes, amount_format="cents"):
    """No store, tools server, auth, planning or model involvement. Use the raw seed."""
    state = json.loads(seed)
    rejected = []
    for index, name, raw in writes:
        kind = domain.WRITE_KINDS[name]
        try:
            args = domain.canonical_args(kind, raw)
            # modify_user_address uses user_id for lookup only; it is not in canonical args.
            oid = args.get("order_id")
            order = state["orders"].get(oid) if oid else None
            if kind != "modify_user_address" and order is None:
                raise domain.DomainError("Invalid order")
            uid = raw.get("user_id") if order is None else order["user_id"]
            if uid not in state["users"]:
                raise domain.DomainError("Invalid customer")
            new_order, customer, _ = domain.apply_write(kind, args, order, state["users"][uid],
                                                        state["products"], amount_format=amount_format)
        except domain.DomainError:
            rejected.append((index, name))
            continue
        if oid:
            state["orders"][oid] = new_order
        state["users"][uid] = customer
    return state, rejected


def differing_values(left, right, path=()):
    """Yield paths internally only. Preserve sequence order, types and float representation."""
    if isinstance(left, dict) and isinstance(right, dict):
        for key in left.keys() | right.keys():
            if key in left and key in right:
                yield from differing_values(left[key], right[key], (*path, key))
            else:
                yield (*path, key), None, None
    elif isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            yield path, None, None
        for i, (a, b) in enumerate(zip(left, right)):
            yield from differing_values(a, b, (*path, i))
    elif (type(left) is not type(right) or left != right
          or (isinstance(left, float) and left.hex() != right.hex())):
        yield path, left, right


def field(path):
    """Only an explicit whitelist of aggregate field names can leave this process."""
    match path:
        case ("orders", _, "payment_history", _, "amount"):
            return "payment_amount", True
        case ("orders", _, "exchange_price_difference"):
            return "exchange_delta", True
        case ("orders", _, "items", _, "price"):
            return "item_price", True
        case ("users", _, "payment_methods", _, "balance"):
            return "balance", True
        case ("orders", _, "items", _, "options", *_):
            return "item_options", False
        case ("orders", _, "items", _, "item_id"):
            return "item_id", False
        case ("orders", _, "items", *_):
            return "items", False
        case ("orders", _, "payment_history", *_):
            return "payment_details", False
        case ("orders", _, "status"):
            return "status", False
        case ("orders" | "users", _, "address", *_):
            return "address", False
        case _:
            return "other", False


def money_gap(a, b):
    """A small distance across a rounding boundary is still a real cent difference."""
    if not all(type(x) in (int, float) and math.isfinite(x) for x in (a, b)):
        return None
    x, y = Decimal(str(a)), Decimal(str(b))
    gap = abs(x - y)
    if gap >= CENT or x.quantize(CENT, ROUND_HALF_UP) != y.quantize(CENT, ROUND_HALF_UP):
        return None
    return gap


def difference(gold, local):
    counts = Counter()
    max_gap = Decimal(0)
    for path, a, b in differing_values(gold, local):
        name, monetary = field(path)
        gap = money_gap(a, b) if monetary else None
        if gap is None:
            counts[name] += 1
        else:
            counts["subcent_" + name] += 1
            max_gap = max(max_gap, gap)
    if not counts:
        raise ValueError("Hash mismatch without a typed DB difference")
    label = ("subcent_amount_only" if all(k.startswith("subcent_") for k in counts)
             else "structure_or_value_difference")
    return label, dict(sorted(counts.items())), str(max_gap)


def last_variant_signature(writes, gold, local):
    """Observe the multi-item overwrite pattern, without reimplementing official logic."""
    for _, name, args in writes:
        if name != "modify_pending_order_items" or len(args["new_item_ids"]) < 2:
            continue
        oid = args["order_id"]
        last = args["new_item_ids"][-1]
        for a, b in zip(gold["orders"][oid]["items"], local["orders"][oid]["items"]):
            if (a["item_id"] != b["item_id"] or b["item_id"] not in args["new_item_ids"][:-1]
                    or a["product_id"] != b["product_id"]):
                continue
            own = local["products"][b["product_id"]]["variants"][b["item_id"]]
            last_row = next((r for r in local["orders"][oid]["items"] if r["item_id"] == last), None)
            if not last_row:
                continue
            final = local["products"][last_row["product_id"]]["variants"][last]

            def attrs(v):
                return v["price"], v["options"]

            if attrs(a) == attrs(final) != attrs(own) == attrs(b):
                return True
    return False


def compare(task, seed, get_environment, retail_db, amount_format="cents"):
    if task.initial_state is not None:
        raise ValueError("Only the original retail tasks with blank initial state are supported")
    actions = task.evaluation_criteria.actions
    expected = [a.name for a in actions if a.name in domain.WRITE_KINDS]
    env = get_environment()
    gold = env.tools.db
    env.set_state(initialization_data=None, initialization_actions=None, message_history=[], strict=True)
    valid, errors = official_replay(env, actions)
    local, rejected = local_replay(seed, valid, amount_format)
    projected = retail_db.model_validate(local)
    gold_hash, local_hash = env.get_db_hash(), projected.get_hash()
    if gold_hash != gold.get_hash():
        raise ValueError("Official environment and RetailDB do not expose the same state")
    shape, fields, gap, signature = "strict_match", {}, "0", False
    if gold_hash != local_hash:
        left, right = gold.model_dump(), projected.model_dump()
        shape, fields, gap = difference(left, right)
        signature = last_variant_signature(valid, left, right)
    bucket = ("reference_error" if errors else "no_write" if not expected
              else "local_rejected" if rejected else shape)
    return dict(task=int(task.id), actions=len(actions), expected=expected, errors=errors,
                valid=[name for _, name, _ in valid], rejected=rejected, shape=shape,
                fields=fields, gap=gap, signature=signature, bucket=bucket,
                gold=gold_hash, local=local_hash)


def ids(rows, predicate):
    tasks = sorted(r["task"] for r in rows if predicate(r))
    return dict(count=len(tasks), task_ids=tasks)


def summarize(rows):
    """The primary partition is disjoint. Supplemental flags can overlap."""
    complete = [r for r in rows if not r["errors"] and r["expected"]]
    strict = [r for r in complete if r["bucket"] == "strict_match"]
    rejected = [pair for r in rows for pair in r["rejected"]]
    errors = [item for r in rows for item in r["errors"]]
    affected = [r for r in complete if r["shape"] == "subcent_amount_only"]
    fields = {k: ids(complete, lambda r: k in r["fields"])
              for k in sorted({f for r in complete for f in r["fields"]})}
    return dict(
        tasks=len(rows), actions=sum(r["actions"] for r in rows),
        attempted_writes=sum(len(r["expected"]) for r in rows),
        official_successful_writes=sum(len(r["valid"]) for r in rows),
        local_rejections=len(rejected), reference_errors=len(errors),
        reference_errors_by_tool=dict(sorted(Counter(name for _, name, _ in errors).items())),
        reference_errors_by_type=dict(sorted(Counter(cls for _, _, cls in errors).items())),
        complete_reference_write_tasks=len(complete), strict_matches=len(strict),
        strict_match_percent=round(len(strict) * 100 / len(complete), 2) if complete else None,
        partition={b: ids(rows, lambda r: r["bucket"] == b) for b in BUCKETS},
        all_no_write=ids(rows, lambda r: not r["expected"]),
        all_local_rejected=ids(rows, lambda r: bool(r["rejected"])),
        all_reference_write_error=ids(rows, lambda r: any(
            name in domain.WRITE_KINDS for _, name, _ in r["errors"])),
        all_db_comparisons_including_invalid=dict(sorted(Counter(r["shape"] for r in rows).items())),
        differing_fields_in_complete_write_tasks=fields,
        largest_subcent_only_gap=str(max((Decimal(r["gap"]) for r in affected), default=Decimal(0))),
        observed_last_variant_reuse=ids(complete, lambda r: r["signature"]),
        # No DB contents, order/user IDs, raw tool arguments, hashes of individual DBs or exceptions.
        exceptions_and_mismatches=[
            dict(task=r["task"], bucket=r["bucket"], db=r["shape"], fields=r["fields"],
                 failed_reference_actions=[name for _, name, _ in r["errors"]],
                 local_rejections=[name for _, name in r["rejected"]])
            for r in rows if r["errors"] or r["rejected"] or r["shape"] != "strict_match"]
    )


def provenance(root):
    files = {
        "domain": Path(domain.__file__),
        **{f: root / "data" / "tau2" / "domains" / "retail" / f
           for f in ("db.json", "tasks.json", "policy.md")},
        **{f: root / "src" / "tau2" / f for f in
           ("domains/retail/environment.py", "domains/retail/tools.py", "domains/retail/data_model.py",
            "environment/environment.py", "environment/toolkit.py", "environment/db.py", "utils/utils.py")},
    }
    return {label: sha256(f.read_bytes()).hexdigest() for label, f in files.items()}


def consistency(first, second):
    if first != second:
        raise ValueError("Independent database replays differ")
    return sha256(json.dumps(first, sort_keys=True).encode()).hexdigest()


def audit(root, amount_format="cents"):
    from tau2.domains.retail.data_model import RetailDB
    from tau2.domains.retail.environment import RETAIL_DB_PATH, RETAIL_TASK_SET_PATH, get_environment, get_tasks
    import tau2

    root = root.resolve()
    data = root / "data" / "tau2" / "domains" / "retail"
    if (Path(tau2.__file__).resolve() != root / "src" / "tau2" / "__init__.py"
            or Path(RETAIL_DB_PATH).resolve() != data / "db.json"
            or Path(RETAIL_TASK_SET_PATH).resolve() != data / "tasks.json"):
        raise ValueError("Unexpected reference implementation or data path")
    hashes = provenance(root)
    seed = (data / "db.json").read_text("utf-8")
    if RetailDB.model_validate(json.loads(seed)).get_hash() != get_environment().get_db_hash():
        raise ValueError("Different initial databases")

    def replay(reverse):
        tasks = get_tasks(task_split_name=None)
        if len(tasks) != 114 or len({int(t.id) for t in tasks}) != len(tasks):
            raise ValueError("Expected the full 114 distinct official retail tasks")
        ordered = sorted(tasks, key=lambda t: int(t.id), reverse=reverse)
        traces = [compare(task, seed, get_environment, RetailDB, amount_format) for task in ordered]
        return sorted(traces, key=lambda r: r["task"])

    rows = replay(False)
    checksum = consistency(rows, replay(True))
    if hashes != provenance(root):
        raise ValueError("Input files changed during replay")
    return dict(version=1, scope="retail_reference_transaction_parity", source_sha256=hashes,
                amount_format=amount_format,
                replay_orders=["ascending", "descending"], identical_replay=True,
                replay_sha256=checksum, summary=summarize(rows), notes=[
        "仅检验交易层互操作性。没有调用 Agent、用户模拟器或模型，没有生成或调整任何 τ² 成绩。",
        "每题在全新官方环境重放完整参考序列，异常按官方语义记录后继续。另一份相同种子仅重放官方成功的写操作，逐次调用 canonical_args 与 apply_write，不继承官方运行时结果。",
        "只用官方环境 get_db_hash 与本地结果经同一官方 RetailDB 校验后的 get_hash 比较完整数据库。金额差异仍计严格不匹配。",
        "partition 依次区分参考异常、无写、本地拒绝、严格一致、仅分以下金额差异、其他结构或值差异。另列所有无写和异常标签，允许交叉。",
        "主分母仅含参考序列无异常且有写动作的任务。附加全量比对包含异常后部分执行的状态，不能视为有效参考结果。",
        "仅分以下要求每处差异都为白名单金额字段、绝对差小于 0.01 且按分四舍五入相同。其他差异保留字段类别，不把金额差异归为相等。",
        "末项规格复用标记要求多商品改款中官方前一项的价格和选项与末项相同、本地与前一项自身规格相同，且两规格不同。",
        "按任务编号正序与倒序各独立运行一次，复核每题双方严格摘要、异常位置、差异分类及汇总一致。"])


def offline_imports(root, packages):
    """Process-local, invoked only by the standalone CLI. Keep optional model clients offline."""
    def prohibit_network(event, _):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
            raise RuntimeError("This transaction audit runs offline")

    sys.addaudithook(prohibit_network)
    os.environ.update(TAU2_DATA_DIR=str(root / "data"), LITELLM_LOCAL_MODEL_COST_MAP="True",
                      HF_HUB_OFFLINE="1", PYTHON_DOTENV_DISABLED="1")
    if packages:
        sys.path.insert(0, str(packages.resolve()))
    sys.path.insert(0, str(root / "src"))
    from loguru import logger
    logger.remove()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tau-root", required=True, type=Path)
    parser.add_argument("--site-packages", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--amount-format", choices=["cents", "tau2-float"], default="cents")
    args = parser.parse_args()
    offline_imports(args.tau_root.resolve(), args.site_packages)
    report = audit(args.tau_root, args.amount_format)
    with args.out.open("xb") as stream:
        stream.write((json.dumps(report, ensure_ascii=False, indent=2) + "\n").encode("utf8"))
    print({k: v["count"] for k, v in report["summary"]["partition"].items()})
