"""Build a self-contained, allowlisted Chinese dashboard from the V8 offline audits."""
from __future__ import annotations

import argparse
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
import re

from . import v7_compare, v8_progress
from .plan_audit import require


BASES = ("full61", "full76")
TOTAL = 114
TARGETS = 61
FLAGS = ("success", "valid", "aborted", "reference_error", "no_preview", "no_display")
METRICS = ("success", "planned", "invalid", "aborted", "reference_errors", "db_matches", "turns",
           "requests", "tokens", "input_tokens", "output_tokens", "service_requests", "service_tokens",
           "reference_operations", "written", "matched", "unmatched", "all_matched", "flagged_tasks",
           "approved_without_commit", "approved_never_committed", "no_preview", "no_display", "tool_errors",
           "wrong_owner_writes", "writes_without_approval", "reported_unconfirmed", "reported_duplicate_operations")
PAIRED = ("gains", "losses", "both_pass", "both_fail", "p")
EVENTS = ("reply_cases", "write_cases_since_reply", "handoff_cases_since_reply", "plan_requests",
          "model_calls", "request_gap", "prompt_cases", "write_cases", "handoff_cases")
REPLIES = ("turns", "model_turns", "replan_turns", "repeat_question", "accepted_turns", "new_task_turns",
           "model_calls", "writes", "handoffs")
DETAIL = ("success", "valid", "aborted", "no_preview", "matched", "written", "unmatched", "turns",
          "requests", "tokens", "approved_without_commit")


def _number(value):
    require(type(value) is int and 0 <= value <= 2**53-1, "Invalid counter")
    return value


def _counts(row, keys):
    return {key: _number(row[key]) for key in keys}


def _case(row, names):
    task, refs = _number(row["task"]), _number(row["refs"])
    group = v7_compare.GROUPS[min(refs, 2)]
    require(row["group"] == group and type(row["focus"]) is bool, "Bad group")
    if row["focus"]:
        require(refs and row["full76"]["no_preview"], "Unexpected focus case")
    item = dict(task=task, refs=refs, group=group, focus=row["focus"], error=row["reference_error"])
    for name in names:
        r = row[name]
        require(all(type(r[k]) is bool for k in FLAGS) and item["error"] is r["reference_error"],
                "Bad case status")
        _counts(r, [key for key in v7_compare.SUMS if key not in FLAGS])
        require(r["matched"] <= refs and r["written"] == r["matched"] + r["unmatched"], "Bad match counts")
        require(r["tokens"] == r["input_tokens"] + r["output_tokens"] and
                r["service_tokens"] == r["service_input_tokens"] + r["service_output_tokens"], "Bad usage")
        item[name] = {key: r[key] for key in DETAIL}
        item[name]["flag"] = bool(r["flagged_writes"] or r["reported_duplicate_operations"] or
                                  r["reported_unconfirmed"])
    return item


def _block(raw, cases, names):
    # Reconcile every displayed count and test against the same task pairs as the audit.
    actual = v7_compare._block(cases, names)
    require(actual == {key: raw[key] for key in actual}, "Summary or pair mismatch")
    summary = {name: _counts(row, METRICS) for name, row in actual["summary"].items()}
    pairs = {key: {k: row[k] for k in PAIRED} for key, row in actual["paired"].items()}
    return dict(summary=summary, paired=pairs)


def _events(progress, index, focus):
    batch, coverage = progress["batch"], progress["coverage"]
    require(progress["version"] == 1 and progress["partial"] is False
            and coverage["focus"] == coverage["planned"] == coverage["paired"] == TARGETS
            and coverage["planned_ids"] == focus, "Expected a complete progress audit")
    rows = progress["cases"]
    require(sorted(_number(r["task"]) for r in rows) == focus, "Different focus cohort")
    data = {}
    for side, name in (("before", "full76"), ("after", batch)):
        for row in rows:
            event, case = row[side], index[row["task"]][name]
            require(event["status"] == "complete" and event["writes"] == case["written"] and
                    all(event[k] == case[k] for k in ("turns", "valid", "aborted", "success", "reference_error")),
                    "Events disagree with full audit")
        totals = v8_progress.summarize([row[side] for row in rows])
        require(totals == progress[side], "Unreconciled progress totals")
        data[name] = _counts(totals, EVENTS)
        for key in ("reply", "first_reply"):
            data[name][key] = _counts(totals[key], REPLIES)
    return data


def dashboard(report, progress=()):
    """Project only numeric counters, booleans and fixed cohort/version labels."""
    candidates = [key for key in report["summary"] if key not in BASES]
    require(report["version"] == 1 and candidates and
            all(re.fullmatch(r"full8[0-9]+", key) for key in candidates), "Expected full V8 audit")
    names = [*BASES, *candidates]
    rows = report["cases"]
    cases = [_case(row, names) for row in rows]
    require(sorted(c["task"] for c in cases) == list(range(TOTAL)), "Missing or duplicated task")
    focus = sorted(c["task"] for c in cases if c["focus"])
    require(len(focus) == TARGETS and focus == report["focus_ids"], "Unexpected focus cohort")
    scopes = {"all": _block(report, rows, names)}
    for group in ("focus", "nonfocus", *v7_compare.GROUPS):
        if group in ("focus", "nonfocus"):
            subset = [r for r in rows if r["focus"] == (group == "focus")]
        else:
            subset = [r for r in rows if r["group"] == group]
        scopes[group] = _block(report["groups"][group], subset, names)
    index = {row["task"]: row for row in rows}
    diagnostics = {}
    for source in progress:
        name = source["batch"]
        require(name in candidates and name not in diagnostics, "Foreign or duplicate progress batch")
        diagnostics[name] = _events(source, index, focus)
    return dict(candidates=sorted(candidates, key=lambda key: int(key[4:])), scopes=scopes,
                progress=diagnostics, cases=sorted(cases, key=lambda row: row["task"]))


def render(report, progress=(), funnel=None):
    board = dashboard(report, progress)
    if funnel is not None:
        board["funnel"] = {}
        for batch in board["candidates"]:
            pieces = funnel["batches"][batch]["focus"]["partition_ids"]
            members = [k for ids in pieces.values() for k in ids]
            rows = [r for r in board["cases"] if r["focus"]]
            require(all(type(k) is int for k in members) and sorted(members)==sorted(r["task"] for r in rows),
                    "Inconsistent focus membership")
            require(sorted(pieces.get("success", []))==sorted(r["task"] for r in rows if r[batch]["success"]),
                    "Inconsistent focus results")
            board["funnel"][batch] = pieces
    data = json.dumps(board, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    script = "const DATA=" + data.replace("<", "\\u003c") + ";\n" + JS
    digest = b64encode(sha256(script.encode("utf8")).digest()).decode("ascii")
    return HTML.replace("@DIGEST@", digest).replace("@CSS@", CSS).replace("@SCRIPT@", script)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--funnel", type=Path)
    parser.add_argument("--progress", nargs="+", type=Path, default=[], action="extend")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".html" or args.out.exists():
        parser.error("Choose a new HTML path")

    def load(path):
        return json.loads(path.read_text(encoding="utf-8-sig"))

    try:
        content = render(load(args.report), [load(p) for p in args.progress],load(args.funnel) if args.funnel else None)
        with args.out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    except (ValueError, OSError, KeyError, TypeError, IndexError, AttributeError):
        parser.error("Check the complete audit, paired progress files and output path")
    print("rendered", sha256(content.encode("utf8")).hexdigest())
    return 0


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; style-src 'unsafe-inline'; script-src 'sha256-@DIGEST@'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>OrderWeave · τ² 零售评测</title>
<style>@CSS@</style>
</head>
<body>
<header><div class="wrap nav">
  <div class="brand"><svg width="30" height="30" viewBox="0 0 30 30" aria-hidden="true">
    <rect width="30" height="30" rx="8" fill="#114742"/>
    <path d="M6 10h8l5 10h5M6 20h5l5-10h8" stroke="#86e1b4" fill="none" stroke-width="2.6"/>
  </svg> OrderWeave <span>τ² Retail</span></div>
  <nav><a href="#overview">概览</a><a href="#compare">配对分析</a><a href="#trace">追问诊断</a><a href="#cases">逐题明细</a></nav>
</div></header>
<main class="wrap">
  <div class="heading" id="overview">
    <div><h1>零售任务评测</h1><p>本地 τ² Retail 114 题 · 已用于开发 · 每版每题一次 · 保留中止、无效和参考异常</p></div>
    <div class="controls">
      <label>评测批次<select id="candidate"></select></label>
      <label>比较基线<select id="baseline"><option value="full61">V6.1 · 旧版最高</option>
        <option value="full76">V7.6 · 目标筛选基线</option></select></label>
    </div>
  </div>
  <section class="summary" id="overviewCards" aria-label="严格通过率" aria-live="polite"></section>
  <section class="panel">
    <div class="top"><h2>各组通过情况</h2><span id="basis"></span></div>
    <div class="scroll"><table class="matrix"><thead id="groupsHead"></thead><tbody id="groups"></tbody></table></div>
    <p class="note">目标组取自 V7.6 已绑定参考账户、需要写入却未准备预览的 61 题。该组用于事后诊断，与下方按参考写入笔数划分的三组重叠。</p>
  </section>
  <section id="compare">
    <div class="heading"><div><h2>配对得失与调用</h2><p id="scopeCaption"></p></div>
      <label>分析范围<select id="scope"></select></label>
    </div>
    <div class="paired" id="paired"></div>
    <div class="grid">
      <section class="panel"><div class="top"><h3>调用与用量</h3></div>
        <div class="scroll" id="usage"></div>
        <p class="note">全链路含模拟用户和裁判。客服侧排除这两项，仍含确认等服务调用。Token 为输入和输出合计。</p>
      </section>
      <section class="panel"><div class="top"><h3>执行与异常</h3></div>
        <div class="scroll" id="writes"></div>
        <p class="note">未匹配写入可能包含其他可行路径。告警按审计标记、未确认或重复写入去重到题。无预览仅统计需写入的题。</p>
      </section>
    </div>
    <p class="foot">p 值来自双侧精确 McNemar 检验，未做多重比较校正。净增按两版通过题数相减。点选配对结果可筛查题号。</p>
  </section>
  <section id="funnel" hidden></section>
  <section id="trace">
    <div class="heading">
      <div><h2>追问之后</h2><p id="traceCaption"></p></div>
      <label id="modeLabel">回复范围<select id="mode">
        <option value="reply">所有紧邻回复</option><option value="first_reply">每题首次回复</option></select></label>
    </div>
    <div id="progress"></div>
  </section>
  <section id="cases">
    <div class="heading"><div><h2>逐题明细</h2><p id="found" role="status"></p></div>
      <button id="reset" type="button">清除筛选</button>
    </div>
    <div class="panel">
      <div class="controls filters">
        <label>题号<input type="search" inputmode="numeric" maxlength="3" id="query" placeholder="精确题号"></label>
        <label>分析范围<select id="caseScope"></select></label>
        <label>配对结果<select id="result"></select></label>
        <label>评测批次状态<select id="state">
          <option value="all">所有状态</option><option value="pass">通过</option><option value="fail">未通过</option>
          <option value="no_preview">未准备预览</option><option value="unmatched">未匹配写入</option>
          <option value="approved_without_commit">同轮批准未执行</option><option value="flag">写入告警</option>
          <option value="aborted">中止</option><option value="invalid">无效</option><option value="error">参考异常</option>
        </select></label>
      </div>
      <div class="scroll"><table class="detail"><thead id="detailHead"></thead><tbody id="detailBody"></tbody></table></div>
      <div class="pager"><span id="pageLabel"></span><button type="button" id="prev">上一页</button><button type="button" id="next">下一页</button></div>
    </div>
    <p class="foot">匹配和用量均按所选评测批次展示。仅展示公开题号、状态与计数，页面可离线打开。</p>
  </section>
  <noscript>请启用浏览器的 JavaScript 查看离线报告。</noscript>
</main>
<script>@SCRIPT@</script>
</body>
</html>
"""


CSS = """
.causes{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,245px),1fr));gap:12px}
.causes details{background:white;border:1px solid var(--line);border-radius:13px;padding:14px;overflow-wrap:anywhere}
.causes summary{cursor:pointer;color:var(--muted);font-size:14px}
.causes b{float:right;font-size:18px;color:var(--ink)}
.causes details:first-child{background:var(--mint)}
.causes p{margin-top:9px}
:root{--ink:#182d33;--muted:#566870;--line:#dce5e2;--accent:#076958;--mint:#dff4eb;--loss:#a53e25;
  --bg:#f4f7f6;--light:#f7faf9;font:15px/1.55 "Segoe UI","Microsoft YaHei",system-ui,sans-serif;
  color:var(--ink);background:var(--bg);font-variant-numeric:tabular-nums}
*{box-sizing:border-box}
body,h1,h2,h3,p{margin:0}
h1,h2,h3{line-height:1.3;letter-spacing:-.02em}
h1{font-size:30px}h2{font-size:21px}h3{font-size:17px}
p,.top span,.pager{color:var(--muted);font-size:13px}
a{color:inherit;text-decoration:none}
header{background:white;border-bottom:1px solid var(--line)}
.wrap{width:min(1120px,94%);margin:auto}
main{padding-bottom:56px}
.nav,.brand,nav,.heading,.top,.controls,.pager,.track,.type,.big,.score{display:flex;align-items:center;gap:12px}
.nav,.heading,.top{justify-content:space-between}
.nav{min-height:64px;flex-wrap:wrap;padding:10px 0}
.brand{font-size:18px;font-weight:700;letter-spacing:-.02em}
.brand span{color:var(--muted);font:500 14px "Segoe UI",sans-serif;padding-left:12px;border-left:1px solid var(--line)}
nav{gap:24px;font-size:14px}
nav a:hover{color:var(--accent);text-decoration:underline;text-underline-offset:6px}
.heading{margin:32px 0 16px;align-items:end;flex-wrap:wrap}
.heading p{margin-top:5px}
section,.heading{scroll-margin-top:18px}
label{font-size:12px;display:grid;gap:5px;color:var(--muted)}
button,input,select{font:inherit;font-size:14px;border:1px solid #c9d7d3;background:white;color:var(--ink);
  border-radius:8px;padding:8px 12px;min-height:38px;line-height:1.3}
select,button{cursor:pointer}select{padding-right:8px}input{width:110px}
button:hover,select:hover{border-color:var(--accent);color:var(--accent)}
button:disabled{opacity:.48;cursor:default}
:focus-visible{outline:3px solid #4099c8;outline-offset:2px}
.controls{flex-wrap:wrap}
.summary,.grid,.paired{display:grid;gap:16px}
.summary{grid-template-columns:1.3fr 1fr 1fr;margin-bottom:16px}
.grid{grid-template-columns:repeat(2,minmax(0,1fr))}
.panel,.card,.paired button,.stat{background:white;border:1px solid var(--line);border-radius:14px;overflow:hidden}
.card{padding:21px 24px}
.type{font-size:14px;font-weight:600;justify-content:space-between}
.type small,.score small{color:var(--muted);font-size:13px;font-weight:400}
.big{gap:8px;margin:9px 0 4px;align-items:baseline;white-space:nowrap}
.big b{font-size:36px;line-height:1.3;letter-spacing:-.04em}
.big small{font-size:15px;color:var(--muted)}
.hero{background:#113f3b;border-color:#113f3b;color:white}
.hero small,.hero p{color:#c5e6de}
.hero .up{color:#92f1be}.hero .down{color:#ffb49c}
.hero .type small{font:13px/1.5 Consolas,monospace}
.track{height:6px;border-radius:5px;overflow:hidden;background:#e1ebe8;margin:14px 0}
.track i{display:block;height:100%;background:var(--accent);border-radius:4px}
.hero .track{background:#35625f}.hero i{background:#90eebe}
.top{padding:18px 22px;flex-wrap:wrap}
.scroll{overflow:auto}
table{width:100%;border-collapse:collapse;font-size:14px;white-space:nowrap;text-align:right}
th,td{padding:9px 18px;border-block-start:1px solid #e7eeeb}
thead{background:var(--light);font-size:12px;color:var(--muted)}
th{font-weight:500}
tr>:first-child{text-align:left;padding-left:22px}
tr>:last-child{padding-right:22px}
tbody tr:hover,.selected{background:#edf7f3}
.matrix tr:nth-child(4)>*{border-block-start:2px solid var(--line)}
.matrix td:nth-child(4),.detail td:nth-child(5){font-weight:650}
.matrix td small{display:inline-block;min-width:62px;color:var(--muted);font-size:12px;font-weight:400}
.link{border:none;padding:0;min-height:0;background:none;color:var(--accent);font-weight:600}
.link:hover{text-decoration:underline}
.up{color:var(--accent)}.down{color:var(--loss)}
.note,.foot{font-size:13px;line-height:1.7}
.note{padding:14px 22px 18px;border-top:1px solid var(--line)}
.foot{margin:10px 2px}
.paired{grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:14px}
.paired button{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:14px 20px;text-align:left}
.paired button:hover,.paired button[aria-pressed=true]{border-color:var(--accent);box-shadow:inset 0 0 0 1px var(--accent)}
.paired b{font-size:24px}
.filters{padding:16px 22px}
.pager{justify-content:end;padding:12px 20px;border-top:1px solid var(--line)}
.pager span{margin-right:auto}
.pager button{min-height:32px;font-size:13px}
.tag{display:inline-block;border-radius:5px;background:#edf1f1;color:var(--muted);font-size:12px;padding:3px 7px;font-weight:500}
.tag.up{background:var(--mint);color:var(--accent)}.tag.down{background:#ffebe3;color:var(--loss)}
.muted{color:var(--muted)}.empty{padding:32px;color:var(--muted)}
[hidden]{display:none}
@media(max-width:930px){
 .summary{grid-template-columns:1fr 1fr}.hero{grid-column:1/-1}
 .paired button{padding:12px}.grid{grid-template-columns:1fr}
 .heading{margin-top:24px}.wrap{width:94%}
}
@media(max-width:620px){
 :root{font-size:14px}h1{font-size:26px}h2{font-size:19px}
 nav{width:100%;justify-content:space-between;gap:6px;font-size:13px}
 .summary,.grid,.paired,.controls{gap:9px}.card{padding:14px}.paired{grid-template-columns:1fr 1fr}
 .big{gap:5px;flex-wrap:wrap}.big b{font-size:26px}.big small,.type small{font-size:12px}
 .type{flex-wrap:wrap;gap:6px}.card p{font-size:12px}
 .top,.note,.filters{padding:14px}
 tr>:first-child{padding-left:14px}tr>:last-child{padding-right:14px}
 th,td{font-size:13px;padding:9px 10px}
 .controls label{flex:auto;min-width:0}.controls :is(input,select){width:100%;padding-inline:7px}
 .filters label{flex-basis:46%}.heading .controls{width:100%}
}
@media print{
 body{background:white}.wrap{width:100%}button,nav,.controls,.pager{display:none}
 .matrix button{display:inline}.grid{display:block}.panel{margin-bottom:12px;break-inside:avoid}
 .hero,.hero small,.hero p{background:white;color:var(--ink)}th,td{padding:6px;font-size:12px}
}
"""


JS = r"""
"use strict";
const $ = id => document.getElementById(id);
const labels = {all:'全量',focus:'目标组',nonfocus:'其余题',zero:'无需写入',one:'单笔写入',multi:'多笔写入'};
const results = {all:'所有结果',gains:'新增通过',losses:'原通过转失败',both_pass:'均通过',both_fail:'均未通过'};
const tone = key => key === 'gains' ? 'up' : key === 'losses' ? 'down' : '';
const version = key => 'V' + key[4] + '.' + key.slice(5);
const fmt = n => n.toLocaleString('zh-CN',{maximumFractionDigits:2});
const sign = n => (n > 0 ? '+' : '') + fmt(n);
const rate = (n,d) => d ? (100*n/d).toFixed(1)+'%' : '—';
const change = n => `<b class="${n>0?'up':n<0?'down':''}">${sign(n)}</b>`;
const diff = (n,d) => d ? change(Number((100*n/d).toFixed(1))) + ' 个百分点' : '—';
const list = items => items.map(([key,text]) => `<option value="${key}">${text}</option>`).join('');
const options = Object.keys(labels).map(key => [key,labels[key]+' · '+DATA.scopes[key].summary.full61.planned+' 题']);
$('scope').innerHTML = $('caseScope').innerHTML = list(options);
$('candidate').innerHTML = list(DATA.candidates.map(x => [x,version(x)+' · '+x]));
$('candidate').value = DATA.candidates[DATA.candidates.length-1];
$('result').innerHTML = list(Object.entries(results));
const pagesize = 12;
let page = 0;
function current(){
  const a=$('baseline').value,b=$('candidate').value,group=$('scope').value;
  const block=DATA.scopes[group];
  return {a,b,group,left:block.summary[a],right:block.summary[b],pair:block.paired[a+'_vs_'+b]};
}
function overview(){
  const {a,b,group}=current();
  $('overviewCards').innerHTML=['all','focus','nonfocus'].map(key => {
    const data=DATA.scopes[key].summary,n=data[b].planned,s=data[b].success;
    return `<article class="card ${key==='all'?'hero':''}">
      <div class="type">${version(b)} · ${labels[key]}通过率<small>${key==='all'?b:n+' 题'}</small></div>
      <div class="big"><b>${rate(s,n)}</b><small>${s} / ${n}</small></div>
      <div class="track"><i style="width:${rate(s,n)}"></i></div>
      <p>较 ${version(a)}　${diff(s-data[a].success,n)}</p></article>`;
  }).join('');
  $('basis').textContent='得失相对 '+version(a)+' · 点选组名切换分析范围';
  $('groupsHead').innerHTML=`<tr><th>范围</th><th>V6.1 · 旧版最高</th><th>V7.6 · 筛选基线</th>
    <th>${version(b)}</th><th>净增题数</th><th>新增 / 退步</th></tr>`;
  $('groups').innerHTML=Object.entries(labels).map(([key,title]) => {
    const block=DATA.scopes[key], p=block.paired[a+'_vs_'+b];
    const scores=['full61','full76',b].map(name => {
      const r=block.summary[name];
      return `<td>${rate(r.success,r.planned)}<small>${r.success} / ${r.planned}</small></td>`;
    }).join('');
    return `<tr class="${key===group?'selected':''}"><th><button class="link" data-group="${key}" type="button">${title}</button></th>
      ${scores}<td>${change(p.gains-p.losses)}</td><td>${p.gains} / ${p.losses}</td></tr>`;
  }).join('');
}
function comparison(a,b,L,R,measures){
  return `<table><thead><tr><th>指标</th><th>${version(a)}</th><th>${version(b)}</th><th>变化</th></tr></thead>
    <tbody>${measures.map(([key,label]) => {
      const get=row => typeof key==='function'?key(row):row[key];
      const x=get(L),y=get(R);
      return `<tr><th>${label}</th><td>${fmt(x)}</td><td>${fmt(y)}</td><td>${sign(y-x)}</td></tr>`;
    }).join('')}</tbody></table>`;
}
function compare(){
  const {a,b,group,left,right,pair:p}=current();
  const prob=p.p<0.0001?'< 0.0001':'= '+p.p.toFixed(4);
  $('scopeCaption').textContent=`${labels[group]} ${right.planned} 题 · ${version(a)} → ${version(b)} · 净增 ${sign(p.gains-p.losses)} 题 · p ${prob}`;
  $('paired').innerHTML=Object.entries(results).slice(1).map(([k,title]) =>
    `<button type="button" data-result="${k}" aria-pressed="${$('result').value===k}">${title}<b class="${tone(k)}">${p[k]}</b></button>`
  ).join('');
  $('usage').innerHTML=comparison(a,b,left,right,[
    ['requests','全链路请求'],['service_requests','客服请求'],['turns','对话轮数'],
    ['tokens','全链路 Token'],['input_tokens','输入 Token'],['output_tokens','输出 Token'],
    ['service_tokens','客服 Token'],[r=>r.service_requests/(r.planned||1),'每题客服请求'],
    [r=>r.service_tokens/(r.planned||1),'每题客服 Token'],['db_matches','数据库匹配题数'],['tool_errors','工具错误']
  ]);
  $('writes').innerHTML=comparison(a,b,left,right,[
    ['written','实际写入笔数'],['matched','匹配写入笔数'],['unmatched','未匹配笔数'],
    ['approved_without_commit','同轮批准未执行笔数'],['approved_never_committed','整场未执行笔数'],
    ['no_preview','无预览题数'],['no_display','未展示预览题数'],['flagged_tasks','写入告警题数'],
    ['aborted','中止题数'],['invalid','无效题数'],['reference_errors','参考异常题数']
  ]);
}
function diagnostics(){
  const b=$('candidate').value,a='full76',mode=$('mode').value;
  const d=DATA.progress[b];
  $('traceCaption').textContent=`固定比较 V7.6 与 ${version(b)} 的 61 道目标题，独立于上方分析范围`;
  $('modeLabel').hidden=!d;
  if (!d){
    $('progress').innerHTML=`<p class="panel empty">未提供 ${version(b)} 的完整追问诊断。</p>`;
    return;
  }
  const left=d[a],right=d[b];
  const reply=comparison(a,b,left[mode],right[mode],[
    ['turns','用户回复轮数'],['model_turns','调用模型轮数'],['model_calls','模型调用次数'],
    ['replan_turns','重新规划轮数'],['repeat_question','重复同一追问轮数'],['accepted_turns','采纳意图轮数'],
    ['new_task_turns','出现新任务轮数'],['writes','当轮写入笔数'],['handoffs','当轮转人工次数']
  ]);
  const complete=comparison(a,b,left,right,[
    ['prompt_cases','发生追问题数'],['reply_cases','紧邻回复题数'],['write_cases_since_reply','首次回复起有写入题数'],
    ['handoff_cases_since_reply','首次回复起转人工题数'],['write_cases','全程有写入题数'],['handoff_cases','全程转人工题数'],
    ['model_calls','全程规划与语义调用'],['plan_requests','费用记录中的规划请求'],['request_gap','调用数不一致题数']
  ]);
  $('progress').innerHTML=`<div class="grid">
    <section class="panel"><div class="top"><h3>${mode==='reply'?'所有紧邻回复':'每题首次回复'}</h3></div>
    <div class="scroll">${reply}</div>
    <p class="note">只取收集信息或处理冲突后紧邻的非空用户回复。重复追问指规范化后两轮助手问句全文相同。采纳含本地处理，可能是对已有任务的更新。</p></section>
    <section class="panel"><div class="top"><h3>目标组整场记录</h3></div>
    <div class="scroll">${complete}</div>
    <p class="note">调用计规划与语义尝试，额外参数选择不计重规划。V7.6 在紧邻回复时再次规划即计入，V8 依重规划标记计。写入与转人工均以实际事件计。</p></section>
    </div>`;
}
function outcome(row,a,b){
  return row[b].success ? (row[a].success?'both_pass':'gains') : (row[a].success?'losses':'both_fail');
}
function details(){
  const {a,b,group,right}=current();
  const query=$('query').value.trim(),result=$('result').value,state=$('state').value;
  const rows=DATA.cases.filter(row=>{
    if (group==='focus'?!row.focus:group==='nonfocus'?row.focus:group!=='all'&&row.group!==group) return false;
    if (query && (!/^\d+$/.test(query)||row.task!==Number(query))) return false;
    if (result!=='all' && result!==outcome(row,a,b)) return false;
    const r=row[b];
    const choices={all:true,pass:r.success,fail:!r.success,error:row.error,invalid:!r.valid};
    return Object.hasOwn(choices,state)?choices[state]:Boolean(r[state]);
  });
  const pages=Math.max(1,Math.ceil(rows.length/pagesize));
  page=Math.max(0,Math.min(page,pages-1));
  $('prev').disabled=page===0;
  $('next').disabled=page===pages-1;
  $('found').textContent=`${labels[group]} · 筛选出 ${rows.length} / ${right.planned} 题 · ${version(a)} → ${version(b)}`;
  $('pageLabel').textContent=`第 ${page+1} / ${pages} 页`;
  $('detailHead').innerHTML=`<tr><th>题号</th><th>目标组</th><th>配对结果</th><th>${version(a)}</th>
    <th>${version(b)}</th><th>匹配 / 参考</th><th>写入</th><th>轮数</th><th>请求</th><th>Token</th><th>标记</th></tr>`;
  const status=r=>!r.valid?'无效':r.aborted?'中止':r.success?'通过':'未通过';
  $('detailBody').innerHTML=rows.slice(page*pagesize,(page+1)*pagesize).map(row=>{
    const r=row[b],k=outcome(row,a,b);
    const flags=[row.error&&'参考异常',r.no_preview&&'无预览',r.flag&&'写入告警',
      r.unmatched&&'未匹配',r.approved_without_commit&&'同轮未执行'].filter(Boolean).join(' · ');
    return `<tr><th>#${row.task}</th><td>${row.focus?'是':'—'}</td>
      <td><span class="tag ${tone(k)}">${results[k]}</span></td>
      <td>${status(row[a])}</td><td>${status(r)}</td><td>${r.matched} / ${row.refs}</td>
      <td>${r.written}</td><td>${r.turns}</td><td>${r.requests}</td><td>${fmt(r.tokens)}</td>
      <td class="muted">${flags||'—'}</td></tr>`;
  }).join('') || '<tr><td colspan="11" class="empty">没有符合条件的任务，请调整筛选条件。</td></tr>';
}
function breakdown(){
  const {b}=current();
  const parts=DATA.funnel && DATA.funnel[b];
  if (!parts) return;
  const buckets=[
    ['严格通过','success'],['未生成预览','no_preview'],['预览后未提交','preview_no_commit'],
    ['提交参数不匹配','parameter_mismatch'],['操作类型或目标不同','kind_difference','order_difference','other_scope_difference','wrong_owner','ambiguous_same_scope'],
    ['缺少提交','missing_commit'],['额外提交','extra_commit','no_reference_extra_write'],
    ['提交匹配但库不同','all_matched_db_different','no_reference_db_different'],
    ['数据库匹配仍未通过','db_pass_invalid_or_aborted','db_pass_nl_failed','db_pass_nl_unknown']
  ];
  const tiles=buckets.map(([label,...ids])=>{
    const tasks=ids.flatMap(k=>parts[k]||[]).sort((a,b)=>a-b);
    if(!tasks.length) return '';
    return '<details><summary><b>'+tasks.length+'</b>'+label+'</summary><p>#'+tasks.join(' · #')+'</p></details>';
  }).join('');
  $('funnel').hidden=false;
  $('funnel').innerHTML='<div class="heading"><div><h2>这 61 道题最后怎样了</h2><p>'+version(b)+' · 固定选取 V7.6 已绑定参考账户却无预览的 61 题，每题归入一类。展开可查看题号。</p></div></div><div class="causes">'+tiles+'</div>';
}
function refresh(){
  page=0;
  $('caseScope').value=$('scope').value;
  overview();compare();diagnostics();breakdown();details();
}
function clearFilters(){
  $('result').value=$('state').value='all';
  $('query').value='';
}
for (const id of ['candidate','baseline','scope']) $(id).addEventListener('change',refresh);
$('mode').addEventListener('change',diagnostics);
$('caseScope').addEventListener('change',()=>{$('scope').value=$('caseScope').value;refresh()});
$('groups').addEventListener('click',event=>{
  const button=event.target.closest('button[data-group]');
  if (button){
    $('scope').value=button.dataset.group;
    refresh();$('compare').scrollIntoView();
  }
});
$('paired').addEventListener('click',event=>{
  const button=event.target.closest('button[data-result]');
  if (button){
    clearFilters();$('result').value=button.dataset.result;
    page=0;compare();details();$('cases').scrollIntoView();
  }
});
$('query').addEventListener('input',()=>{page=0;details()});
$('result').addEventListener('change',()=>{page=0;compare();details()});
$('state').addEventListener('change',()=>{page=0;details()});
$('prev').addEventListener('click',()=>{page--;details()});
$('next').addEventListener('click',()=>{page++;details()});
$('reset').addEventListener('click',()=>{clearFilters();$('scope').value='all';refresh()});
refresh();
"""


if __name__ == "__main__":
    raise SystemExit(main())
