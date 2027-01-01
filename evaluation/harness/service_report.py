"""Offline, allowlisted τ² service report for two independent before/after comparisons.

python -m evaluation.harness.service_report --runs ../CartPact-Runs --out reports/archive/service-report.html
Reads completed or partial glm_batch directories without loading any application configuration.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
from html import escape
import json
import math
from pathlib import Path
import re


ENDINGS = {
    "STOP": "用户结束", "USER_STOP": "用户结束", "TRANSFER": "转人工", "OUT_OF_SCOPE": "超出范围",
    "CYCLE": "对话重复中止", "MANUAL": "手工中止", "TOO_MANY_ERRORS": "错误超限", "MAX_STEPS": "步数超限",
    "BUDGET_STOP": "预算停止", "INPUT_LIMIT": "输入超限", "BRIDGE_ERROR": "桥接异常", "RUN_ERROR": "运行异常",
    "DIALOGUE_LIMIT": "对话轮数达上限",
    "USER_ERROR": "模拟用户异常", "AGENT_ERROR": "客服异常", "UNKNOWN": "其他中止", "MALFORMED": "结果异常",
    "MISSING": "缺测", "PARTIAL": "已有事件，等待结果",
}
ERRORS = {"skill": "Skill", "single_tool": "单工具限制", "other": "其他"}
TOOLS = {
    "find_user_id_by_name_zip": "姓名邮编核验", "find_user_id_by_email": "邮箱核验",
    "get_order_details": "查订单", "get_user_details": "查账户", "get_item_details": "查规格",
    "get_product_details": "查商品", "load_skill": "读规则", "transfer_to_human_agents": "转人工",
    "return_delivered_order_items": "退货", "exchange_delivered_order_items": "换货",
    "cancel_pending_order": "取消", "modify_pending_order_payment": "改付款",
    "modify_pending_order_address": "改收货地址", "modify_pending_order_items": "改商品",
    "modify_user_address": "改默认地址", "list_all_product_types": "查品类", "calculate": "计算",
}
STAGES = {"intent": "意图", "plan": "计划", "roles": "角色", "agent": "客服", "confirm": "确认",
          "composer": "合成", "user": "模拟用户", "judge": "评委", "compact": "压缩", "other": "其他"}
CONFIG = {"model": "模型", "profile": "评测配置", "parallel": "并发", "trials": "试次",
          "guided_tools": "工具指导", "service_v2": "服务改造开关", "dialogue_limit": "对话轮次上限",
          "token_cap": "总额度（token）", "data": "数据",
          "adapter": "模型适配器", "runner": "会话运行器", "transport": "调用组件",
          "source": "源码", "plan": "计划题号"}
METRICS = ("requests", "service_requests", "tokens", "input_tokens", "output_tokens", "cny", "service_cny")
SCORES = {"pass": "通过", "fail": "未过", "na": "免评", "unknown": "—"}


def file_at(root, *parts):
    p = root
    for part in parts:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,100}", part):
            raise ValueError("Expected a single run name or result component")
        p /= part
        if p.is_symlink() or not p.resolve().is_relative_to(root.resolve()):
            raise ValueError("Result path escapes selected run")
    return p


def read(path):
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (ValueError, OSError):
        return {}


def obj(x):
    return x if isinstance(x, dict) else {}


def integer(x):
    return x if type(x) is int and x >= 0 else None


def money(x):
    return x if type(x) in (int, float) and math.isfinite(x) and x >= 0 else None


def fingerprint(x):
    if x is None:
        return None
    raw = json.dumps(x, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:12]


def label(raw, pattern):
    if not raw:
        return None
    return raw if isinstance(raw, str) and re.fullmatch(pattern, raw) else "已隐藏·" + fingerprint(raw)


def config(m, tasks):
    transport = obj(m.get("transport"))
    flag = str(m.get("guided_tools", "")).lower()
    return dict(model=label(m.get("model"), r"glm-\d+(?:\.\d+)?(?:-(?:flashx?|airx?|plus|light|turbo|\d{6}))*"),
                profile=label(m.get("profile"), r"(?:plan|check|legacy|skill|ctx|facts|service)-(?:single|multi)(?:-routed)?"),
                parallel=integer(m.get("parallel")), trials=integer(m.get("trials")),
                guided_tools={"1": "开", "0": "关", "true": "开", "false": "关"}.get(flag),
                service_v2={"1": "开", "0": "关"}.get(str(m.get("service_v2"))),
                dialogue_limit=integer(m.get("dialogue_limit")),
                token_cap=integer(m.get("token_cap")), data=fingerprint(m.get("data")),
                source=fingerprint(m.get("source")), transport=fingerprint(m.get("transport")),
                adapter=fingerprint(transport.get("glm_chat.py")), runner=fingerprint(transport.get("glm_case.py")),
                plan=fingerprint(sorted(tasks)) if tasks else None)


def error_kind(t):
    if not (t.get("success") is False or t.get("result_success") is False):
        return None
    result = obj(t.get("result"))
    msg = (str(t.get("error") or "") + " " + str(result.get("error") or "")).lower()
    if "one tool" in msg or "最多执行一个工具" in msg or t.get("blocked_by") in ("single_tool", "one_tool"):
        return "single_tool"
    if "skill" in msg or t.get("tool_name") == "load_skill" or t.get("blocked_by") == "skill_gate":
        return "skill"
    return "other"


def events(path):
    """Export only turn indices, allowlisted tool names and coarse failure categories."""
    turns, malformed = [], 0
    if path.is_file():
        with path.open(encoding="utf-8-sig", errors="replace") as source:
            for line in source:
                if not line.strip():
                    continue
                try:
                    event = obj(json.loads(line))
                except ValueError:
                    malformed += 1
                    continue
                if event.get("type", "turn") != "turn":
                    continue
                traces = event.get("tool_traces", [])
                if not isinstance(traces, list):
                    malformed += 1
                    continue
                tools = []
                for trace in traces:
                    if not isinstance(trace, dict):
                        malformed += 1
                        continue
                    tool = str(trace.get("tool_name"))
                    tools.append({"tool": tool if tool in TOOLS else "other", "error": error_kind(trace)})
                turns.append({"turn": integer(event.get("turn")) or len(turns)+1, "tools": tools})
    return turns, malformed


def sum_known(values, *, require_all=False):
    values = list(values)
    if require_all and None in values:
        return None
    known = [v for v in values if v is not None]
    return round(sum(known), 10) if known else None


def usage(raw):
    cost = obj(raw.get("cost"))
    stages = obj(cost.get("stages"))
    ledger = list((obj(cost.get("models")) or stages).values())

    def collect(key):
        return sum_known((integer(obj(v).get(key)) for v in ledger), require_all=True)

    stage_counts = Counter()
    for name, detail in stages.items():
        value = integer(obj(detail).get("requests"))
        if value is not None:
            stage_counts[name if name in STAGES else "other"] += value
    service = [v for k, v in stages.items() if k not in ("user", "judge")]
    inputs, outputs = collect("input_tokens"), collect("output_tokens")
    return dict(requests=collect("requests"), input_tokens=inputs, output_tokens=outputs,
                tokens=sum_known([inputs, outputs], require_all=True), cny=money(cost.get("total_cny")),
                service_requests=sum_known((integer(obj(v).get("requests")) for v in service), require_all=True),
                service_cny=money(cost.get("system_cny")), stages=dict(stage_counts))


def grade(raw, name):
    if name == "nl" and raw.get("nl_status") == "NOT_APPLICABLE":
        return "na"
    value = raw.get(name + "_reward")
    return {0: "fail", 1: "pass"}.get(value, "unknown") if type(value) in (int, float) else "unknown"


def slot(folder, task, trial):
    result = read(file_at(folder, "result.json"))
    manual = read(file_at(folder, "manual-stop.json"))
    timeline, damaged = events(file_at(folder, "events.jsonl"))
    pending = result is None and manual is None
    malformed = result is not None and (
        str(result.get("task_id")) != str(task) or integer(result.get("trial")) != trial
        or type(result.get("valid")) is not bool or type(result.get("success")) is not bool)
    raw = {} if malformed else result or {}
    end = str(raw.get("termination", ""))
    detail = str(raw.get("termination_detail") or "")
    reason = str(obj(manual).get("reason", ""))
    if reason in ("simulator_cycle", "dialogue_cycle") or (end == "BRIDGE_ERROR" and "simulator_cycle" in detail):
        stop = "CYCLE"
    elif manual is not None:
        stop = "MANUAL"
    elif end == "BRIDGE_ERROR" and detail.startswith("dialogue_limit:"):
        stop = "DIALOGUE_LIMIT"
    elif pending:
        stop = "PARTIAL" if timeline else "MISSING"
    elif malformed:
        stop = "MALFORMED"
    elif end == "USER_STOP":
        stop = detail if detail in ("STOP", "TRANSFER", "OUT_OF_SCOPE") else "USER_STOP"
    else:
        stop = end if end in ENDINGS and end not in ("STOP", "TRANSFER", "OUT_OF_SCOPE") else "UNKNOWN"
    valid = raw.get("valid") is True
    aborted = not pending and (manual is not None or end != "USER_STOP") and not malformed
    db, nl = grade(raw, "db"), grade(raw, "nl")
    passed = valid and not aborted and raw.get("success") is True and db == "pass" and nl in ("pass", "na")
    errors = Counter(t["error"] for turn in timeline for t in turn["tools"] if t["error"])
    recorded = integer(raw.get("tool_errors"))
    gap = recorded is not None and recorded != sum(errors.values())
    return dict(task=task, trial=trial, valid=valid, success=passed, aborted=aborted, pending=pending, stop=stop,
                db=db, nl=nl, reference_error=bool(raw.get("reference_errors")) or raw.get("db_status") == "INVALID_REFERENCE",
                turns=integer(raw.get("turns")) if "turns" in raw else (len(timeline) or None),
                recorded_errors=recorded, errors={k: errors[k] for k in ERRORS}, error_gap=gap,
                timeline=timeline, damaged_events=damaged, usage=usage(raw))


def count(rows, key):
    return sum(bool(r[key]) for r in rows)


def summarize(rows):
    valid = [r for r in rows if r["valid"]]
    ok, pending = count(rows, "success"), count(rows, "pending")
    def grades(records, key):
        c = Counter(r[key] for r in records)
        return {k: c[k] for k in SCORES}

    stats = dict(planned=len(rows), valid=len(valid), success=ok, valid_failed=len(valid)-ok,
                 failed=len(rows)-ok-pending, invalid=len(rows)-len(valid)-pending, pending=pending,
                 aborted=count(rows, "aborted"), reference_errors=count(rows, "reference_error"),
                 terminations=dict(Counter(r["stop"] for r in rows)),
                 db=grades(rows, "db"), nl=grades(rows, "nl"), valid_db=grades(valid, "db"), valid_nl=grades(valid, "nl"),
                 errors={k: sum(r["errors"][k] for r in rows) for k in ERRORS},
                 recorded_errors=sum_known(r["recorded_errors"] for r in rows),
                 error_gaps=count(rows, "error_gap"), damaged_events=sum(r["damaged_events"] for r in rows),
                 turns=sum_known(r["turns"] for r in rows))
    stats["usage"] = {key: sum_known(r["usage"][key] for r in rows) for key in METRICS}
    stats["coverage"] = {key: sum(r["usage"][key] is not None for r in rows) for key in METRICS}
    return stats


def arm(runs, name):
    folder = file_at(runs, name)
    manifest = read(file_at(folder, "manifest.json"))
    if manifest is None:
        return dict(config=config({}, []), cases=[], summary=summarize([]), missing_manifest=True)
    tasks, trials = manifest.get("tasks"), integer(manifest.get("trials"))
    if not (isinstance(tasks, list) and tasks and trials and all(re.fullmatch(r"\d{1,4}", str(x)) for x in tasks)):
        raise ValueError("Invalid task list or trial count")
    tasks = [int(t) for t in tasks]
    if len(tasks) != len(set(tasks)):
        raise ValueError("Duplicate task IDs in manifest")
    rows = [slot(file_at(folder, str(task), f"trial-{trial}"), task, trial)
            for task in sorted(tasks) for trial in range(1, trials+1)]
    return dict(config=config(manifest, tasks), cases=rows, summary=summarize(rows), missing_manifest=False)


CHANGES = {"gain": "转为成功", "loss": "转为失败", "both_pass": "均成功", "both_fail": "均失败", "unknown": "未配齐"}


def compare(runs, before, after):
    a, b = arm(runs, before), arm(runs, after)
    left, right = ({(r["task"], r["trial"]): r for r in side["cases"]} for side in (a, b))
    pairs = []
    for key in sorted(left.keys() | right.keys()):
        x, y = left.get(key), right.get(key)
        if not x or not y or x["pending"] or y["pending"]:
            verdict = "unknown"
        else:
            verdict = {(True, True): "both_pass", (False, False): "both_fail",
                       (False, True): "gain", (True, False): "loss"}[x["success"], y["success"]]
        pairs.append(dict(task=key[0], trial=key[1], change=verdict,
                          jointly_valid=bool(x and y and x["valid"] and y["valid"])))
    changes = Counter(p["change"] for p in pairs)
    valid = Counter(p["change"] for p in pairs if p["jointly_valid"])
    return dict(before=a, after=b, pairs=pairs, changes={k: changes[k] for k in CHANGES},
                valid_changes={k: valid[k] for k in CHANGES},
                differences=[k for k in CONFIG if a["config"][k] != b["config"][k]])


def build_report(runs, before, after, fresh_before, fresh_after):
    runs = Path(runs).resolve()
    if not runs.is_dir():
        raise ValueError("Runs folder does not exist")
    return {"schema": 1, "dev": compare(runs, before, after), "fresh": compare(runs, fresh_before, fresh_after)}


DASH = "—"


def fmt(n, cost=False):
    if n is None:
        return DASH
    return f"¥{n:,.5f}" if cost else f"{n:,}"


def ratio(n, d):
    return f"{n}/{d} · {n/d:.1%}" if d else DASH


def pct(n, d):
    return f"{n/d:.1%}" if d else DASH


def table(head, rows):
    return ('<div class="scroll"><table><thead><tr>' + ''.join(f'<th>{x}</th>' for x in head) +
            '</tr></thead><tbody>' + ''.join('<tr>' + ''.join(f'<td>{x}</td>' for x in row) +
                                         '</tr>' for row in rows) + '</tbody></table></div>')


def badge(text, style=""):
    return f'<span class="badge {style}">{text}</span>'


def state(row):
    if not row or row["pending"]:
        return badge("待结果" if row and row["stop"] == "PARTIAL" else "缺测")
    if row["aborted"]:
        return badge("中止 · 失败", "warn")
    if row["success"]:
        return badge("成功", "good")
    return badge("失败" if row["valid"] else "无效 · 失败", "bad")


def metric(label, value):
    return f'<span>{label}<b>{value}</b></span>'


def card(name, s):
    n, passed = s["planned"], s["success"]
    widths = [100 * v/n if n else 0 for v in (passed, s["failed"]-s["aborted"], s["aborted"])]
    bar = "".join(f'<i style="width:{width:.5f}%"></i>' for width in widths)
    subtitle = f'成功 {passed} / 计划 {n}' if n else '暂无计划清单'
    metrics = "".join([metric("有效分母通过率", ratio(passed, s["valid"])), metric("失败（含中止）", s["failed"]),
                       metric("其中中止", s["aborted"]), metric("待结果", s["pending"])])
    return f"""<article class="card"><div class="split"><h3>{name}</h3><span>{subtitle}</span></div>
        <strong>{pct(passed,n)}</strong><div class="bar">{bar}</div><div class="metrics">{metrics}</div></article>"""


def result_cell(r):
    if not r:
        return DASH
    return (f'<span>{state(r)}<small>DB {SCORES[r["db"]]} · NL {SCORES[r["nl"]]}</small></span>')


def slot_html(row, label):
    if not row:
        return f'<div class="side">{label}没有此计划槽位</div>'
    usage = row["usage"]
    fields = [("轮次", fmt(row["turns"])), ("客服请求", fmt(usage["service_requests"])),
              ("全部请求", fmt(usage["requests"])), ("估算费用", fmt(usage["cny"], True)),
              ("输入 token", fmt(usage["input_tokens"])), ("输出 token", fmt(usage["output_tokens"])),
              ("Skill 错误", row["errors"]["skill"]), ("单工具限制", row["errors"]["single_tool"]),
              ("其他错误", row["errors"]["other"]), ("结果记录总错误", fmt(row["recorded_errors"]))]
    grid = "".join(metric(k, v) for k, v in fields)
    stages = " · ".join(f"{STAGES[k]} {v}" for k, v in usage["stages"].items()) or DASH
    notices = []
    if row["reference_error"]:
        notices.append("参考动作异常")
    if row["error_gap"] or row["damaged_events"] or (row["turns"] or 0) != len(row["timeline"]):
        notices.append("事件与结果记录不齐")
    if not row["valid"] and not row["pending"]:
        notices.append("原评测标记无效")
    turns = []
    for turn in row["timeline"]:
        steps = [badge(TOOLS.get(t["tool"], "其他工具") + (f' × {ERRORS[t["error"]]}' if t["error"] else ""),
                       "bad" if t["error"] else "") for t in turn["tools"]]
        turns.append(f'<li><b>T{turn["turn"]}</b><div>{" → ".join(steps) or "无工具"}</div></li>')
    return f"""<div class="side"><div class="split"><b>{label} · {ENDINGS[row["stop"]]}</b>{state(row)}</div>
        {" ".join(badge(x,"warn") for x in notices)}
        <div class="metrics">{grid}</div><p>阶段请求　{stages}</p>
        <ol>{"".join(turns) or "<li>暂无逐轮工具记录</li>"}</ol></div>"""


def pair_html(group):
    lookup = [{(r["task"], r["trial"]): r for r in side["cases"]} for side in (group["before"], group["after"])]
    output = []
    for pair in group["pairs"]:
        key = (pair["task"], pair["trial"])
        left, right = [d.get(key) for d in lookup]
        rows = [r for r in (left, right) if r]
        flags = [pair["change"]]
        for flag in ("reference_error", "aborted", "pending"):
            if any(r[flag] for r in rows):
                flags.append(flag)
        flags += [k for k in ERRORS if any(r["errors"][k] for r in rows)]
        change = pair["change"]
        style = {"gain": "good", "loss": "bad"}.get(change, "")
        note = badge("参考异常", "warn") if "reference_error" in flags else ""
        used = " → ".join(fmt(r["usage"]["requests"]) if r else DASH for r in (left, right))
        output.append(f"""<details class="pair" data-flags="{' '.join(flags)}" data-id="{key[0]}">
          <summary class="line"><span><b>#{key[0]}</b> · {key[1]} {note}</span>{result_cell(left)}{result_cell(right)}
          <span>{used}</span><span>{badge(CHANGES[change],style)}</span></summary>
          <div class="dual">{slot_html(left,"对照")}{slot_html(right,"候选")}</div></details>""")
    options = {"all": "全部", **CHANGES, "aborted": "中止", "reference_error": "参考异常", **ERRORS}
    menu = "".join(f'<option value="{k}">{v}</option>' for k, v in options.items())
    return f"""<article class="filter"><div class="split"><h3>逐题记录</h3>
        <div><input type="search" aria-label="题号" placeholder="查题号" size="9">
        <select aria-label="筛选结果">{menu}</select> <output></output></div></div>
        <p>点击题号查看阶段请求与逐轮工具顺序。带 × 的工具请求被拦截或执行失败。</p>
        <div class="line heading"><span>题号 · 试次</span><span>对照</span><span>候选</span>
        <span>全部请求</span><span>转化</span></div>{"".join(output)}</article>"""


def comparison_html(group, anchor, title, intro):
    names = ("对照", "候选")
    sides = [group["before"], group["after"]]
    stats = [s["summary"] for s in sides]
    cards = "".join(card(name, s) for name, s in zip(names, stats))
    changes, valid = group["changes"], group["valid_changes"]
    paired = table(["配对范围", "转为成功", "转为失败", "均成功", "均失败", "未配齐"],
                   [["全部计划", *[changes[k] for k in CHANGES]],
                    ["共同有效", *[valid[k] for k in CHANGES if k != "unknown"], DASH]])
    grade_rows, costs, tools, stops = [], [], [], []
    for label, s in zip(names, stats):
        for scope, prefix, n in (("计划", "", s["planned"]), ("有效", "valid_", s["valid"])):
            db, nl = s[prefix+"db"], s[prefix+"nl"]
            grade_rows.append([label+" · "+scope, n, ratio(db["pass"], n), db["unknown"],
                               ratio(nl["pass"], nl["pass"]+nl["fail"]), nl["na"], nl["unknown"]])
        u = s["usage"]
        costs.append([label, f'{s["coverage"]["cny"]}/{s["planned"]}', fmt(u["service_requests"]),
                      fmt(u["requests"]), fmt(u["tokens"]), fmt(u["service_cny"],True), fmt(u["cny"],True)])
        tools.append([label, *(s["errors"][k] for k in ERRORS), sum(s["errors"].values()),
                      fmt(s["recorded_errors"]), s["error_gaps"]])
        reason = " · ".join(f"{ENDINGS[k]} {v}" for k, v in s["terminations"].items()) or DASH
        stops.append([label, s["valid"], s["valid_failed"], s["invalid"], s["aborted"], s["reference_errors"],
                      f'<span class="reasons">{reason}</span>'])
    def config_value(side, key):
        val = side["config"][key]
        return escape(str(val)) if val is not None else "未记录"
    config_rows = [[CONFIG[k], *(config_value(side, k) for side in sides),
                    badge("不同", "warn") if k in group["differences"] else DASH] for k in CONFIG]
    differences = "、".join(CONFIG[k] for k in group["differences"])
    config_note = ("已记录的差异包括" + differences + "。") if differences else "未检测到已记录配置的差异。"
    if any(side["missing_manifest"] for side in sides):
        config_note = "至少一组缺少运行清单，不能完整配对。"
    return f"""<section id="{anchor}"><h2>{title}</h2><p>{intro}</p>
      <div class="dual">{cards}</div><div class="legend"><span>成功</span><span>其他失败</span>
      <span>中止</span><span>待结果</span></div>
      <article><h3>按题号与试次配对</h3>{paired}
      <p>中止计入失败。计划尚未配齐的题目不参与转化统计。共同有效行只保留原始判分均有效的题目。</p>
      <details class="settings"><summary>查看模型与配置　{config_note}</summary>
      {table(["参数","对照","候选","比较"],config_rows)}
      <p>数据与代码只展示清单的短指纹。未记录的字段不代表相同。模型、运行器、并发或判题方式变化会影响归因。</p></details></article>
      <article><h3>业务库与回答质量</h3>
      {table(["范围","数量","DB 通过 / 分母","DB 未评分","NL 通过 / 已评","NL 免评","NL 未评分"],grade_rows)}
      <p>DB 核对业务库状态。NL 要求所有适用的自然语言断言均通过。免评不计入 NL 已评分母。</p>
      <h4>判分有效性与终止原因</h4>
      {table(["版本","有效","有效失败","无效","中止","参考异常","结束原因"],stops)}
      <p>有效性沿用原始记录。中止和参考异常会与其他列重叠。转人工与超出范围按模拟器结束标记展示。</p></article>
      <article><h3>请求与费用</h3>
      {table(["版本","费用记录 / 计划","客服请求","全部请求","总 token","客服费用","全部费用"],costs)}
      <p>客服口径排除模拟用户和评委。仅累计已记录数值，未完成的任务也可能消耗额度。为避免把中止误读为节省，不计算降本百分比。</p>
      <h4>工具错误归类</h4>
      {table(["版本","Skill","单工具限制","其他","事件合计","结果记录","不一致题次"], tools)}
      <p>Skill 含加载失败和规则未加载。单工具限制指同一轮模型输出的额外工具调用被拦截。事件不完整时以两侧计数差异提示。</p></article>
      {pair_html(group)}</section>"""


CSS = """
:root{--ink:#142c36;--muted:#54707a;--line:#d9e5e7;--green:#007760;--wash:#f2f6f6;--gold:#cc842b}
*{box-sizing:border-box}body{margin:0;font:15px/1.7 "Segoe UI","Microsoft YaHei","PingFang SC",sans-serif;
color:var(--ink);background:var(--wash);font-variant-numeric:tabular-nums}
.wrap,main{max-width:1150px;margin:auto;padding:0 30px}
header{background:#123642;color:#fff;padding:38px 0 30px}
header b{letter-spacing:.1em;color:#83e6ca;font-size:14px}
header p{color:#d8e9ed;max-width:740px}
nav{position:sticky;z-index:1;top:0;background:white;border-bottom:1px solid var(--line)}
nav .wrap{display:flex;gap:32px;overflow:auto}a{font-weight:600;color:var(--ink);
white-space:nowrap;padding:14px 0;text-decoration:none;border-bottom:3px solid transparent}
a:hover,a:focus{border-color:var(--green);color:var(--green)}
section{scroll-margin-top:80px;margin:32px 0 44px}
h1,h2,h3,h4,p{margin:0}h1{font-size:clamp(26px,4vw,38px);margin:9px 0}h2{font-size:24px}
h3{font-size:18px}h4{font-size:16px;margin-top:23px}p{color:var(--muted);font-size:14px;margin-top:9px}
article{background:white;border:1px solid var(--line);padding:22px 24px;margin-top:16px;
border-radius:16px;box-shadow:0 3px 12px #12364208}
.dual{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px}
.split,.legend{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.split>span,.legend,.metrics{font-size:13px;color:var(--muted)}
.card strong{font:600 34px/1.8 "Segoe UI",sans-serif}
.bar{height:9px;display:flex;border-radius:8px;overflow:hidden;background:#d9e3e7}
.legend{justify-content:center;gap:24px;margin-top:12px}
.legend span:before{content:'';display:inline-block;width:10px;height:10px;margin-right:6px;
border-radius:3px;background:#d9e3e7}
.bar i:first-child,.legend span:first-child:before{background:var(--green)}
.bar i:nth-child(2),.legend span:nth-child(2):before{background:#658093}
.bar i:nth-child(3),.legend span:nth-child(3):before{background:var(--gold)}
.metrics{display:grid;grid-template-columns:1.6fr 1.1fr 1fr 1fr;gap:10px;margin-top:16px}
.metrics b{display:block;color:var(--ink);font-size:15px}
.scroll{overflow:auto;margin-top:13px}table{border-collapse:collapse;text-align:right;width:100%;white-space:nowrap}
td,th{border-bottom:1px solid var(--line);padding:10px 12px}th,.heading{font-size:13px;
color:var(--muted);background:var(--wash)}td:first-child,th:first-child{text-align:left}
tr:last-child td{border:0}tr:hover,summary:hover{background:#f1fbf9}.reasons{white-space:normal;display:block;
min-width:160px;font-size:13px}
.badge{display:inline-block;color:#4a646e;background:#e6edf0;font-size:13px;padding:2px 8px;border-radius:6px;font-weight:600}
.good{color:#00634e;background:#def5eb}.bad{color:#a33127;background:#feeae5}.warn{color:#805008;background:#fff1d8}
summary{list-style:none;cursor:pointer}summary::-webkit-details-marker{display:none}
summary:before{content:'＋';margin-right:6px;font-weight:bold;color:var(--green)}
details[open]>summary:before{content:'−'}.settings{border-top:1px solid var(--line);padding-top:12px;margin-top:18px}
.settings summary{color:var(--green);font-size:14px}.line{display:grid;align-items:center;
grid-template-columns:16px 1.05fr 1.4fr 1.4fr 1fr .85fr;gap:8px;padding:12px 8px}
.heading{margin-top:14px}.heading:before{content:''}.pair{border-bottom:1px solid var(--line)}
.pair:last-child{border:none}small{display:block;font-size:12px;color:var(--muted)}
input,select{color:var(--ink);font:inherit;font-size:14px;border:1px solid #cbdadd;
border-radius:7px;padding:7px;background:white}output{color:var(--muted);font-size:13px;margin-left:6px}
.side{background:var(--wash);padding:16px;border-radius:12px;margin-bottom:16px}
.side .metrics{grid-template-columns:repeat(2,minmax(0,1fr))}.side .metrics span{display:flex;justify-content:space-between;
flex-wrap:wrap;border-bottom:1px solid var(--line);padding-bottom:6px}.side p{font-size:13px}
ol{list-style:none;padding:0}li{display:flex;gap:14px;font-size:13px;padding:8px 0;border-bottom:1px solid var(--line)}
li b{min-width:27px;color:var(--green)}li .badge{margin:2px 0}
[hidden]{display:none!important}
@media(max-width:800px){.wrap,main{padding:0 15px}header{padding:24px 0}
.dual{grid-template-columns:1fr;gap:0}article{padding:15px}.metrics{grid-template-columns:1.4fr 1fr 1fr 1fr}
.line{grid-template-columns:12px .9fr 1fr 1fr;gap:5px;padding:12px 2px}.line>span:nth-last-child(-n+2){display:none}
small{font-size:11px}.legend{gap:12px}td,th{padding:9px}.card strong{font-size:28px}}
@media print{nav,.filter .split>div{display:none}header{background:white;color:var(--ink)}header p,header b{color:var(--ink)}
table{font-size:11px}td,th{padding:4px}.card{break-inside:avoid}}
"""
SCRIPT = """
for (const box of document.querySelectorAll('.filter')) {
  const menu = box.querySelector('select'), search = box.querySelector('input');
  const pairs = [...box.querySelectorAll('.pair')];
  function refresh() {
    let n = 0;
    const term = search.value.trim().replace(/^#/, '');
    for (const pair of pairs) {
      const selected = menu.value === 'all' || pair.dataset.flags.split(' ').includes(menu.value);
      pair.hidden = !selected || !pair.dataset.id.includes(term);
      if (!pair.hidden) n++;
    }
    box.querySelector('output').textContent = n + ' / ' + pairs.length;
  }
  menu.addEventListener('change', refresh);
  search.addEventListener('input', refresh);
  refresh();
}
"""


def render(report):
    dev = comparison_html(report["dev"], "dev", "开发题对照", "用于定位故障与检查修复，单独统计开发阶段见过的任务。")
    fresh = (comparison_html(report["fresh"], "fresh", "新题对照", "按指定新题清单单独比较。请根据任务使用记录判断独立性。")
             if "fresh" in report else "")
    fresh_link = '<a href="#fresh">新题对照</a>' if fresh else ""
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
    <title>CartPact · 服务任务对照</title><style>{CSS}</style></head>
    <body><header><div class="wrap"><b>CartPact　 /　 τ² RETAIL</b><h1>客服任务完成率与失败分析</h1>
    <p>主指标按全部计划计算。对话中止算失败，原始评测的有效性另列。展开逐题记录，可查看工具错误发生在哪一轮。</p>
    </div></header><nav><div class="wrap"><a href="#dev">开发题对照</a>{fresh_link}
    <a href="#guide">统计规则</a></div></nav><main>{dev}{fresh}
    <section id="guide"><h2>统计规则与使用边界</h2><article>
    <h3>计划分母与中止</h3>
    <p>一个题号的一次试验占一个计划槽位。成功要求原评测有效、模拟器结束会话、业务库与全部适用的语言断言通过。
    计划成功率保留中止、无效及未完成槽位。中止归入失败，仍在运行或缺少结果的槽位标为待结果。
    有效分母只使用原评测有效记录。参考动作报错单列，不额外删除。</p>
    <h4>对照边界</h4>
    <p>配对统计只比较同题同试次。一次试验的差异不能证明统计显著性。重复对话中止可能与客服、模拟用户或交互过程有关。
    费用来自会话结果，未与供应商账单核对。</p>
    <h4>数据隔离</h4>
    <p>报告在本地生成，不请求外部资源。HTML 与配套 JSON 只保留题号、结构化指标、工具分类和必要配置摘要。
    用户与模型原文、真实订单号、工具参数、错误原文及身份字段均不导出。数据指纹用于检查版本一致性，不能证明评测题从未参与调试。</p>
    </article></section></main><script>{SCRIPT}</script></body></html>"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--before", default="service-base")
    parser.add_argument("--after", default="service-candidate")
    parser.add_argument("--fresh-before", default="unseen-base")
    parser.add_argument("--fresh-after", default="unseen-candidate")
    parser.add_argument("--dev-only", action="store_true")
    opts = parser.parse_args(argv)
    if opts.out.suffix.lower() != ".html":
        parser.error("--out expects an .html path")
    report = (dict(schema=1, dev=compare(opts.runs.resolve(), opts.before, opts.after)) if opts.dev_only
              else build_report(opts.runs, opts.before, opts.after, opts.fresh_before, opts.fresh_after))
    html = "\n".join(line.rstrip() for line in render(report).split("\n"))
    summary = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    opts.out.parent.mkdir(parents=True, exist_ok=True)
    opts.out.write_text(html, encoding="utf-8", newline="\n")
    opts.out.with_suffix(".json").write_text(summary + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
