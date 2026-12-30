"""Offline comparison of full61, full76 and complete V8 Retail runs."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
from unittest.mock import patch

from . import plan_audit, v7_compare, v8_focus
from .plan_audit import require
from .plan_challenge import read


FOCUS = "plan-v8-focus.json"
OUTPUT = "plan-v8-full.json"
CURRENT = "plan-v8-outcomes.json"


def _read_audits(reports, batches):
    required = {v7_compare.HISTORY: ["full61"], v7_compare.CURRENT: ["full76"]}
    if batches:
        required[CURRENT] = batches
    audits, hashes = {}, {}
    for filename, names in required.items():
        path = reports / filename
        source = read(path)
        require(source["version"] == 1 and set(names) <= source["batches"].keys(), "Incomplete outcome audit")
        audits.update({name: source["batches"][name] for name in names})
        hashes[filename] = sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    return audits, hashes


def _verify(roots, batches, audits, data):
    """Extend the V7 flag allowlist only for this offline audit invocation."""
    for name, root in roots.items():
        manifest = plan_audit._manifest(root, name)
        require(manifest.get("v8", "0") == ("1" if name in batches else "0"), "V8 flag mismatch")
    # Reuse the unchanged full V7 checks, including manifest compatibility,
    # plan_audit.analyze, event/SQLite joins, canonical action matches and totals.
    with patch.dict(v7_compare.EXPECTED, dict.fromkeys(batches, "111")):
        result = v7_compare._compare(roots, audits, data)
    return result


def compare(history, v7, data, reports, *, runs=None, batches=()):
    batches = tuple(batches)
    require(len(set(batches)) == len(batches) and all(re.fullmatch(r"full8[0-9]+", b) for b in batches),
            "Expected distinct V8 batch names")
    require(not batches or runs is not None, "Missing V8 run root")
    roots = {"full61": history, "full76": v7, **dict.fromkeys(batches, runs)}
    audits, hashes = _read_audits(reports, batches)
    result = _verify(roots, batches, audits, data)
    focus = v8_focus.cohort(result, reports, v7, data)
    if not batches:
        diagnostic = v8_focus.report(focus)
        diagnostic["audits"] = hashes
        return diagnostic
    for name in roots:
        result["builds"][name]["v8"] = "1" if name in batches else "0"
    for case in result["cases"]:
        case["focus"] = case["task"] in focus
    for key, selected in (("focus", True), ("nonfocus", False)):
        cases = [row for row in result["cases"] if row["focus"] == selected]
        result["groups"][key] = v7_compare._block(cases, roots)
    result["focus_ids"] = sorted(focus)
    result["audits"] = hashes
    result["notes"].append("focus 按 full76 已绑定参考账户且无预览固定选取，nonfocus 为其余题。"
                           "这两个子集仅供诊断，和按参考写入笔数的分组重叠。")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("history", "v7", "data", "reports"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--runs", type=Path)
    parser.add_argument("--out", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--batches", nargs="+", help="V8 batches in comparison order, default full80")
    mode.add_argument("--diagnose-only", action="store_true", help="Verify the baselines and diagnose the frozen subset")
    args = parser.parse_args(argv)
    batches = () if args.diagnose_only else args.batches or ["full80"]
    if batches and args.runs is None:
        parser.error("--runs is required to audit V8 batches")
    paths = {k: v.resolve() for k, v in vars(args).items() if isinstance(v, Path) and k != "out"}
    out = (args.out or args.reports / (FOCUS if args.diagnose_only else OUTPUT)).resolve()
    if out.suffix.lower() != ".json" or out.exists() or any(
            out.is_relative_to(root) for k, root in paths.items() if k != "reports"):
        parser.error("Choose a new JSON path outside the run and data directories")
    try:
        result = compare(**paths, batches=batches)
        payload = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
        with out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(payload)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, sqlite3.Error):
        parser.error("Missing or incompatible manifest, audit, ledger or focus evidence")
    print("checked", len(result["cases"]), sha256(payload.encode("utf8")).hexdigest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
