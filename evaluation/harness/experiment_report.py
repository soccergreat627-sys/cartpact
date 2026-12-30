"""Generate a standalone, redacted Chinese OrderWeave experiment report with the standard library.

python experiment_report.py --runs ../OrderWeave-Runs --out reports/OrderWeave.html
Only named result files are read. No credentials, raw messages, tool arguments or model output are exported.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from html import escape
import json
import math
from pathlib import Path
import re


GROUPS = {"short": "短消息", "long": "长消息", "direct": "直接同意", "conditional": "附条件",
          "revision": "改口", "decline": "拒绝", "partial": "部分批准", "follow_up": "附问",
          "tail": "末尾限制", "clarification": "澄清"}
TOOLS = {
    "find_user_id_by_email": "邮箱核验", "find_user_id_by_name_zip": "姓名邮编核验",
    "get_user_details": "查账户", "get_order_details": "查订单", "load_skill": "读规则",
    "get_item_details": "查商品规格", "get_product_details": "查商品", "list_all_product_types": "查品类",
    "modify_pending_order_address": "改收货地址", "modify_pending_order_payment": "改付款",
    "modify_pending_order_items": "改商品", "modify_user_address": "改默认地址",
    "return_delivered_order_items": "退货", "exchange_delivered_order_items": "换货",
    "cancel_pending_order": "取消订单", "transfer_to_human_agents": "转人工", "calculate": "计算",
}
ROLES = {"billing": "账单", "technical": "技术", "general": "通用", "escalation": "转接", "retail": "零售"}
STAGES = {"user": "模拟用户", "judge": "评委", "roles": "角色", "agent": "客服", "plan": "计划",
          "intent": "意图", "confirm": "确认", "composer": "合成", "compact": "压缩"}
STOPS = {"USER_STOP": "用户模拟器停止", "TOO_MANY_ERRORS": "错误次数超限", "TOO_MANY_STEPS": "步数超限",
         "MAX_STEPS": "步数超限", "USER_ERROR": "模拟用户异常", "BRIDGE_ERROR": "桥接异常",
         "RUN_ERROR": "执行异常", "AGENT_ERROR": "客服异常", "BUDGET_STOP": "预算停止", "INPUT_LIMIT": "输入超限"}
LABELS = {"pass": "通过", "fail": "失败", "invalid": "无效", "missing": "缺测"}
DASH = "—"


def num(value):
    return value if type(value) in (float, int) and math.isfinite(value) and value >= 0 else None


def integer(value):
    return value if type(value) is int and value >= 0 else None


def fmt(value, money=False):
    if value is None:
        return DASH
    return f"¥{value:,.5f}" if money else f"{value:,}"


def pct(n, d):
    return f"{100*n/d:.1f}%" if d else DASH


def tag(text, kind=""):
    return f'<span class="tag {kind}">{text}</span>'


def status(code):
    return tag(LABELS[code], code)


def datafile(parent, *parts):
    """Do not follow symlinked files or directories outside the requested result subtree."""
    p = parent.joinpath(*parts)
    if not p.resolve().is_relative_to(parent.resolve()):
        raise ValueError("Result path escapes the selected directory")
    return p


def read(path):
    if not path.is_file():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, UnicodeError, ValueError):
        return {}


def root_for(runs, name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", name):
        raise ValueError("Expected a single experiment directory name")
    return datafile(runs, name)


def picker(options):
    return ('<label>筛选结果 <select aria-label="筛选本组结果">' +
            ''.join(f'<option value="{key}">{text}</option>' for key, text in options) +
            '</select></label><output aria-live="polite"></output>')


def table(headers, rows):
    return ('<div class="scroll"><table><thead><tr>' + ''.join(f'<th>{s}</th>' for s in headers) +
            '</tr></thead><tbody>' + ''.join(rows) + '</tbody></table></div>')


def tr(cells, flags=""):
    return f'<tr data-flags="{flags}">' + ''.join(f'<td>{s}</td>' for s in cells) + '</tr>'


@dataclass
class Authorization:
    path: Path
    count: int
    fresh: bool = False
    transfer: bool = False
    final: bool = False

    def __post_init__(self):
        self.items = {}
        self.totals = Counter()
        self.notice = ""
        for i in range(1, self.count + 1):
            key = f"T{i:02d}" if self.transfer else (
                f"G{i:02d}" if self.fresh else (f"H{i:02d}" if self.count == 24 else str(i)))
            if self.final:
                key = f"F{i:02d}"
            obj = read(datafile(self.path, key + ".json"))
            if obj is None:
                continue
            expected, actual = obj.get("expected"), obj.get("actual")
            if (str(obj.get("id")) != key or any(not isinstance(v, list)
                    or not all(a in ("A", "B") for a in v) or len(set(v)) != len(v) for v in (expected, actual))):
                self.totals["invalid"] += 1
                self.items[key] = None
                continue
            wanted, done = set(expected), set(actual)
            group = GROUPS.get(str(obj.get("group")), "其他")
            self.items[key] = (group, wanted, done)
            self.totals.update(cases=1, exact=int(wanted == done), extra=len(done-wanted), missed=len(wanted-done))
        summary = read(datafile(self.path, "summary.json"))
        fields = ("cases", "exact", "extra", "missed")
        if summary is not None:
            if (not all(integer(summary.get(k)) is not None for k in fields)
                    or not 0 <= summary["exact"] <= summary["cases"] <= self.count):
                self.notice = "汇总字段异常"
            elif not self.items and not self.fresh:
                self.totals.update({k: summary[k] for k in fields})
                self.notice = "仅有汇总"
            elif any(summary[k] != self.totals[k] for k in fields):
                self.notice = "汇总与逐题不符，采用逐题值"

    def row(self, name):
        t = self.totals
        n, exact = t["cases"], t["exact"]
        width = round(100 * exact / n, 3) if n else 0
        progress = (f'<div class="rate"><span>{pct(exact,n)}</span>'
                    f'<i><b style="width:{width}%"></b></i></div>')
        note = f'<small>{self.notice}</small>' if self.notice else ""
        return tr([f"<strong>{name}</strong>{note}", f"{exact}/{n}" if n else DASH, progress,
                   tag(t["extra"], "fail" if t["extra"] else "pass") if n else DASH,
                   tag(t["missed"], "invalid" if t["missed"] else "pass") if n else DASH,
                   t["invalid"], self.count - n - t["invalid"]])


def aliases(values):
    return " + ".join(sorted(values)) or "均不办"


def auth_section(runs, independent=False):
    if independent:
        title, target, n = "首次独立授权集", "首次对照与后续回归", 24
        prefix, versions = "audit", {3}
    else:
        title, target, n = "授权开发集", "开发回归", 40
        prefix, versions = "auth", {1, 2, 3}
    for child in runs.glob(f"{prefix}-v[0-9]*"):
        match = re.fullmatch(rf"{prefix}-v([1-9][0-9]*)", child.name)
        if match and int(match[1]) >= 4 and child.is_dir():
            versions.add(int(match[1]))
    names = {"原版": f"{prefix}-control"}
    for v in sorted(versions):
        names[f"V{v}" + (" · 回归" if v >= 4 else "")] = f"{prefix}-v{v}"
    arms = {label: Authorization(root_for(runs, path), n) for label, path in names.items()}
    rows = [arm.row(label) for label, arm in arms.items()]
    comparison = table(["版本", "精确匹配", "正确率", "多办笔数", "漏办笔数", "无效", "缺测"], rows)
    details = []
    for i in range(1, n+1):
        key = f"H{i:02d}" if independent else str(i)
        known = [a.items[key] for a in arms.values() if a.items.get(key)]
        group, gold = known[0][:2] if known else (DASH, set())
        same = all(v[1] == gold for v in known)
        flags, cells = ["all"], [key, group, (aliases(gold) if same else "标注不一致") if known else DASH]
        for arm in arms.values():
            row = arm.items.get(key)
            if not row:
                cells.append(status("invalid" if key in arm.items else "missing"))
                flags.append("unavailable")
                continue
            _, wanted, done = row
            flags.extend(k for k, condition in (("extra", done-wanted), ("missed", wanted-done)) if condition)
            cells.append(tag(aliases(done), "pass" if wanted == done else "fail"))
        details.append(tr(cells, " ".join(flags)))
    options = [("all", "全部"), ("extra", "任一版多办"), ("missed", "任一版漏办"), ("unavailable", "无效或缺测")]
    first = ""
    if independent:
        baseline, v3 = arms["原版"].totals, arms["V3"].totals
        first = '<div class="first">首次独立对照只比较原版与 V3。'
        if baseline["cases"] == v3["cases"] == n:
            first += (f'精确匹配 <b>{baseline["exact"]}/{n} → {v3["exact"]}/{n}</b>'
                      f'，多办 <b>{baseline["extra"]} → {v3["extra"]} 笔</b>'
                      f'，漏办 <b>{baseline["missed"]} → {v3["missed"]} 笔</b>。')
        first += '</div>'
    regression = "V4 及后续版本为看到新样本失败后再修，再测同题。" if max(versions) >= 4 else ""
    return f"""<article><div class="heading"><h3>{title}</h3><span>{target} · {n} 例</span></div>
        {first}{comparison}
        <p class="note">{regression}</p>
        <details class="audit"><summary>核对每题预期与实际集合</summary><div class="filterbox">
        <div class="filters">{picker(options)}</div>
        {table(["编号", "组别", "预期", *names], details)}</div></details></article>"""


def sha_value(value):
    return value.lower() if isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{64}", value) else None


def fresh_section(runs):
    """Never combine first-use observations with subsequent regression on the earlier 24 cases."""
    arms = {"control": "原版", "lab": "冻结候选"}
    batches, manifests, problems = {}, {}, []
    for trial in range(1, 4):
        for arm in arms:
            folder = root_for(runs, f"fresh-{arm}-{trial}")
            batch = batches[arm, trial] = Authorization(folder, 24, fresh=True)
            manifest = read(datafile(folder, "manifest.json"))
            if manifest is None:
                if batch.items:
                    problems.append("有结果缺少清单")
                continue
            manifests[arm, trial] = manifest
            if manifest.get("case_count") != 24:
                problems.append("清单题数异常")
            if batch.notice:
                problems.append("汇总与逐题记录未对齐")
    for key, label in (("case_sha256", "输入"), ("adapter_sha256", "适配器"),
                       ("seed_sha256", "种子库"), ("runner_sha256", "运行器")):
        hashes = {sha_value(m.get(key)) for m in manifests.values()}
        if None in hashes or len(hashes) > 1:
            problems.append(f"{label}指纹缺失或不一致")
    for key, label in (("model", "模型"), ("parallel", "并发数")):
        values = [m.get(key) for m in manifests.values()]
        if values and (None in values or any(v != values[0] for v in values)):
            problems.append(f"{label}配置不一致")
    for arm, label in arms.items():
        sources = [m.get("source") for (name, _), m in manifests.items() if name == arm]
        if sources and (not all(sources) or any(s != sources[0] for s in sources)):
            problems.append(f"{label}跨轮源码指纹缺失或不一致")

    detail_rows, all_three, completed = [], Counter(), Counter()
    common = aligned = 0
    for index in range(1, 25):
        cid = f"G{index:02d}"
        labels = [batch.items[cid][1] for batch in batches.values() if batch.items.get(cid)]
        same = all(x == labels[0] for x in labels)
        if not same:
            problems.append(f"{cid} 预期集合不一致")
        common += int(same and len(labels) == 6)
        aligned += int(same and len(labels) >= 2)
        expected = (aliases(labels[0]) if same else "标注冲突") if labels else DASH
        cells, flags = [cid, expected], ["all"]
        for arm in arms:
            results = []
            for trial in range(1, 4):
                items = batches[arm, trial].items
                item = items.get(cid)
                if not item:
                    flags.append("unavailable")
                    cells.append(status("invalid" if cid in items else "missing"))
                    continue
                _, wanted, done = item
                correct = wanted == done
                results.append(correct)
                cells.append(tag(aliases(done), "pass" if correct else "fail"))
                flags += [flag for flag, delta in (("extra", done-wanted), ("missed", wanted-done)) if delta]
            if len(results) == 3 and same:
                completed[arm] += 1
                all_three[arm] += int(all(results))
                cells.append(tag("是" if all(results) else "否", "pass" if all(results) else "fail"))
            else:
                cells.append(DASH)
        detail_rows.append(tr(cells, " ".join(flags)))

    summaries = [batch.row(f"第 {trial} 轮 · {arms[arm]}") for (arm, trial), batch in batches.items()]
    scores = table(["轮次与版本", "精确匹配 / 有效", "正确率", "多办笔数", "漏办笔数", "无效", "缺测"], summaries)
    options = [("all", "全部"), ("extra", "任一轮多办"), ("missed", "任一轮漏办"), ("unavailable", "无效或缺测")]
    check = f"已取得 {len(manifests)}/6 份清单。"
    if problems:
        check += "、".join(dict.fromkeys(problems)) + "。暂停汇总跨轮结果，逐次结果仅供核查。"
        stability = tag("待校验", "invalid")
    else:
        if len(manifests) >= 2:
            check += "现有批次输入、适配器、种子库和运行器指纹一致。"
        check += f"已有 {aligned} 题可核对预期集合，其中 {common}/24 题六份结果齐全且预期一致。"
        stability = "".join(
            f'<span>{label} <b>{all_three[arm]}/{completed[arm]}</b></span>' if completed[arm] else
            f'<span>{label} · 等待三轮记录</span>' for arm, label in arms.items())
    headers = ["编号", "预期", "原版 1", "原版 2", "原版 3", "均正确", "候选 1", "候选 2", "候选 3", "均正确"]
    return f"""<article id="fresh"><div class="heading"><h3>最终盲测 · 逆序展示两笔操作</h3>
      <span>24 道新题 · 每版各 3 轮</span></div>
      <p>冻结候选后，两版使用同一套新表达，预览顺序与此前不同。这里与前面的迭代和同题回归分开统计。
      每版共计划 72 次运行，独立问题仍为 24 道。</p>
      <div class="first">三次均完全匹配 / 已齐三次的题数<div class="paired">{stability}</div></div>
      <p class="note">{check}</p>{scores}
      <details class="audit"><summary>核对 24 题的六次匿名执行结果</summary><div class="filterbox">
      <div class="filters">{picker(options)}</div>
      <p class="note">每列给出实际办理集合。每个版本三轮均与预期一致才记为“是”，记录不全时显示 —。</p>
      {table(headers,detail_rows)}</div></details></article>"""


def variant_section(runs):
    records = [read(datafile(runs, f"variant-{arm}.json")) for arm in ("control", "lab")]
    if not any(records):
        return ""
    rows = []
    for label, data in zip(("原版", "候选"), records):
        data = data or {}
        conflicts = data.get("current_line_conflicts") or {}
        declined = amount(data.get("failure_codes"), "INSUFFICIENT_GIFT_CARD_BALANCE")
        counts = [amount(data, "orders_in_seed"), amount(data, "pending_multi_item_orders"),
                  amount(data, "applied_orders"), declined, amount(data, "changed_lines"),
                  amount(conflicts, "orders"), amount(conflicts, "rows")]
        rows.append(tr([label, *(fmt(n) for n in counts)]))
    heading = ["版本", "种子订单", "待处理多件单", "改款完成", "余额不足拒绝", "改款行数", "错配订单", "错配行数"]
    hashes = [sha_value((d or {}).get("seed_sha256")) for d in records]
    def coverage(d):
        return tuple(amount(d, k) for k in ("orders_in_seed", "pending_multi_item_orders", "applied_orders",
                                            "expected_declines", "changed_lines"))
    note = "数据缺失，或种子库与覆盖范围未对齐。暂不比较两版错配行数。"
    if (hashes[0] and hashes[0] == hashes[1] and None not in coverage(records[0])
            and coverage(records[0]) == coverage(records[1])):
        before, after = (amount(d.get("current_line_conflicts"), "rows") for d in records)
        if before is not None and after is not None:
            note = f"两版种子库指纹和覆盖数量一致。商品行错配 <b>{fmt(before)} → {fmt(after)}</b>。"
    return f"""<section id="variants"><div class="heading"><h2>多件订单改款核验</h2>
      <span>业务层离线对照 · 不调用模型</span></div><article>
      <p>遍历种子库中所有待处理的多件订单。每一行从同一商品中选取首个可售且不同的规格，逐行核对商品编号、价格与规格。</p>
      <div class="first">{note}</div>{table(heading, rows)}
      <p class="note">同一行即使多个字段有误也只计一次。错配行数只反映记录对应关系，不能推算实际错扣笔数或金额。余额不足按预期拒绝，不计入已改款行数。</p>
      </article></section>"""


def event_sequence(path):
    if not path.is_file():
        return []
    runs = []
    try:
        with path.open(encoding="utf-8-sig") as f:
            for line in f:
                if not line.strip():
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(e, dict) or e.get("type", "turn") != "turn":
                    continue
                traces = e.get("tool_traces")
                if not isinstance(traces, list):
                    traces = [{"tool_name": t} for t in e.get("tools_used") or []]
                tools = []
                for t in traces:
                    if not isinstance(t, dict):
                        continue
                    name = str(t.get("tool_name"))
                    result = t.get("result")
                    failed = t.get("success") is False or t.get("result_success") is False
                    suffix = ""
                    if failed:
                        suffix = " ×"
                    elif isinstance(result, dict):
                        suffix = {"pending_confirmation": " · 预览", "executed": " · 已执行"}.get(
                            str(result.get("action_status")), "")
                    label = TOOLS.get(name, "其他工具")
                    tooltip = name if name in TOOLS else "未收录工具"
                    tools.append(f'<span class="tool{" bad" if failed else ""}" title="{tooltip}">{label}{suffix}</span>')
                turn = integer(e.get("turn"))
                role = ROLES.get(str(e.get("primary_agent")), DASH)
                calls = integer((e.get("workflow") or {}).get("model_calls")) if isinstance(e.get("workflow"), dict) else None
                runs.append(f'<li><b>T{turn or len(runs)+1}</b><div><small>{role} · 工作流模型调用 {fmt(calls)}</small>'
                            + ('<span class="arrow"> → </span>'.join(tools) or '未调用工具') + '</div></li>')
    except (OSError, UnicodeError):
        return []
    return runs


def planned(root):
    manifest = read(datafile(root, "manifest.json")) or {}
    tasks, trials = manifest.get("tasks"), integer(manifest.get("trials"))
    if isinstance(tasks, list) and trials:
        return {(int(task), trial) for task in tasks if re.fullmatch(r"[0-9]{1,4}", str(task))
                for trial in range(1, trials+1)}
    slots = set()
    if root.is_dir():
        for folder in root.iterdir():
            if re.fullmatch("[0-9]{1,4}", folder.name) and datafile(root, folder.name).is_dir():
                for sub in folder.iterdir():
                    match = re.fullmatch(r"trial-([1-9][0-9]*)", sub.name)
                    if match:
                        slots.add((int(folder.name), int(match[1])))
    return slots


def amount(obj, key, valid=integer):
    return valid(obj.get(key)) if isinstance(obj, dict) else None


def total(values):
    values = list(values)
    return sum(values) if values and None not in values else None


def test_result(raw, key):
    if key == "nl" and raw.get("nl_status") == "NOT_APPLICABLE":
        return "免评"
    score = num(raw.get(key + "_reward"))
    if score is None:
        return DASH
    return {1: "通过", 0: "未过"}.get(score, str(round(score, 2)))


def case(root, key):
    task, trial = key
    folder = datafile(root, str(task), f"trial-{trial}")
    raw = read(datafile(folder, "result.json"))
    manual = read(datafile(folder, "manual-stop.json")) or {}
    manual_cycle = manual.get("reason") in ("simulator_cycle", "dialogue_cycle")
    event_path = datafile(folder, "events.jsonl")
    if raw is None:
        if manual_cycle:
            return dict(state="invalid", cycle=True, path=event_path, turns=amount(manual, "turns"))
        return dict(state="missing", path=event_path)
    if (str(raw.get("task_id")) != str(task) or raw.get("trial") != trial
            or type(raw.get("valid")) is not bool or type(raw.get("success")) is not bool):
        return dict(state="invalid", path=event_path)
    state = ("pass" if raw["success"] else "fail") if raw["valid"] else "invalid"
    termination = str(raw.get("termination"))
    detail = str(raw.get("termination_detail") or "")
    cycle = manual_cycle or (termination == "BRIDGE_ERROR" and "simulator_cycle" in detail)
    stop = STOPS.get(termination, "其他结束状态")
    if cycle:
        stop = "对话重复中止 · " + ("人工停止" if manual_cycle else "自动停止")
    elif termination == "USER_STOP":
        stop = {"TRANSFER": "模拟用户转人工", "OUT_OF_SCOPE": "模拟用户判定超出范围"}.get(detail, stop)
    cost = raw.get("cost") if isinstance(raw.get("cost"), dict) else {}
    stages = cost.get("stages") or {}
    models = cost.get("models") or {}
    accounting = list((models or stages).values())
    inputs = total(amount(v, "input_tokens") for v in accounting)
    outputs = total(amount(v, "output_tokens") for v in accounting)
    system = total(amount(v, "requests") for k, v in stages.items() if k not in {"user", "judge"})
    calls = total(amount(v, "requests") for v in accounting)
    stage_counts = [(STAGES.get(k, "其他"), amount(v, "requests")) for k, v in stages.items()]
    return dict(state=state, path=event_path, db=test_result(raw, "db"), nl=test_result(raw, "nl"),
                ref=bool(raw.get("reference_errors")) or raw.get("db_status") == "INVALID_REFERENCE",
                turns=amount(raw, "turns"), errors=amount(raw, "tool_errors"), system=system, calls=calls,
                inputs=inputs, outputs=outputs, tokens=total([inputs, outputs]), cny=amount(cost, "total_cny", num),
                stages=stage_counts, stop=stop, cycle=cycle)


def stats_row(name, rows):
    counts = Counter(c["state"] for c in rows)
    ok, failed = counts["pass"], counts["fail"]
    valid = ok + failed
    cycles = sum(bool(r.get("cycle")) for r in rows)
    refs = sum(bool(r.get("ref")) for r in rows)
    overall = f"<strong>{ok}/{len(rows)} · {pct(ok, len(rows))}</strong>" if rows else DASH
    return tr([f"<strong>{name}</strong>", overall, f"{ok}/{valid} · {pct(ok, valid)}" if valid else DASH,
               failed, counts["invalid"], cycles, counts["missing"], refs])


def usage_row(name, rows):
    available = [r for r in rows if r.get("cny") is not None]
    metrics = [fmt(total(c[k] for c in available), money=k == "cny") for k in ("system", "calls", "tokens", "cny")]
    return tr([f"<strong>{name}</strong>", f"{len(available)}/{len(rows)}", *metrics])


def comparison_note(roots):
    records = [read(datafile(root, "manifest.json")) or {} for root in roots]
    if not all(records):
        return "运行清单未齐，暂不能确认两组配置是否一致。"
    differences = []
    a, b = [integer(m.get("parallel")) for m in records]
    if a and b and a != b:
        differences.append(f"并发数不同（{a} 与 {b}）")
    for key, label in (("glm_chat.py", "模型适配器"), ("glm_case.py", "会话运行器")):
        left, right = [(m.get("transport") or {}).get(key) for m in records]
        if left and right and left != right:
            differences.append(f"{label}版本不同")
    if any(records[0].get(k) != records[1].get(k) for k in ("data", "model", "profile")):
        differences.append("数据、模型或评测配置存在差异")
    return ("对照与候选" + "，".join(differences) + "。") if differences else ""


def case_panel(row, label):
    top = f'<div class="heading"><b>{label}</b>{status(row["state"])}</div>'
    if "db" not in row:
        if row.get("cycle"):
            sequence = "".join(event_sequence(row["path"]))
            return (f'<div class="panel">{top}<p>对话重复中止 · 人工停止，共记录 {fmt(row["turns"])} 轮。'
                    f'缺少最终判分与费用记录。</p><ol>{sequence}</ol></div>')
        return f'<div class="panel">{top}<p>尚无可用结果。</p></div>'
    events = event_sequence(row["path"])
    stages = " · ".join(f"{name} {fmt(n)}" for name, n in row["stages"]) or DASH
    fields = [("DB 判分", row["db"]), ("NL 判分", row["nl"]), ("轮次", fmt(row["turns"])),
              ("工具错误", fmt(row["errors"])), ("客服请求", fmt(row["system"])), ("全部请求", fmt(row["calls"])),
              ("输入 token", fmt(row["inputs"])), ("输出 token", fmt(row["outputs"])),
              ("总 token", fmt(row["tokens"])), ("估算费用", fmt(row["cny"], True))]
    grid = "".join(f'<div><dt>{k}</dt><dd>{v}</dd></div>' for k, v in fields)
    note = tag("参考轨迹异常", "invalid") if row["ref"] else ""
    gap = f'<small>已记录 {len(events)} 轮，事件日志不完整。</small>' if len(events) != row["turns"] else ""
    return f"""<div class="panel">{top}<div class="end">{row["stop"]} {note}</div>
      <dl>{grid}</dl><p class="stages">{stages}</p><h4>逐轮工具顺序</h4>{gap}
      <ol>{"".join(events) or "<li>暂无事件记录</li>"}</ol></div>"""


def pair_detail(key, before, after, labels):
    task, trial = key
    flags = ["all", before["state"], after["state"]]
    if before.get("errors") or after.get("errors"):
        flags.append("errors")
    if before.get("ref") or after.get("ref"):
        flags.append("reference")
    if before.get("cycle") or after.get("cycle"):
        flags.append("cycle")
    transition = (before["state"], after["state"])
    if transition == ("pass", "fail"):
        flags.append("loss")
    elif transition == ("fail", "pass"):
        flags.append("gain")

    def side(r):
        db = r.get("db", DASH)
        nl = r.get("nl", DASH)
        badge = tag("对话重复中止", "invalid") if r.get("cycle") else status(r["state"])
        return f'<span class="side">{badge}<small>DB {db} · NL {nl}</small></span>'

    def change(k, money=False):
        return f'<span>{fmt(before.get(k),money)} → {fmt(after.get(k),money)}</span>'

    note = ' <em>参考异常</em>' if "reference" in flags else ""
    return f"""<details class="pair" data-flags="{' '.join(flags)}"><summary class="line">
        <b>#{task} <small>第 {trial} 次</small>{note}</b>{side(before)}{side(after)}
        {change("calls")}{change("errors")}{change("cny",True)}</summary>
        <div class="panels">{case_panel(before,labels[0])}{case_panel(after,labels[1])}</div></details>"""


def experiment(runs, before, after, section, title, text):
    roots = [root_for(runs, v) for v in (before, after)]
    plans = [planned(root) for root in roots]
    slots = sorted(plans[0] | plans[1])
    heading = f'<div class="heading"><h2>{title}</h2><span>{len(slots)} 个计划槽位</span></div>'
    if not slots:
        return f'<section id="{section}">{heading}<p class="empty">暂缺任务清单及配对结果。</p></section>'
    labels = ["对照", "候选"]
    pairs = [(key, case(roots[0], key), case(roots[1], key)) for key in slots]
    counts = Counter((a["state"], b["state"]) for _, a, b in pairs)
    joint = sum(n for (a, b), n in counts.items() if {a, b} <= {"pass", "fail"})
    gain, loss = counts["fail", "pass"], counts["pass", "fail"]
    rows = [[p[i+1] for p in pairs if p[0] in plans[i]] for i in range(2)]
    summary = table(["版本", "成功 / 全部计划", "成功 / 有效", "有效失败", "无效", "重复中止", "缺测", "参考异常"],
                    [stats_row(label, run) for label, run in zip(labels, rows)])
    usage = table(["版本", "有费用记录 / 计划", "客服请求", "全部请求", "总 token", "估算费用"],
                  [usage_row(label, run) for label, run in zip(labels, rows)])
    note = comparison_note(roots)
    if plans[0] != plans[1]:
        note += "两组计划槽位不一致，仅同题同试次可以配对。"
    options = [("all", "全部"), ("gain", "由失败转通过"), ("loss", "由通过转失败"), ("pass", "任一版通过"),
               ("fail", "任一版失败"), ("invalid", "无效"), ("missing", "缺测"), ("errors", "工具错误"),
               ("cycle", "对话重复中止"), ("reference", "参考异常")]
    results = "".join(pair_detail(key, a, b, labels) for key, a, b in pairs)
    caption = f'对照 {escape(before)}　→　候选 {escape(after)}'
    return f"""<section id="{section}">{heading}<p>{text}</p>
        <article><div class="heading"><h3>运行概览</h3><small>{caption}</small></div>{summary}
        <p class="note">重复中止属于无效记录，参考异常单独标记，两项均不重复计入计划数。缺测时仅展示当前已确认的成功数。</p>
        <div class="paired">共同有效 <b>{joint}/{len(slots)}</b>
        {tag(f"失败转通过 {gain}", "pass")}{tag(f"通过转失败 {loss}", "fail")}
        <span>未形成有效配对 {len(slots)-joint}</span></div>
        <h4>已记录资源用量</h4>{usage}
        <p class="note">{note}中止、缺测和任务完成情况都会影响请求数及费用。账本合计差额不能单独证明改造降低了成本。</p></article>
        <article class="filterbox"><div class="heading"><h3>逐题对照</h3>
        <div class="filters">{picker(options)}</div></div>
        <p class="note">点击题号展开两份记录。箭头从对照指向候选，× 表示工具返回错误。</p>
        <div class="line guide"><span>任务 / 试次</span><span>对照结果</span><span>候选结果</span>
        <span>全部请求</span><span>工具错误</span><span>估算费用</span></div>{results}</article></section>"""


CSS = """
:root{--ink:#172b34;--muted:#546975;--teal:#00665c;--line:#dce5e7;--wash:#f4f7f8;--paper:white}
*{box-sizing:border-box}body{margin:0;background:var(--wash);color:var(--ink);
font:15px/1.65 "Segoe UI","Microsoft YaHei","PingFang SC",sans-serif;font-variant-numeric:tabular-nums}
main,.wrap{max-width:1200px;padding:0 32px;margin:auto}
header{background:#12333e;color:#fff;padding:40px 0 36px}
header p{color:#c2d7dd;max-width:760px;margin-bottom:0}
.brand{display:flex;align-items:center;gap:10px;letter-spacing:.08em;font-size:14px;font-weight:600}
.brand i{display:inline-block;background:#61d6b7;width:17px;height:17px;
transform:rotate(45deg);border-radius:4px;box-shadow:6px -6px 0 -3px #b9f6df}
.brand time{margin-left:auto;font-size:12px;color:#c2d7dd;letter-spacing:0}
h1,h2,h3,h4,p{margin:0}h1{font-size:clamp(26px,4vw,38px);margin:16px 0 6px;letter-spacing:.015em}
nav{position:sticky;top:0;z-index:2;background:#fff;border-bottom:1px solid var(--line)}
nav .wrap{display:flex;gap:32px;overflow:auto}#fresh{scroll-margin-top:80px}a{color:var(--ink);text-decoration:none;white-space:nowrap;
font-weight:600;font-size:14px;padding:15px 0 12px;border-bottom:3px solid transparent}
a:hover,a:focus{color:var(--teal);border-color:var(--teal)}section{scroll-margin-top:80px;margin:34px auto 40px}
h2{font-size:23px}h3{font-size:17px}h4{font-size:14px;margin-top:18px}
p,.note,small,.paired,.heading>span{color:var(--muted)}p{margin:7px 0 16px}
small,.note{font-size:13px}.note{margin:12px 0 3px}article{background:var(--paper);margin:15px 0;
padding:22px 24px;border-radius:16px;border:1px solid var(--line);box-shadow:0 3px 8px #163c4610}
.heading,.filters,.paired{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.heading{justify-content:space-between}.heading>span,.filters,.paired{font-size:13px}
.first{background:#e8f5f2;color:#165d55;padding:12px 16px;border-radius:8px;margin:12px 0}
.paired{padding-top:16px}.paired b{font-size:16px;color:var(--ink)}
.scroll{overflow:auto;margin-top:14px}table{width:100%;border-collapse:collapse;white-space:nowrap;text-align:right}
td,th{padding:12px 14px;border-bottom:1px solid var(--line)}th{background:var(--wash);font-size:13px;
color:var(--muted);font-weight:600}td:first-child,th:first-child{text-align:left}
td small,.side small,.line>b small{display:block}tr:last-child td{border-bottom:0}
tr:hover td,summary:hover{background:#f2faf8}.rate{display:flex;gap:12px;align-items:center;justify-content:end}
.rate i{width:clamp(75px,13vw,170px);height:8px;background:#dfe9e9;border-radius:8px;overflow:hidden}
.rate b{display:block;height:100%;background:#00816e;border-radius:8px}
.tag{display:inline-block;font-weight:600;padding:2px 10px;background:#edf1f2;color:#526472;
font-size:13px;border-radius:7px;white-space:nowrap}.pass{color:#006653;background:#ddf5ed}
.fail,.tool.bad{color:#a42d2d;background:#fbe8e5}.invalid{color:#855006;background:#fff1d3}
summary{cursor:pointer;font-size:14px;font-weight:600;list-style:none}summary::-webkit-details-marker{display:none}
summary:before{content:'＋';color:var(--teal);margin-right:6px}details[open]>summary:before{content:'−'}
.audit{border-top:1px solid var(--line);margin-top:16px;padding-top:12px}.audit summary{color:var(--teal)}
.audit .filters{margin-top:14px}select{color:var(--ink);border:1px solid #ccd9db;border-radius:8px;
background:white;padding:7px;font:inherit}output{color:var(--muted)}.filters label{white-space:nowrap}
.line{display:grid;grid-template-columns:18px 1fr 1.15fr 1.15fr 1fr .9fr 1.45fr;gap:10px;
align-items:center;padding:14px 6px;font-weight:500}.line.guide:before{content:''}
.guide{margin-top:12px;background:var(--wash);color:var(--muted);font-size:12px}
.line>b{font-size:16px}.line small{font-weight:400;font-size:12px}
em{font-size:12px;font-style:normal;color:#8a5307}.pair{border-bottom:1px solid var(--line)}
.pair:last-child{border:0}.panels{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin:0 0 16px}
.panel{padding:20px;background:var(--wash);border-radius:12px}.end{color:var(--muted);font-size:13px}
dl{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 16px;margin:10px 0}
dl div{display:flex;flex-wrap:wrap;justify-content:space-between;padding:7px 0;border-bottom:1px solid var(--line)}
dt,.stages{font-size:13px;color:var(--muted)}dd{margin:0;font-weight:600;font-size:14px}
ol{padding:0;list-style:none;margin:6px 0}li{display:flex;align-items:baseline;gap:14px;padding:10px 0;
border-bottom:1px solid var(--line);font-size:13px}li:last-child{border:0}li>b{min-width:27px;color:var(--teal)}
li small{display:block;margin-bottom:3px}.tool{display:inline-block;padding:2px 6px;background:#e3ecef;
margin:2px 0;border-radius:5px}.arrow{color:#637e86}.empty{padding:24px;background:white;border-radius:12px}
.method p{font-size:14px;margin-bottom:8px}.method b{color:var(--ink)}
[hidden]{display:none!important}
@media(max-width:840px){
main,.wrap{padding:0 16px}header{padding:26px 0}.brand time{font-size:11px}nav .wrap{gap:22px}
article{padding:15px}.panels{grid-template-columns:1fr}.panel{padding:14px}
.line{grid-template-columns:14px 1fr 1fr 1fr;gap:6px}.line>span:nth-last-child(-n+3){display:none}
h2{font-size:20px}.line>b{font-size:14px}.side small{font-size:11px}td,th{padding:9px}
}
@media print{nav,.filters{display:none}header{background:white;color:var(--ink)}header p,.brand time{color:var(--muted)}
article{box-shadow:none}table{font-size:11px}td,th{padding:6px}.panel{break-inside:avoid}}
"""
JS = """
for (const box of document.querySelectorAll(".filterbox")) {
  const select = box.querySelector("select");
  const rows = Array.from(box.querySelectorAll("[data-flags]"));
  const count = box.querySelector("output");
  const apply = () => {
    let shown = 0;
    for (const row of rows) {
      row.hidden = !row.dataset.flags.split(" ").includes(select.value);
      if (!row.hidden) shown++;
    }
    count.textContent = "显示 " + shown + " / " + rows.length;
  };
  select.addEventListener("change", apply);
  apply();
}
"""


def scope_section(runs):
    replay = Authorization(root_for(runs, "scope-v7"), 24, fresh=True)
    before, after = [Authorization(root_for(runs, "transfer-" + arm), 24, transfer=True)
                     for arm in ("control", "v7")]
    if not (replay.items or before.items or after.items):
        return ""
    columns = ["批次", "精确匹配", "正确率", "多办笔数", "漏办笔数", "无效", "缺测"]
    note = ""
    if replay.items:
        note = ('<p>G 组暴露了跨订单误拦和遗漏。按预览绑定商品、金额后，再测同一套题。该结果仅用于回归。</p>'
                + table(columns, [replay.row("G 组 · V7 回归")]))
    if before.items or after.items:
        manifests = [read(datafile(arm.path, "manifest.json")) or {} for arm in (before, after)]
        fields = ("case_sha256", "adapter_sha256", "seed_sha256", "runner_sha256", "model", "parallel")
        same = all(manifests[0].get(k) and manifests[0].get(k) == manifests[1].get(k) for k in fields)
        if not same or any(before.items[k][1] != after.items[k][1] for k in before.items.keys() & after.items.keys()
                           if before.items[k] and after.items[k]):
            note += "<p>两臂输入或预期不一致，暂停展示对照。</p>"
        else:
            rows = []
            for i in range(1, 25):
                key = f"T{i:02d}"
                l, r = before.items.get(key), after.items.get(key)
                example = l or r
                cells = [key, aliases(example[1]) if example else DASH]
                for x in (l, r):
                    cells.append(tag(aliases(x[2]), "pass" if x[1] == x[2] else "fail") if x else DASH)
                rows.append(tr(cells))
            note += ('<p>固定 V7 后，T 组改用另外六位顾客的订单和全新的顾客表达。每位顾客四种授权范围，各跑一次。</p>'
                     + table(columns, [before.row("T 组 · 原版"), after.row("T 组 · V7")])
                     + '<details class="audit"><summary>核对 24 个新问题</summary>'
                     + table(["题号", "预期", "原版", "V7"], rows) + "</details>")
    trials = []
    for v in (8, 9):
        for group, label in (("scope", "G"), ("transfer", "T")):
            arm = Authorization(root_for(runs, f"{group}-v{v}"), 24,
                                fresh=group == "scope", transfer=group == "transfer")
            if arm.items:
                trials.append(arm.row(f"{label} 组 · V{v} 回归"))
    if trials:
        note += ("<p>V8 改为逐单核对原话。V9 仅在商品指代场景使用该路径。以下数据包含已见过的错误案例。</p>"
                 + table(columns, trials))
    return '<article id="transfer"><h3>范围修复与跨客户对照</h3>' + note + '</article>'


def final_section(runs):
    arms = [Authorization(root_for(runs, "final-" + arm), 24, final=True) for arm in ("control", "v9")]
    if not any(a.items for a in arms):
        return ""
    manifests = [read(datafile(a.path, "manifest.json")) or {} for a in arms]
    keys = ("case_sha256", "adapter_sha256", "seed_sha256", "runner_sha256", "model", "parallel")
    match = all(manifests[0].get(k) and manifests[0].get(k) == manifests[1].get(k) for k in keys)
    rows = []
    for i in range(1, 25):
        key = f"F{i:02d}"
        l, r = [a.items.get(key) for a in arms]
        if l and r and l[1] != r[1]:
            match = False
        cells = [key, aliases((l or r)[1]) if l or r else DASH]
        for x in (l, r):
            cells.append(tag(aliases(x[2]), "pass" if x[1] == x[2] else "fail") if x else DASH)
        rows.append(tr(cells))
    if not match:
        return '<article id="final">最终两臂输入或预期不一致，暂停展示对照。</article>'
    columns = ["批次", "精确匹配", "正确率", "多办笔数", "漏办笔数", "无效", "缺测"]
    summaries = [read(datafile(arm.path, "summary.json")) or {} for arm in arms]
    retry = [integer(s.get("reprepared")) for s in summaries]
    note = (f'<p>强制重试时，同轮重新生成待确认操作从 {retry[0]} 笔变为 {retry[1]} 笔。'
            '此项指再次得到预览，不等同于订单被取消。</p>' if None not in retry else "")
    replay = read(datafile(runs, "commit-replay.json")) or {}
    if (replay.get("transfer-v9", {}).get("changed") == {"T18": {"before": ["B"], "after": []}}
            and replay.get("final-v9", {}).get("changed") == {}):
        note += ('<p>后续离线检查复用了 V9 已存判定。事务层增加订单号范围检查后，T18 从取消错单变为暂不执行，'
                 '仍计为失败。F 组结果未变。下表保留原始在线测试结果。</p>')
    return ('<article id="final"><h3>最终盲测 · 未参与调参的 24 个新问题</h3>'
            '<p>固定 V9 后，换一批顾客、订单和表达。每题每版各测一次。下表只衡量多单取消的授权范围。</p>'
            + table(columns, [a.row(label) for a, label in zip(arms, ("F 组 · 原版", "F 组 · V9"))])
            + note + '<details class="audit"><summary>逐题核对最终盲测</summary>'
            + table(["题号", "预期", "原版", "V9"], rows) + "</details></article>")


def render(args):
    runs = args.runs.resolve()
    dev = experiment(runs, args.before, args.after, "dev", "τ² 零售开发集", "用于定位问题与比较修改。开发题不计入留出结果。")
    hold = experiment(runs, args.holdout_before, args.holdout_after, "holdout", "τ² 零售留出集",
                      "单独观察跨客户表现。公开题存在历史暴露风险，留出结果只代表本轮选定的任务。")
    variants = variant_section(runs)
    variant_nav = '<a href="#variants">多件改款</a>' if variants else ""
    date = datetime.now().strftime("%Y-%m-%d %H:%M")
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
    <title>OrderWeave · 零售 Agent 评测报告</title><style>{CSS}</style></head><body>
    <header><div class="wrap"><div class="brand"><i></i> OrderWeave <time>生成于 {date}</time></div>
    <h1>零售 Agent 评测报告</h1>
    <p>用户只批准了一部分操作时，系统会办理哪几笔？面对完整零售任务，客服又能否正确完成操作、回答问题？两组实验分别核对这两件事。</p>
    </div></header>
    <nav><div class="wrap"><a href="#auth">授权边界</a><a href="#final">最终盲测</a><a href="#fresh">三轮新题</a><a href="#transfer">跨客户</a>{variant_nav}
    <a href="#dev">开发集</a><a href="#holdout">留出集</a>
    <a href="#method">指标说明</a></div></nav>
    <main><section id="auth"><div class="heading"><h2>授权边界</h2><span>SQLite 沙箱 · 强制提交测试</span></div>
    <p>向同一用户展示两笔待取消订单，再让下游逐笔尝试提交。对照真实 SQLite 写入流水及订单状态，只有实际办理集合与预期完全一致才算通过。A、B 是两个操作的代号。</p>
    {final_section(runs)}{auth_section(runs)}{auth_section(runs, True)}{fresh_section(runs)}{scope_section(runs)}</section>{variants}{dev}{hold}
    <section id="method"><h2>指标说明</h2><article class="method">
    <p><b>授权正确率</b> 按有效案例计算精确匹配比例。多办与漏办按操作计数，一题可以同时出现两类错误。逐案重算结果与汇总不一致时，以逐案为准。</p>
    <p><b>版本</b> 授权 V3、V6、V9 是确认逻辑的迭代编号。完整对话 dev-v3 和 holdout-v3 采用包含授权 V6 的冻结业务代码，未重跑 V9 完整对话。</p>
    <p><b>任务通过率</b> 采用本次原始评测判定。DB 核对业务库，NL 核对自然语言断言。免评表示任务没有语言断言。参考轨迹异常保留在原分母并单独标注。</p>
    <p><b>覆盖与配对</b> 主指标分母是各组计划的全部任务与试次，包含无效及尚未完成的槽位。另列有效记录中的成功比例。两组按任务号及试次配对，失败属于有效记录。单次观测不能证明统计显著性。</p>
    <p><b>对话重复中止</b> 来自人工停止标记或运行器的重复检测。无法仅凭重复判定是客服还是模拟用户导致。该类记录计入计划总数，独立列示，不能因剔除无效记录而忽略。</p>
    <p><b>资源消耗</b> 客服请求排除模拟用户及评委。全部请求、输入与输出 token、估算费用均包含这两部分，仅累计结果文件中有费用记录的试次。无结果的中断也可能消耗额度，未并入本表。费用以人民币估算，未核对供应商账单。</p>
    <p><b>隐私</b> 此静态报告只保留题号、汇总指标、匿名操作代号与预设工具标签。可以离线筛选并展开明细。</p>
    </article></section></main><script>{JS}</script></body></html>"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--before", default="dev-control")
    parser.add_argument("--after", default="dev-v3")
    parser.add_argument("--holdout-before", default="holdout-control")
    parser.add_argument("--holdout-after", default="holdout-v3")
    args = parser.parse_args()
    if not args.runs.is_dir() or args.out.suffix.lower() not in {".html", ".htm"}:
        parser.error("Supply a runs directory and an HTML output path")
    report = render(args)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8", newline="\n")
    print(f"Report saved to {args.out}")


if __name__ == "__main__":
    main()
