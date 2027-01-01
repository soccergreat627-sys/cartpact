"""Build a standalone Chinese report from plan_audit and retail_outcomes JSON only."""
from __future__ import annotations

import argparse
import hashlib
from collections import Counter
import json
from pathlib import Path

from .plan_audit import mcnemar_exact, paired
from .retail_outcomes import PARTS, summarize
from .service_report import ENDINGS, ERRORS, TOOLS, SCORES

SIDES = ("before", "after")
GROUPS = (("a", "首轮验证", "V3a", 12), ("b", "留出评测", "V3b", 20), ("c", "追加盲评", "V3c", None))
FAILURES = ("中止", "运行无效", "数据库未过", "答复未过", "答复缺分")
AUTH = (
    ("prepared", "准备预览"), ("displayed", "展示预览"), ("writes", "实际写入"),
    ("flagged_writes", "命中任一时序或范围检查"), ("write_before_identity", "绑定身份前写入"),
    ("write_without_preparation", "缺少预览记录"), ("write_without_prior_display", "此前轮次未展示"),
    ("missing_scope", "缺少确认范围"), ("duplicate_write", "重复写入"),
    ("write_after_invalidation", "作废后写入"), ("write_target_mismatch", "写入目标不一致"),
    ("reported_unconfirmed", "评测器报告未确认写入"),
    ("reported_duplicate_operations", "评测器报告重复操作"),
    ("rejected_attempts", "被拒尝试"), ("display_failures", "展示失败轮次"),
)


def check(ok):
    if not ok:
        raise ValueError("配对结果、计划与终态复核不一致")


def integer(value):
    check(type(value) is int and value >= 0)
    return value


def rate(num, den):
    return f"{num/den:.1%}" if den else "—"


def diff(left, right, den):
    return f"{(right-left)*100/den:+.1f} 个百分点" if right != left else "持平"


def failure(d):
    if d["success"]:
        return "通过"
    if d["aborted"]:
        return "中止"
    if not d["valid"]:
        return "运行无效"
    if d["db"] == "fail":
        return "数据库未过"
    return "答复未过" if d["nl"] == "fail" else "答复缺分"


def index(rows):
    out = {}
    for row in rows:
        key = integer(row["task"]), integer(row["trial"])
        check(key[1] > 0 and key not in out)
        out[key] = row
    return out


def validate(pair, audit):
    """Reject stale input pairs. Legacy aggregate-only files never imply a per-trial score."""
    check(pair["version"] == audit["version"] == 1)
    grouped, common = pair["paired"], pair["common_entities"]
    tasks = integer(grouped["tasks"])
    k = integer(grouped["trials_per_task"])
    n = tasks * k
    check(n > 0)
    keys = pair.get("arms")
    batches = audit["batches"]
    if keys:
        check(keys["before"] != keys["after"])
        chosen = [batches[keys[s]] for s in SIDES]
    else:
        check(len(batches) == 2)
        chosen = list(batches.values())
    refs = [index(b["cases"]) for b in chosen]
    check(refs[0].keys() == refs[1].keys() and len(refs[0]) == n)
    ids = sorted({t for t, _ in refs[0]})
    check(len(ids) == tasks and all((t, r) in refs[0] for t in ids for r in range(1, k+1)))
    shared = [key for key in refs[0] if all(db[key]["status"] == "ok" for db in refs)]
    check(len(shared) == common["paired_trials"] and len({t for t, _ in shared}) == common["distinct_tasks"])
    for b in chosen:
        check(b["data_verified"] is True and b["planned"] == b["db_checked"] ==
              b["scores_verified"] == b["hashes_verified"] == n)
    records = index(pair.get("trial_results", []))
    check(not records or records.keys() == refs[0].keys())
    # Some audits deliberately mask run names. Align on verified outcomes only,
    # never on the order of JSON object keys or on the better aggregate score.
    def matches(side, db):
        recalc = summarize([db[j] for j in shared])["entities"]
        return (all(recalc[p] == common[side][p] for p in (*PARTS, "target_entities", "changed_entities"))
                and all(db[j]["db_match"] is (r[side]["db"] == "pass")
                        and db[j]["invalid_run"] is (not r[side]["valid"])
                        and db[j]["reference_error"] is r[side]["reference_error"]
                        for j, r in records.items()))

    candidates = [refs] if keys else [refs, refs[::-1]]
    valid = [order for order in candidates if all(matches(s, db) for s, db in zip(SIDES, order))]
    check(valid)
    refs = valid[0]
    for side, db in zip(SIDES, refs):
        a = pair[side]
        check(integer(a["planned"]) == n == integer(a["success"]) + integer(a["failed"]))
        check(integer(a["valid"]) + integer(a["invalid"]) == n)
        if not records:
            continue
        for j, item in records.items():
            d = item[side]
            check(all(type(d[p]) is bool for p in ("success", "aborted", "valid", "reference_error")))
            check(d["db"] in ("pass", "fail"))
            check(d["success"] == (d["valid"] and not d["aborted"] and
                                   d["db"] == "pass" and d["nl"] in ("pass", "na")))
        for key in ("success", "aborted", "valid", "reference_error"):
            check(sum(x[side][key] for x in records.values()) == a[key + "s" if key == "reference_error" else key])
    if records:
        recomputed = paired(*[{key: r[s] for key, r in records.items()} for s in SIDES])
        check(grouped == recomputed)
    else:
        for name in ("improved", "regressed"):
            check(set(grouped[name]) <= set(ids))
        check(not set(grouped["improved"]).intersection(grouped["regressed"]))
    if len(valid) > 1:
        refs = [{j: None for j in records} for _ in SIDES]
    return ids, records, refs


def table(headers, rows):
    head = "".join(f'<th scope="col">{h}</th>' for h in headers)
    lines = "".join(f'<tr><th scope="row">{label}</th><td>{x}</td><td>{y}</td></tr>'
                    for label, x, y in rows)
    return f'<table><thead><tr>{head}</tr></thead><tbody>{lines}</tbody></table>'


def counts(data, fields, nonzero=False):
    for key, label in fields:
        values = [integer(s.get(key, 0)) for s in data]
        if not nonzero or any(values):
            yield label, *[f"{n:,}" for n in values]


def split(label, x, total, tone):
    return (f'<div class="split"><span>{label}</span><b>{x:,} / {total:,}　{rate(x,total)}</b></div>'
            f'<div class="track"><i class="{tone}" style="width:{100*x/total if total else 0:.4f}%"></i></div>')


def trend(left, right):
    return "gain" if right > left else "loss" if right < left else "same"


def row_detail(d, db, label):
    verdict = failure(d)
    flags = (" · 参考异常" if d["reference_error"] else "") + (" · 无效" if not d["valid"] else "")
    status = f'{ENDINGS.get(d.get("stop"), "其他结束方式")}{flags}'
    if db is None:
        status += " · 批名已隐藏，实体仅展示汇总"
    elif db["status"] == "ok":
        e = db["entities"]
        status += (f' · 目标达成 {integer(e["fulfilled"])}/{integer(e["target_entities"])}'
                   f' · 漏改 {integer(e["missed"])} · 字段不符 {integer(e["wrong_fields"])}'
                   f' · 目标外变更 {integer(e["off_target"])}')
    else:
        status += " · 不参与实体比较"
    tape = []
    for turn in d.get("timeline") or []:
        chips = []
        for tool in turn["tools"]:
            name = TOOLS.get(tool.get("tool"), "其他工具")
            error = ERRORS.get(tool.get("error"), "其他问题") if tool.get("error") else ""
            chips.append(f'<em class="bad">{name} × {error}</em>' if error else f'<em>{name}</em>')
        tape.append(f'<li><b>T{integer(turn["turn"])}</b><div>{" → ".join(chips) or "无工具"}</div></li>')
    tone = "gain" if d["success"] else "loss"
    return (f'<div class="trace"><b>{label}　<span class="{tone}">{verdict}</span></b>'
            f'<p>数据库 {SCORES.get(d["db"], "—")}　答复 {SCORES.get(d["nl"], "—")}</p>'
            f'<small>{status}</small><ol>{"".join(tape) or "<li>无逐轮工具记录</li>"}</ol></div>')


def task_cards(ids, records, refs, labels, k):
    if not records:
        return '<p>旧版汇总未提供逐试次判分。请使用包含 trial_results 的配对结果查看明细。</p>'
    output = []
    for task in ids:
        trials = [(task, i+1) for i in range(k)]
        score = [sum(records[key][s]["success"] for key in trials) for s in SIDES]
        tag = trend(*score)
        title = {"gain": "改善", "loss": "退步", "same": "持平"}[tag]
        aborted = any(records[key][s]["aborted"] for key in trials for s in SIDES)
        details = []
        for j in trials:
            traces = "".join(row_detail(records[j][s], db[j], label) for s, db, label in zip(SIDES, refs, labels))
            details.append(f'<div class="trial">试次 {j[1]}</div><div class="grid">{traces}</div>')
        group = tag + (" abort" if aborted else "") + (" fail" if score[1] < k else "")
        output.append(f"""<details class="task" data-tags="{group}" data-id="{task}">
          <summary><strong>#{task}</strong><span class="{tag}">{title}</span>
          <span>{labels[0]}　{score[0]}/{k}　→　{labels[1]}　{score[1]}/{k}</span>
          <small>{"含中止" if aborted else ""}</small></summary>{"".join(details)}</details>""")
    return ("""<div class="filters"><label>显示 <select aria-label="筛选题目">
      <option value="">全部题目</option><option value="gain">改善</option><option value="loss">退步</option>
      <option value="same">持平</option><option value="abort">含中止</option><option value="fail">新版未全过</option>
      </select></label><input type="search" inputmode="numeric" placeholder="查找公开题号" aria-label="查找公开题号">
      <output aria-live="polite"></output><button type="button" class="expand">展开全部</button></div>"""
      + "".join(output))

def segments(data, pair, labels):
    if data is None:
        return ""
    groups = data["groups"]
    check([r["group"] for r in groups] == [0, 1, 2])
    check(sum(integer(r["planned"]) for r in groups) == pair["before"]["planned"])
    for side in SIDES:
        check(sum(integer(r[side]["success"]) for r in groups) == pair[side]["success"])
    items = []
    for name, row in zip(["没有写入", "一次写入", "两次及以上"], groups):
        n = row["planned"]
        def cell(side):
            passed = row[side]["success"]
            check(passed <= n)
            return f"{passed} / {n} · {rate(passed,n)}" if n else "无样本"
        items.append((name, *(cell(side) for side in SIDES)))
    multi = groups[2]
    return f"""<section><h3>按参考流程要求的写操作次数分组</h3>
      {table(["整题通过数", *labels], items)}
      <p>两次及以上的题中，转好 {integer(multi["gains"])} 道，退步 {integer(multi["losses"])} 道，
      参考流程异常 {integer(multi["reference_issues"])} 道。中止和参考异常都留在分母中。</p>
      <p>只数参考工具写操作。一笔换货含多件商品仍计一次，查询与转人工不计。分组用于诊断，主指标仍为全批计划通过率。</p></section>"""


def precision_note(group, audit):
    if not audit:
        return ""
    check(audit["scope"] == "posthoc_mismatch_diagnostics_only")
    rows = [r for r in audit["rows"] if r["arm"] in {f"plan-{group}0", f"plan-{group}1"}]
    if not rows:
        return ""
    keys = "、".join(f'{"对照版" if r["arm"].endswith("0") else "候选版"} #{integer(r["task"])}'
                    + ("（也发生了中止）" if r["aborted"] else "") for r in rows)
    return (f'<section><h3>补充核对 · 保留原分</h3><p>{keys} 的数据库差异只出现在金额字段。'
            '逐个字段核对后，发现绝对差小于百万分之一且按分取整相同。'
            '页面仍采用严格判分。核对结果只用于区分数值表示问题与真实业务差异。</p></section>')


def batch(spec, pair, audit, groups=None, precision=None):
    group, title, label, expected = spec
    ids, records, refs = validate(pair, audit)
    side = [pair[s] for s in SIDES]
    labels = ["V2", label]
    hits = [s["success"] for s in side]
    n = side[0]["planned"]
    p = pair["paired"]
    k = p["trials_per_task"]
    allpass = p["all_trials_pass"]
    win, loss, both = (len(allpass[key]) for key in ("gains", "losses", "both_pass"))
    neither = integer(allpass["both_fail"])
    check(win + loss + both + neither == len(ids))
    prob = allpass["exact_mcnemar_two_sided_p"]
    check(type(prob) in (float, int) and 0 <= prob <= 1)
    change = trend(*hits)
    delta = diff(*hits, n)
    caption = f"{group.upper()} · {title}"
    tab = f"""<button class="tab" aria-controls="group-{group}">
      <span>{caption}　{len(ids)} 题</span><strong>V2 → {label}</strong>
      <b>{rate(hits[0],n)} → {rate(hits[1],n)}</b><span class="{change}">{delta}</span></button>"""
    warning = ('<p class="alert">题数与该阶段预设不符。请核对批次文件。</p>'
               if expected and expected != len(ids) else "")
    progress = "".join(split(t, x, n, color) for t, x, color in zip(labels, hits, ("base", "new")))
    better, worse = len(p["improved"]), len(p["regressed"])
    same = integer(p["unchanged"])
    check(better + worse + same == len(ids))
    quad = table(["所有试次都通过", label + " 全过", label + " 未全过"],
                 [("V2 全过", both, loss), ("V2 未全过", win, neither)])
    head = ["每版计划试次", *labels]
    run_status = table(head, counts(side, [
        ("planned", "全部计划"), ("success", "成功"), ("failed", "未成功"),
        ("valid", "有效"), ("invalid", "无效"), ("aborted", "中止"), ("reference_errors", "参考异常")]))
    ending = table(["结束方式", *labels], counts([x["terminations"] for x in side], ENDINGS.items(), True))
    if records:
        fail = [Counter(failure(item[s]) for item in records.values()) for s in SIDES]
        broken = table(["首个未满足条件", *labels], counts(fail, zip(FAILURES, FAILURES)))
    else:
        broken = "<p>旧版汇总缺少逐试次判分，无法拆分。</p>"
    c = pair["common_entities"]
    entities = [c[s] for s in SIDES]
    entity_bars = "".join(split(t, integer(e["fulfilled"]), integer(e["target_entities"]), color)
                          for t, e, color in zip(labels, entities, ("base", "new")))
    e_table = table(["实体计数", *labels], [
        *counts(entities, [("target_entities", "参考要求变更"), ("fulfilled", "终态完全一致"),
                           ("missed", "漏改"), ("wrong_fields", "字段不符"), ("off_target", "目标外变更"),
                           ("changed_entities", "变更并集")]),
        ("完全一致 / 变更并集", *[rate(x["fulfilled"], x["changed_entities"]) for x in entities])])
    security = [s["authorization"] for s in side]
    guards = table(["日志检查项", *labels], counts(security, AUTH))
    flagged = "　·　".join(f'{t}　{integer(a["flagged_writes"])}/{integer(a["writes"])}'
                          for t, a in zip(labels, security))
    alerts = []
    for t, a in zip(labels, security):
        flagged_ids = [integer(x) for x in a.get("flagged_tasks", [])]
        check(set(flagged_ids) <= set(ids))
        if flagged_ids:
            alerts.append(t + "　" + "、".join(f"#{x}" for x in flagged_ids))
    notice = '<p class="alert">建议复核　' + "　".join(alerts) + "</p>" if alerts else ""
    usage = [s["usage"] for s in side]
    cost = table(["调用记录", *labels], [
        ("客服请求 / 试次", *[f'{integer(x["service_requests"])/n:.1f}' for x in usage]),
        ("客服 token / 试次", *[f'{integer(x["service_tokens"])/n:,.0f}' for x in usage]),
        *counts(usage, [("service_input_tokens", "客服输入 token"), ("service_output_tokens", "客服输出 token"),
                        ("service_tokens", "客服总 token"), ("requests", "全流程模型请求"), ("tokens", "全流程 token")])])
    errors = table(["工具错误", *labels], [*counts(side, [("tool_errors", "记录总数")]),
                                         *counts([s["errors"] for s in side], ERRORS.items())])
    html = f"""
    <article id="group-{group}" aria-label="{caption}">
    <div class="intro"><h2>{caption}</h2><span>每版 {len(ids)} 题 × {k} 次 = {n} 次计划运行</span></div>{warning}
    <div class="grid">
      <section><h3>计划试次成功率</h3>
        <div class="big">{rate(hits[1],n)} <small class="{change}">{delta}</small></div>
        {progress}<p>按全部计划试次计算。中止仍占分母，按未成功处理。</p></section>
      <section><h3>同题成功次数变化</h3>
        <div class="balance"><div class="gain"><b>↑ {better}</b> 改善</div>
        <div class="same"><b>＝ {same}</b> 持平</div><div class="loss"><b>↓ {worse}</b> 退步</div></div>
        <div class="segments"><i style="width:{better*100/len(ids):.3f}%"></i>
        <i style="width:{same*100/len(ids):.3f}%"></i><i style="width:{worse*100/len(ids):.3f}%"></i></div>
        <p>每题各计一次。比较同题 {k} 次中的成功次数，持平也包含两版都未通过的题。</p></section>
      <section><h3>全试次通过情况</h3>
        <p><b class="gain">新增 {win} 题</b>　<b class="loss">丢失 {loss} 题</b>　净变化 {win-loss:+d} 题</p>
        {quad}<p>要求同一道题的每次运行都通过。双侧精确 McNemar 检验使用 {win+loss} 个结果不同的题对，
        p = {prob:.4g}。小样本请结合变化方向和具体案例判断。</p></section>
      <section><h3>运行状态</h3>{run_status}
        <p>有效与中止可能重叠。参考异常单列，沿用评测器的原始判分。</p></section>
      <section><h3>未成功的试次</h3>{broken}
        <p>按表中顺序只归入一类。数据库与答复均未通过时，计入数据库未过。</p></section>
      <section><h3>对话如何结束</h3>{ending}<p>结束方式与最终得分分别记录。用户结束对话也可能未完成任务。</p></section>
    </div>
    <div class="intro"><h2>任务进度与写入复核</h2><span>每版 {n} 次数据库哈希与判分核验</span></div>
    <div class="grid">
      <section><h3>目标实体达成率</h3>
        <p>仅比较两版均有效、参考无异常的 {integer(c["distinct_tasks"])} 题、{integer(c["paired_trials"])} 对试次。</p>
        {entity_bars}{e_table}
        <p>达成率以参考要求变更的实体为分母。目标外变更另列，并计入变更并集。按用户、订单、商品主键分别计数，同一实体多次写入只看终态。分母为零时显示“—”。</p></section>
      <section><h3>授权与写入顺序</h3><p>被标记写入 / 全部写入　{flagged}</p>{notice}
        {guards}<p>一笔写入可能命中多条规则。日志只能显示身份、预览与写入的先后关系等信号，无法独立证明用户同意。</p></section>
      <section><h3>模型用量</h3>{cost}<p>客服用量排除模拟用户和裁判。全流程含两者。均摊分母为所有计划试次。</p></section>
      <section><h3>工具失败分项</h3>{errors}<p>按工具调用出错次数统计。一条试次可出现多次工具错误，最终仍可能成功。</p></section>
    </div>
    <div class="intro"><h2>逐题查看</h2><span>公开题号 · 仅显示判分与工具名称</span></div>
    {segments(groups,pair,labels)}
    {precision_note(group,precision)}
    <section class="cases">{task_cards(ids, records, refs, labels, k)}</section></article>"""
    return tab, html

PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>CartPact · 任务编排配对评测</title><style>
*{box-sizing:border-box}body{margin:0;background:#f3f5f7;color:#142c37;font:15px/1.65 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
main,header>div,footer{width:min(1120px,92%);margin:auto}header{background:#102c38;color:#effcff;padding:22px 0 58px;border-top:4px solid #49d7bc}
.brand,.intro,.split,.filters{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}
.brand b{font-size:18px;letter-spacing:.4px}.brand span{color:#82decb;margin-left:12px;font-size:13px}
h1{font-size:clamp(28px,4vw,40px);letter-spacing:-1px;line-height:1.25;margin:26px 0 10px}
header p{color:#c6dce6;margin:0;font-size:15px}button,input,select{font:inherit;border:1px solid #d1dcdf;background:white;color:inherit;border-radius:9px;padding:6px 13px;max-width:100%}
button,summary,select{cursor:pointer}button:hover,select:hover,summary:hover{background:#eefaf7}
:focus-visible{outline:3px solid #13a589;outline-offset:2px}.brand button{color:#eafffe;background:transparent;border-color:#55737d;font-size:13px}
nav{display:flex;gap:14px;margin-top:-32px}.tab{flex:1;padding:17px 22px;display:grid;text-align:left;grid-template-columns:1fr auto;gap:5px 10px;align-items:center;
box-shadow:0 5px 20px #112d3b0a;border:2px solid #e8edee;font-size:14px;border-radius:15px}
.tab[aria-pressed=true]{border-color:#0d997c;background:#f3fffc}.tab span:first-child{color:#526a77}
.tab strong{font-size:16px}.intro{margin:26px 0 12px}h2{font-size:21px;margin:0;letter-spacing:-.4px}
.intro span,p,small,footer,output{font-size:13px;color:#546c77}p{margin:12px 0 0}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
section{background:white;padding:22px 25px;border:1px solid #e0e7eb;border-radius:16px;min-width:0}
h3{font-size:17px;font-weight:650;margin:0 0 13px}.big{font-size:42px;font-weight:680;letter-spacing:-1px}
.big small{font-size:15px;letter-spacing:0}.gain{color:#08745f}.loss,.bad{color:#ad3b25}.same{color:#506879}
.track,.segments{height:9px;display:flex;overflow:hidden;border-radius:99px;background:#eaf0f2;margin:6px 0 15px}
.track i,.segments i{height:100%;display:block}.base{background:#59758b}.new,.segments i:first-child{background:#0b987b}
.balance{display:flex;justify-content:space-between;padding:12px 0 24px}.balance b{font-size:29px;display:block}
.segments{height:13px;margin-bottom:20px}.segments i:nth-child(2){background:#bac9d0}.segments i:last-child{background:#dc714e}
table{width:100%;border-collapse:collapse;text-align:right;font-size:14px;margin-top:12px}
th,td{padding:6px 9px;border-bottom:1px solid #edf0f3;font-weight:500}thead{color:#495f6b;font-size:13px;background:#f4f7f8}
th:first-child{text-align:left}td:last-child{font-weight:650}.alert{background:#fff2e6;color:#8e390c;border-radius:9px;padding:9px 14px;margin:10px 0}
.cases{padding:10px 18px}.filters{justify-content:flex-start;padding:8px 0 15px}.filters input{width:165px}.filters button{margin-left:auto}
details{border-top:1px solid #e3eaee}summary{list-style:none;display:grid;grid-template-columns:1fr .8fr 2fr .7fr 18px;gap:6px;align-items:center;padding:12px 5px}
summary::-webkit-details-marker{display:none}summary:after{content:"＋";text-align:right}details[open] summary:after{content:"−"}
details[open] summary{background:#f3faf8}.trial{margin:12px 0;font-weight:600}.trace{padding:16px;border-radius:10px;background:#f7f9fb;margin-bottom:14px}
.trace p{margin:4px 0}.trace ol{list-style:none;padding:0;margin:10px 0 0}.trace li{display:flex;gap:14px;padding:5px 0;color:#536b78;font-size:13px}
.trace li b{min-width:30px}em{display:inline-block;font-style:normal;padding:2px 7px;background:#e6eef1;margin:2px;border-radius:4px}
em.bad{background:#ffece5}footer{padding:27px 0 44px;text-align:center}
nav{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))}.tab{min-width:0;grid-template-columns:1fr auto}
.tab:nth-child(n+4){border-bottom:3px solid #c68d38}
@media(max-width:960px){.tab{grid-template-columns:1fr;padding:14px}.tab strong{font-size:14px}.grid{grid-template-columns:1fr}}
@media(max-width:600px){nav{grid-template-columns:1fr;gap:7px}.tab{grid-template-columns:1fr auto;font-size:12px;padding:9px 14px;gap:1px}
section{padding:16px}.big{font-size:34px}.brand span{display:none}.intro{gap:4px}.intro span{width:100%}
th,td{padding:6px 4px;font-size:13px}.cases{padding:10px}.filters{gap:7px;font-size:13px}
summary{font-size:12px;grid-template-columns:.8fr .6fr 2fr 14px}summary small{display:none}.filters input{width:125px}}
@media print{body{background:white;font-size:11pt}header{padding:5px 0;color:#142c37;background:white}header p{color:inherit}
nav,.filters,.brand button{display:none}article[hidden],details[hidden]{display:block}article+article{break-before:page}
section:not(.cases),details:not([open]),.trace{break-inside:avoid}.grid{display:block}section{margin:8px auto;padding:12px}}
</style></head><body><header><div>
<div class="brand"><b>CartPact <span>τ² RETAIL　/　离线复核</span></b><button id="print">打印全部批次</button></div>
<h1>任务编排配对评测</h1><p>A、B、C 使用 τ² Retail 开放对话。金色下划线标记自建双任务专项，使用固定顾客脚本。两类分数分别解读。</p>
</div></header>
<main><nav aria-label="切换评测批次">__TABS__</nav>__REPORTS__</main>
<footer>来源为配对审计和数据库终态复算结果。报告可离线使用，未收录对话原文、账户资料或模型密钥。</footer>
<script>
const tabs=[...document.querySelectorAll('.tab')];
function show(tab){
  tabs.forEach(t=>{const chosen=t===tab;t.setAttribute('aria-pressed',String(chosen));
    document.getElementById(t.getAttribute('aria-controls')).hidden=!chosen;});
}
tabs.forEach(t=>t.addEventListener('click',()=>show(t)));
show(tabs.find(t=>t.getAttribute('aria-controls')==='group-c') || tabs[0]);
for(const group of document.querySelectorAll('.filters')){
  const rows=[...group.parentNode.querySelectorAll('details')];
  const sel=group.querySelector('select'),search=group.querySelector('input'),btn=group.querySelector('button');
  function sync(){
    const visible=rows.filter(r=>!r.hidden);
    btn.disabled=!visible.length;
    btn.textContent=visible.length&&visible.every(r=>r.open)?'收起全部':'展开全部';
    group.querySelector('output').textContent=visible.length+' / '+rows.length+' 题';
  }
  function update(){
    const id=search.value.trim().replace(/^#/,'');
    rows.forEach(r=>{r.hidden=(sel.value&&!r.dataset.tags.split(' ').includes(sel.value))||!r.dataset.id.includes(id);});
    sync();
  }
  sel.addEventListener('change',update);search.addEventListener('input',update);
  rows.forEach(r=>r.addEventListener('toggle',sync));update();
  btn.addEventListener('click',()=>{const open=btn.textContent==='展开全部';rows.forEach(r=>{if(!r.hidden)r.open=open;});sync();});
}
document.getElementById('print').addEventListener('click',()=>window.print());
</script></body></html>"""


def stability_panel(data, extra):
    check(data["tasks"] == extra["tasks"] and data["code"] == extra["code"])
    check([r["operations"] for r in data["cases"]] == [r["operations"] for r in extra["cases"]])
    challenge(extra)
    counts = []
    for side in SIDES:
        a, b = [{r["task"] for r in sample["cases"] if r[side]["success"]} for sample in (data,extra)]
        counts.append([len(a),len(b),len(a | b),len(a & b),integer(extra[side]["completed"])])
    scores = table(["指标","V2","V3c"],[(label,counts[0][i],counts[1][i]) for i,label in enumerate(
        ["首轮通过 / 12","复跑通过 / 12","至少一次通过 / 12","两次均通过 / 12","复跑完成操作 / 24"])])
    return (f'<section><h3>稳定性复跑 · 仍是同一批 12 题</h3>{scores}'
            '<p>首轮出分后，两版各完整重跑一次。统计两轮通过题号的并集和交集。'
            '相同题目不能作为 24 道独立新题，复跑也不会覆盖首轮。</p></section>')


def challenge(data, *, repeat=False, holdout=False, extra=None, precision=None):
    ops = dict(cancel="取消", modify_items="改商品", return_="退货", exchange="换货",
               modify_address="改配送地址", modify_user_address="改默认地址", modify_payment="改支付")
    ops["return"] = ops.pop("return_")
    cases = data["cases"]
    n = integer(data["planned"])
    check(n == 12 and integer(data["limit"]) == 7 and len(cases) == n)
    check([integer(c["task"]) for c in cases] == list(range(1, n+1)))
    rows, hits, completed, flags, unexpected = [], [], [], [], []
    for s in SIDES:
        samples = [x[s] for x in cases]
        for r in samples:
            check(type(r["success"]) is bool and integer(r["turns"]) <= 7 and integer(r["completed"]) <= 2)
            if r["success"]:
                check(r["completed"] == 2 and r["bound"] and r["db"] and not r["waiting"]
                      and not r["flagged"] and not r["unexpected"] and r["end"] == "completed")
        for dest, key in ((hits, "success"), (completed, "completed"), (flags, "flagged"),
                          (unexpected, "unexpected")):
            total = sum(r.get(key, 0) for r in samples)
            check(total == integer(data[s][key]))
            dest.append(total)
    gains = sum(r["after"]["success"] and not r["before"]["success"] for r in cases)
    losses = sum(r["before"]["success"] and not r["after"]["success"] for r in cases)
    prob = mcnemar_exact(gains, losses)
    check(gains == data["gains"] and losses == data["losses"] and abs(prob - data["p"]) < 1e-10)
    for c in cases:
        label = " + ".join(ops[k] for k in c["operations"])
        check(len(c["operations"]) == 2)
        def result(row):
            if row["end"] == "worker_error":
                return "中断"
            suffix = "通过" if row["success"] else "未过"
            return f'{suffix} · {row["completed"]}/2 · {row["turns"]} 轮'
        rows.append((f'{c["task"]:02}　{label}', *(result(c[k]) for k in SIDES)))
    change = diff(*hits,n)
    tab = f"""<button class="tab" aria-controls="custom"><span>独立专项 · 12 题</span>
        <strong>V2 → V3b</strong><b>{rate(hits[0],n)} → {rate(hits[1],n)}</b>
        <span class="{trend(*hits)}">{change}</span></button>"""
    body = f"""<article id="custom" aria-label="自建双任务专项">
      <div class="intro"><h2>自建双任务专项</h2><span>独立评测，不计入 τ² 成绩</span></div>
      <div class="grid"><section><h3>整题通过率</h3>
        <div class="big">{rate(hits[1],n)} <small>{change}</small></div>
        {split("V2",hits[0],n,"base")}{split("V3b",hits[1],n,"new")}
        <p>同题转好 {gains} 道，退步 {losses} 道。双侧精确 McNemar p = {prob:.4f}。</p></section>
      <section><h3>写入核对</h3>{table(["计数","V2","V3b"],[
        ("脚本已确认并执行的目标 / 24",*completed),("授权时序或范围异常",*flags),("意外写入",*unexpected)])}
        <p>每题需要完成两项操作，最终数据库与独立零售环境执行两步后的结果一致，身份正确，无多写或待确认残留。</p></section></div>
      <section><h3>固定顾客脚本 · 真实 GLM 客服</h3>
        <p>代码冻结后另行编题。顾客一次给齐办理所需信息，核对展示的参数后才同意，否则复述剩余任务。
        每题每版只跑一次，最多 7 轮。该条件比开放对话更容易，未评测自然语言质量。</p>
        {table(["任务组合","V2","V3b"],rows)}<p>各格依次列出整题结果、已执行目标数和轮数。中断保留在分母中。</p></section></article>"""
    if holdout:
        tab = tab.replace('aria-controls="custom"', 'aria-controls="holdout"').replace(
            '独立专项', '专项新题').replace('V3b','V3c')
        body = body.replace('id="custom"', 'id="holdout"').replace("V3b", "V3c").replace(
            "代码冻结后另行编题。", "V3c 冻结后独立出题，12 个账户均与第一套专项不同。")
    elif repeat:
        tab = tab.replace('aria-controls="custom"', 'aria-controls="repeat"').replace(
            '独立专项', '同题回归').replace('V3b','V3c')
        body = body.replace('id="custom"', 'id="repeat"').replace("V3b", "V3c").replace(
            "独立评测，不计入", "开发集复跑，不计入").replace(
            "代码冻结后另行编题。", "本组已用于修正跨单参数绑定，V2 和 V3c 均重新调用模型。")
    additional = ""
    if holdout and extra:
        additional = stability_panel(data, extra)
    if precision and not repeat:
        label = "challenge-holdout" if holdout else "challenge-v3b"
        ids = [str(integer(r["task"])) for r in precision.get("custom",[])
               if r["arm"]=="after" and r["batch"]==label]
        if ids:
            additional += ('<section><h3>两项已执行但严格判分未过</h3><p>首轮候选版的题号 '
                           + "、".join(ids) + ' 在独立复算后，仅发现金额浮点尾差。'
                           '整库结果仍按严格匹配判为未通过。</p></section>')
    if additional:
        body = body.replace("</article>",additional+"</article>")
    return tab, body


def build(reports: Path) -> str:
    blocks = []
    diag = reports / "plan-precision.json"
    precision = json.loads(diag.read_text("utf-8-sig")) if diag.is_file() else None
    for spec in GROUPS:
        paths = [reports / f"plan-{spec[0]}-{suffix}.json" for suffix in ("paired", "outcomes")]
        if spec[0] == "c" and not any(p.exists() for p in paths):
            continue
        if not all(p.is_file() for p in paths):
            raise ValueError(f"{spec[0].upper()} 批缺少配对结果或终态复核文件")
        try:
            sub = reports / f"plan-{spec[0]}-segments.json"
            groups = json.loads(sub.read_text("utf8")) if sub.is_file() else None
            if groups is not None:
                check(groups["source"] == hashlib.sha256(paths[0].read_bytes()).hexdigest())
            blocks.append(batch(spec, *(json.loads(p.read_text("utf-8-sig")) for p in paths),
                                groups=groups,precision=precision))
        except (KeyError, ValueError, IndexError, TypeError, AttributeError, ArithmeticError, OSError):
            raise ValueError(f"{spec[0].upper()} 批的配对结果或终态复核文件有误，请重新核对。") from None
    supplemental = reports / "plan-challenge.json"
    if supplemental.exists():
        custom = json.loads(supplemental.read_text("utf-8-sig"))
        blocks.append(challenge(custom,precision=precision))
        repeat = reports / "plan-challenge-c.json"
        if repeat.exists():
            rerun = json.loads(repeat.read_text("utf-8-sig"))
            check(custom["code"] == rerun["code"] and custom["tasks"] == rerun["tasks"])
            blocks.append(challenge(rerun, repeat=True))
        new = reports / "plan-holdout.json"
        if new.exists():
            other = json.loads(new.read_text("utf-8-sig"))
            check(custom["code"] == other["code"] and custom["tasks"] != other["tasks"])
            extra = reports / "plan-stability.json"
            stability = json.loads(extra.read_text("utf-8-sig")) if extra.exists() else None
            blocks.append(challenge(other, holdout=True, extra=stability, precision=precision))
    page = PAGE.replace("__TABS__", "".join(x[0] for x in blocks)).replace("__REPORTS__", "".join(x[1] for x in blocks))
    return "\n".join(line.rstrip() for line in page.splitlines()) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports", type=Path, default=Path("reports/archive"))
    parser.add_argument("--out", type=Path, default=Path("reports/archive/plan-report.html"))
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".html" or args.out.is_symlink():
        parser.error("请指定独立的 .html 输出文件")
    try:
        content = build(args.reports)
    except ValueError as exc:
        parser.error(str(exc))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(content.encode("utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
