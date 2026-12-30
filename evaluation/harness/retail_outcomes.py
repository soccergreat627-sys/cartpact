"""Offline τ² Retail outcome audit. Only the final aggregate JSON leaves the worker.

python -B -m evaluation.harness.retail_outcomes --runs ../OrderWeave-Runs \
    --tau /path/to/tau2-bench --batches service-base unseen-base --out outcomes.json

The unit is a (table, primary key) whose final value differs from the initial
value on at least one side. A refund event and a cancellation on the same
order therefore count once. This diagnostic does not change the τ² score.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from collections import Counter
from functools import lru_cache

TABLES = ("users", "orders", "products")
PARTS = ("fulfilled", "missed", "wrong_fields", "off_target")
STATUSES = ("ok", "reference_error", "invalid_run", "missing", "audit_mismatch",
            "data_mismatch", "replay_error")


def _totals(parts):
    good, missed, wrong, extra = (parts[k] for k in PARTS)
    return dict(fulfilled=good, missed=missed, wrong_fields=wrong, off_target=extra,
                wrong=wrong + extra, changed_entities=good + missed + wrong + extra,
                target_entities=good + missed + wrong, actual_entities=good + wrong + extra)


def entity_counts(initial, reference, actual):
    """Compare normalized RetailDB dumps. Never export identifiers or values."""
    absent = object()
    counts = Counter()
    for table in TABLES:
        start, target, end = initial[table], reference[table], actual[table]
        for key in start.keys() | target.keys() | end.keys():
            a, b, c = start.get(key, absent), target.get(key, absent), end.get(key, absent)
            if a == b:
                if a != c:
                    counts["off_target"] += 1
            elif b == c:
                counts["fulfilled"] += 1
            elif a == c:
                counts["missed"] += 1
            else:
                counts["wrong_fields"] += 1
    return _totals(counts)


def _read(path):
    return json.loads(path.read_text("utf-8-sig"))


def _fingerprints(retail):
    # Some installed seed files use CRLF while the local SQLite importer uses LF.
    result = {}
    for name in ("tasks.json", "db.json", "policy.md"):
        raw = (retail / name).read_bytes()
        lf = raw.replace(b"\r\n", b"\n")
        result[name] = {hashlib.sha256(data).hexdigest() for data in (lf, lf.replace(b"\n", b"\r\n"))}
    return result


class Replay:
    """Fresh database per reference task. No conversation, model or evaluator calls."""

    def __init__(self, tau):
        from tau2.data_model.tasks import Task
        from tau2.domains.retail.environment import RetailDB, get_environment

        retail = tau / "data" / "tau2" / "domains" / "retail"
        self.fingerprints = _fingerprints(retail)
        self.tasks = {int(t["id"]): t for t in _read(retail / "tasks.json")}
        self.seed = RetailDB.load(retail / "db.json")
        self.initial = self.seed.model_dump()
        self.validate = RetailDB.model_validate
        self.task = Task.model_validate
        self.environment = get_environment

    @lru_cache(maxsize=1)
    def reference(self, task_id):
        task = self.task(self.tasks[task_id])
        if task.initial_state is not None or not task.evaluation_criteria:
            raise ValueError("Unsupported initial state or missing criteria")
        basis = {b.value for b in task.evaluation_criteria.reward_basis}
        if "DB" not in basis or basis - {"DB", "NL_ASSERTION"}:
            raise ValueError("Unsupported reward basis")
        db = self.seed.model_copy(deep=True)
        env = self.environment(db=db)
        errors = 0
        for action in task.evaluation_criteria.actions or []:
            try:
                env.make_tool_call(tool_name=action.name, requestor=action.requestor, **action.arguments)
            except Exception:
                # Same continue-on-error semantics as τ² EnvironmentEvaluator.
                errors += 1
        return db.model_dump(), env.get_db_hash(), errors

    def prediction(self, path):
        db = self.validate(_read(path))
        return db.model_dump(), db.get_hash()


def _case(directory, task, trial, replay):
    row = dict(task=task, trial=trial, status="missing")
    try:
        result = _read(directory / "result.json")
        row["invalid_run"] = result.get("valid") is not True
        row["reference_error"] = bool(result.get("reference_errors")) or result.get("db_status") == "INVALID_REFERENCE"
        judge = _read(directory / "judge.json")["db"]
        reference, expected_hash, errors = replay.reference(task)
        actual, actual_hash = replay.prediction(directory / "snapshot-after.json")
        equal = expected_hash == actual_hash
        ref_status = "INVALID_REFERENCE" if errors else "OK"
        row["reference_error"] |= bool(errors or judge.get("gold_errors") or judge.get("status") == "INVALID_REFERENCE")
        row["hashes_verified"] = (
            expected_hash == judge.get("gold_hash") and
            actual_hash == judge.get("predicted_hash") == judge.get("snapshot_hash")
        )
        row["score_verified"] = (
            judge.get("db_match") is equal and
            result.get("db_reward") == judge["official_reward"]["reward"] == int(equal)
        )
        row["db_match"] = equal
        consistent = (
            row["hashes_verified"] and row["score_verified"] and
            str(judge.get("task_id")) == str(result.get("task_id")) == str(task) and
            result.get("trial") == trial and
            judge.get("status") == result.get("db_status") == ref_status and
            len(judge.get("gold_errors") or []) == len(result.get("reference_errors") or []) == errors
        )
        if not consistent:
            row["status"] = "audit_mismatch"
        elif row["reference_error"]:
            row["status"] = "reference_error"
        elif row["invalid_run"]:
            row["status"] = "invalid_run"
        else:
            counts = entity_counts(replay.initial, reference, actual)
            if equal != (counts["changed_entities"] == counts["fulfilled"]):
                row["status"] = "audit_mismatch"
            else:
                row.update(status="ok", entities=counts)
    except FileNotFoundError:
        row["status"] = "missing"
    except Exception:
        # Pydantic and τ² exceptions can contain raw inputs. Never serialize them.
        row["status"] = "replay_error"
    return row


def summarize(rows):
    statuses = Counter(row["status"] for row in rows)
    counts = Counter()
    for row in rows:
        if row["status"] == "ok":
            counts.update({k: row["entities"][k] for k in PARTS})
    entities = _totals(counts)
    def rate(n):
        return round(entities["fulfilled"] / n, 6) if n else None
    entities.update(fulfilled_per_changed=rate(entities["changed_entities"]),
                    fulfilled_per_target=rate(entities["target_entities"]))
    checked = [row for row in rows if row["status"] in ("ok", "reference_error", "invalid_run")]
    return dict(planned=len(rows), statuses={k: statuses[k] for k in STATUSES},
                reference_anomalies=sum(bool(r.get("reference_error")) for r in rows),
                invalid_runs=sum(bool(r.get("invalid_run")) for r in rows),
                hashes_verified=sum(bool(r.get("hashes_verified")) for r in rows),
                scores_verified=sum(bool(r.get("score_verified")) for r in rows),
                db_checked=len(checked), db_matches=sum(r["db_match"] for r in checked),
                db_matches_clean=sum(r["db_match"] for r in checked if r["status"] == "ok"),
                entities=entities, cases=rows)


def batch(directory, replay):
    manifest = _read(directory / "manifest.json")
    ids, trials = manifest["tasks"], manifest["trials"]
    if (not isinstance(ids, list) or not ids or any(type(t) is not int or t < 0 for t in ids)
            or len(set(ids)) != len(ids) or type(trials) is not int or trials < 1):
        raise ValueError("Invalid task or trial list")
    matches = all(manifest["data"].get(k) in values for k, values in replay.fingerprints.items())
    rows = []
    for task in ids:
        for trial in range(1, trials + 1):
            if not matches:
                rows.append(dict(task=task, trial=trial, status="data_mismatch"))
            else:
                rows.append(_case(directory / str(task) / f"trial-{trial}", task, trial, replay))
    return dict(data_verified=matches, **summarize(rows))


def _worker():
    # Keep τ², its global logging and its optional dependencies out of the caller.
    job = json.load(sys.stdin)
    tau, runs = Path(job["tau"]), Path(job["runs"])
    site = tau / ".venv" / "Lib" / "site-packages"
    if not site.is_dir():
        site = tau / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    sys.path[:0] = [str(tau / "src"), str(site)]
    os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True", TAU2_DATA_DIR=str(tau / "data"),
                      USE_LANGFUSE="false", LLM_CACHE_ENABLED="false", PYTHON_DOTENV_DISABLED="1")

    def offline(event, args):
        if event.startswith("socket.") and event != "socket.__new__":
            raise PermissionError("No network")
        if event == "open":
            if (str(args[0]).lower().endswith((".env", ".pem", ".key", ".dpapi"))
                    or any(c in (args[1] or "") for c in "wax+")):
                raise PermissionError("Read-only worker")

    sys.addaudithook(offline)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        import dotenv
        dotenv.load_dotenv = lambda *a, **k: False
        dotenv.find_dotenv = lambda *a, **k: ""
        replay = Replay(tau)
        batches = {b: batch(runs / b, replay) for b in job["batches"]}
    print(json.dumps(batches, allow_nan=False))


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线复核 τ² Retail 整库及实体终态，输出脱敏 JSON")
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--tau", type=Path, required=True)
    parser.add_argument("--batches", nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    runs, tau, out = args.runs.resolve(), args.tau.resolve(), args.out.resolve()
    if len(set(args.batches)) != len(args.batches) or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", b) for b in args.batches):
        parser.error("Expected distinct batch names")
    if any(not (runs / b / "manifest.json").is_file() for b in args.batches):
        parser.error("Missing batch manifest")
    if out.suffix.lower() != ".json" or tau in out.parents or any(
            (runs / b).resolve() in out.parents for b in args.batches):
        parser.error("Write a .json file outside the source batches and τ² tree")
    job = dict(runs=str(runs), tau=str(tau), batches=args.batches)
    child = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve()), "--worker"],
        input=json.dumps(job), text=True, encoding="utf8", capture_output=True,
        env={k: os.environ[k] for k in ("SystemRoot", "WINDIR", "TEMP", "TMP", "PATH", "LANG") if k in os.environ},
    )
    if child.returncode:
        parser.error("Offline replay failed. Check the τ² source, Python dependencies and manifests.")
    batches = json.loads(child.stdout)
    report = dict(
        version=1, batches=batches,
        notes=[
            "每题每试次按用户、订单、产品主键分别计数。只比较双方相对种子库存在终态变化的实体并集。",
            "changed_entities = fulfilled + missed + wrong_fields + off_target。wrong 为字段不匹配和目标外变更之和。",
            "target_entities 仅含参考变更。零分母比率为 null，不统计未变实体或单笔操作次数。",
            "整库核对包含参考异常和无效会话，实体统计仅使用状态为 ok 的试次。此诊断不替代 τ² 成功率。",
        ],
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                   encoding="utf8", newline="\n")
    for name, item in batches.items():
        print(name, "checked/planned", item["db_checked"], "/", item["planned"],
              "reference_errors", item["reference_anomalies"], "entities", item["entities"])
    return int(any(item["planned"] != item["db_checked"] for item in batches.values()))


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        _worker()
    else:
        raise SystemExit(main())
