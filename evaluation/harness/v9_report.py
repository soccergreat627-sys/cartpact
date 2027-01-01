"""Render a self-contained Chinese dashboard from a verified V9 Retail audit."""
from __future__ import annotations

import argparse
from base64 import b64encode
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
import re

from . import v7_compare, v8_funnel, v8_parity, v8_report, v9_audit
from .plan_audit import require
from .service_report import ENDINGS


BASE = v9_audit.BASE
GROUPS = ("all", "multi", "focus", "one", "zero", "nonfocus")
METER = ("verified_trials", "ok", "rate_limited", "other_rejected", "unfinished", "held_tokens")
FIELDS = (*v8_report.DETAIL, "db", "nl", "stop", "service_requests", "service_tokens",
          "tool_errors", "wrong_owner_writes", "writes_without_approval", "no_display")


def _wilson(success, count):
    """Descriptive 95% Wilson interval for a single rate, not a paired effect."""
    z = 1.959963984540054
    p = success / count
    center = p + z*z / (2*count)
    radius = z * sqrt((p*(1-p) + z*z/(4*count)) / count)
    scale = 1 + z*z/count
    return [max(0, (center-radius)/scale), min(1, (center+radius)/scale)]


def _case(row, names):
    task, refs = v8_report._number(row["task"]), v8_report._number(row["refs"])
    group = v7_compare.GROUPS[min(2, refs)]
    require(row["group"] == group and type(row["focus"]) is bool and (refs or not row["focus"]),
            "Invalid task group")
    item = dict(task=task, refs=refs, focus=row["focus"], group=group, error=row["reference_error"])
    for name in names:
        r = row[name]
        require(all(type(r[k]) is bool for k in v8_report.FLAGS) and r["reference_error"] is item["error"],
                "Invalid status")
        v8_report._counts(r, [k for k in v7_compare.SUMS if k not in v8_report.FLAGS])
        require(r["db"] in ("pass", "fail") and r["nl"] in ("na", "pass", "fail", "unknown")
                and r["stop"] in ENDINGS and r["success"] is (
                    r["valid"] and not r["aborted"] and r["db"] == "pass" and r["nl"] in ("pass", "na")),
                "Unreconciled strict score")
        require(r["service_requests"] <= r["requests"] and
                r["tokens"] == r["input_tokens"] + r["output_tokens"] and
                r["service_tokens"] == r["service_input_tokens"] + r["service_output_tokens"] <= r["tokens"],
                "Unreconciled usage")
        item[name] = {k: r[k] for k in FIELDS}
    return item


def _block(raw, rows, names):
    actual = v7_compare._block(rows, names)
    require(raw["paired"] == actual["paired"], "Changed paired outcomes")
    for name, total in actual["summary"].items():
        v9_audit._extend(total, rows, name)
        require(raw["summary"][name] == total, "Changed summary")
        safety = v9_audit._safety(rows, name)
        require(raw["safety"][name] == safety, "Changed safety counts")
        total["risk"] = safety["affected_tasks"]
        total["interval"] = _wilson(total["success"], total["planned"])
    return actual


def _partitions(report, index, name):
    """Use fixed labels only and join the two mutually exclusive explanations by task."""
    for key, module in (("funnel", v8_funnel), ("parity", v8_parity)):
        source = report[key][name]["all"]
        parts = source["partition_ids"]
        require(set(parts) == set(module.PARTITION)
                and sorted(v8_report._number(i) for ids in parts.values() for i in ids) == sorted(index),
                "Unexpected failure partition")
        for reason, ids in parts.items():
            require(source["partition"][reason] == len(ids), "Changed breakdown")
            for task in ids:
                entry = index[task][name]
                require(entry["success"] == (reason == "success"), "Incorrect success partition")
                entry[key] = reason
    eligible = report["parity"][name]["all"]["task_ids"]["only_subcent_eligible"]
    require(len(set(eligible)) == len(eligible) and set(eligible) <= index.keys(), "Bad replay cohort")
    alarms = set(report["safety"][name]["affected_ids"])
    for task, item in index.items():
        entry = item[name]
        entry["risk"] = task in alarms
        entry["rounding"] = task in eligible
        require(entry["rounding"] is (entry["parity"] == "only_subcent_eligible"), "Changed replay result")


def dashboard(report):
    """Check the frozen cohorts and recompute every displayed score before projection."""
    names = list(report["summary"])
    require(report["version"] == 1 and len(names) >= 2 and names[0] == BASE
            and all(re.fullmatch(r"full9[0-9]+", k) for k in names[1:]), "Expected a full V9 audit")
    settings = report["settings"]
    require(settings["model"] == "glm-4-flashx-250414" and settings["trials"] == 1 and
            settings["dialogue_limit"] == 24 and settings["parallel"] == 5, "Unexpected evaluation contract")
    rows = report["cases"]
    cases = [_case(r, names) for r in rows]
    require([r["task"] for r in cases] == list(range(v7_compare.TASK_COUNT)), "Incomplete cases")
    focus = [r["task"] for r in cases if r["focus"]]
    require(len(focus) == v9_audit.FOCUS_COUNT and focus == report["focus_ids"], "Changed cohort")
    scopes = {"all": _block(report, rows, names)}
    for group in GROUPS[1:]:
        if group in ("focus", "nonfocus"):
            selected = [r for r in rows if r["focus"] == (group == "focus")]
        else:
            selected = [r for r in rows if r["group"] == group]
            require((len(selected), sum(r["refs"] for r in selected)) == v9_audit.SPLIT[group],
                    "Unexpected task split")
        scopes[group] = _block(report["groups"][group], selected, names)
    index = {r["task"]: r for r in cases}
    meter = {}
    for name in names:
        total = scopes["all"]["summary"][name]
        meter[name] = v8_report._counts(report["meter"][name], METER)
        require(meter[name]["verified_trials"] == total["planned"] and meter[name]["ok"] == total["requests"],
                "Unverified usage")
        _partitions(report, index, name)
    return dict(names=names, scopes=scopes, cases=cases, meter=meter,
                endings={k: ENDINGS[k] for k in sorted({c[n]["stop"] for c in cases for n in names})})


def render(report):
    payload = json.dumps(dashboard(report), allow_nan=False, ensure_ascii=True, separators=(",", ":"))
    script = "const DATA=" + payload.replace("<", "\\u003c") + ";\n" + JS
    digest = b64encode(sha256(script.encode("utf-8")).digest()).decode("ascii")
    return HTML.replace("@DIGEST@", digest).replace("@STYLE@", CSS).replace("@SCRIPT@", script)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=Path("reports/archive/plan-v9-full.json"))
    parser.add_argument("--out", type=Path, default=Path("reports/archive/plan-v9.html"))
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".html" or args.out.exists():
        parser.error("Choose a new HTML path")
    try:
        content = render(json.loads(args.report.read_text(encoding="utf-8-sig")))
        with args.out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        parser.error("Check the full offline V9 audit and output path")
    print("rendered", sha256(content.encode("utf-8")).hexdigest())
    return 0


HTML = """<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-@DIGEST@'; base-uri 'none'; form-action 'none'">
<title>CartPact · τ² Retail 评测</title><style>@STYLE@</style></head>
<body><main>
<header><div class="brand"><svg width="32" height="32" viewBox="0 0 32 32" aria-hidden="true">
<rect width="32" height="32" rx="9" fill="#114e49"/><path d="M6 13h11l4-7M26 19H15l-4 7" stroke="#8cf4c5" stroke-width="3" fill="none"/>
<path d="m7 22 8-16M17 26l8-16" stroke="white" stroke-width="2.2" fill="none"/></svg>CartPact</div>
<nav><a href="#board">版本</a><a href="#compare">对照</a><a href="#cases">逐题</a></nav></header>
<section id="board">
<div class="eyebrow">τ² BENCH &nbsp; / &nbsp; RETAIL</div>
<h1>订单任务评测</h1>
<p class="contract"><span>glm-4-flashx-250414</span><span>114 题 · 每题 1 次 · 上限 24 轮 · 并发 5</span></p>
<div class="box overview" id="versions"></div>
<p class="note">严格通过要求对话有效且正常结束，数据库和适用的自然语言判分均通过。中止、无效及参考异常均保留在分母内。</p>
</section>
<section id="compare">
<div class="heading"><div><div class="eyebrow">01 &nbsp; / &nbsp; PAIRED RESULTS</div><h2>逐题配对</h2></div>
<div class="controls"><label>对照<select id="before"></select></label>
<button type="button" id="swap" aria-label="交换对照与评估版本" title="交换版本">⇄</button>
<label>评估<select id="after"></select></label></div></div>
<div id="tabs" class="tabs" role="group" aria-label="题目分组"></div>
<p id="scopeNote"></p>
<div class="grid">
<article class="box dark" id="pair"></article>
<article class="box" id="operations"></article>
</div>
<p class="note">95% Wilson 区间描述单个比例。双侧精确 McNemar 检验只用得失题数，未校正多重比较。每题只跑一次，无法估计同题反复运行的稳定性。</p>
</section>
<section id="analysis">
<div class="eyebrow">02 &nbsp; / &nbsp; DIAGNOSIS</div><h2>失败分布与运行开销</h2>
<p id="scopeCaption"></p>
<div class="grid">
<article class="box" id="reasons"></article>
<article class="box" id="cost"></article>
</div>
<article class="box" id="risk"></article>
</section>
<section id="cases">
<div class="heading"><div><div class="eyebrow">03 &nbsp; / &nbsp; TRIALS</div><h2>逐题核查</h2></div>
<p id="hit" aria-live="polite"></p></div>
<div id="filters" class="filters">
<label>题组<select id="scope"></select></label>
<label>配对结果<select id="outcome"></select></label>
<label>评估版状态<select id="state"></select></label>
<label>主因<select id="reason"></select></label>
<label>题号<input id="task" placeholder="如 0 或 42" inputmode="numeric" type="search" autocomplete="off"></label>
<button id="reset">重置</button></div>
<div class="box list" id="rows"></div>
<div class="pager"><button id="prev">上一页</button><span id="pages"></span><button id="next">下一页</button></div>
<p class="note">点击一行展开对照。操作列依次为命中笔数、参考笔数、实际写入笔数。题号沿用数据集原始编号，从 0 开始。</p>
</section>
<footer>CartPact &nbsp; / &nbsp; τ² Retail &nbsp; · &nbsp; 本地离线报告</footer>
<noscript>请启用浏览器 JavaScript 以查看配对和逐题结果。</noscript>
</main><script>@SCRIPT@</script></body></html>"""


CSS = """
*{box-sizing:border-box}html{scroll-padding-top:16px}body{margin:0;background:#f4f5f1;color:#193633;font:15px/1.56 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums;--t:#086856;--neg:#ad4027;--grey:#556b68;--line:#dce3df;--lite:#ecf5f0}
main{max-width:1240px;width:92%;margin:auto;padding-bottom:32px}header,.heading,.brand,nav,.controls,.pager,.row,.split{display:flex;align-items:center}
header,.heading,.row,.split{justify-content:space-between;gap:12px}header{height:74px;border-bottom:1px solid #cbd6d1}.brand{gap:10px;font-size:21px;font-weight:700;letter-spacing:-.6px}nav{gap:26px}a{color:var(--t);text-decoration:none;font-weight:600}a:hover{text-decoration:underline}
section{margin-top:38px}h1,h2,h3,p{margin:0}h1{font-size:clamp(32px,4.4vw,48px);line-height:1.3;letter-spacing:-1.4px}h2{font-size:26px;line-height:1.4;letter-spacing:-.5px}h3{font-size:18px;margin-bottom:10px}p,.muted,.note,label,small{color:var(--grey)}p{margin-top:6px}small,.note,label{font-size:13px}.eyebrow{font:600 12px/2 Consolas,monospace;color:#287465;letter-spacing:1.6px}
button,input,select{color:inherit;background:#fff;border:1px solid #c8d5cf;font:inherit;border-radius:8px;padding:8px 12px;min-width:0;max-width:100%}
button,select,summary{cursor:pointer}button:hover:not(:disabled){border-color:var(--t);background:#eef7f2}button:disabled{opacity:.4;cursor:default}button:focus-visible,summary:focus-visible,select:focus-visible,input:focus-visible{outline:3px solid #d69421;outline-offset:2px}
.box{border:1px solid var(--line);border-radius:17px;background:white;min-width:0;padding:23px}.overview,.grid,#risk{margin-top:16px}.overview,.list{padding:0;overflow:hidden}
.version{display:grid;grid-template-columns:1.08fr 2.1fr 1fr 1fr 1fr 1.1fr .8fr;align-items:center;gap:12px;padding:14px 22px}
.version+.version,.item+.item,.tr+.tr{border-top:1px solid var(--line)}
.vhead,.labels{background:#e8ede8;color:#425b56;font-size:13px;font-weight:600}.version.pick{box-shadow:inset 4px 0 var(--t);background:#f2faf6}.version b{font-size:21px;letter-spacing:-.4px}.version span,.version small{display:block}.version button{color:var(--t);font-weight:650;padding:6px 9px}.version button[aria-pressed=true],.tabs button[aria-pressed=true]{background:var(--t);border-color:var(--t);color:#fff}.version .mobile{display:none}
.track{height:7px;border-radius:8px;background:#dfe9e3;overflow:hidden;display:flex}.track i{display:block;background:#198571}.version .track{margin-top:6px}.controls{gap:9px;align-items:end}label{display:grid;gap:3px}label select,label input,.controls button,.filters button{font-size:14px;height:40px;color:#183e35}.tabs{display:flex;gap:7px;flex-wrap:wrap;margin:14px 0 9px}.tabs button{font-size:14px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:16px;align-items:stretch}
.contract{display:flex;gap:2px 20px;flex-wrap:wrap}.dark .measure .big{color:white}
.dark{background:#103c39;border-color:#103c39;color:#fff}.dark p,.dark small,.dark .muted{color:#c1d8d2}
.big{font-size:clamp(33px,4vw,46px);font-weight:650;letter-spacing:-1.1px;line-height:1.3}.delta{color:#88f5c4;font-size:17px;font-weight:600}.dark .loss{color:#ffb59d}
.pairs{display:grid;grid-template-columns:repeat(4,1fr);gap:7px;margin:18px 0 14px}
.pairs button{color:white;background:#1b4c48;border-color:#3e6662;padding:9px 5px;font-size:13px}
.pairs button:hover:not(:disabled){background:#296560;border-color:#9fdac6}.pairs strong{display:block;font-size:24px}.pairs .gain strong{color:#88f5c4}.pairs .loss strong{color:#ffb59d}
.paired-note{border-top:1px solid #37605c;padding-top:12px;font-size:13px}.measure{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap}.measure .big,.good{color:var(--t)}.bad{color:var(--neg)}.stack{height:13px;margin:14px 0 9px}.stack .part{background:#dfaa55}.stack .none{background:#c7d5d2}
.keys{display:flex;gap:6px 18px;flex-wrap:wrap;font-size:14px}.keys i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:5px}.keys i.full{background:#198571}.keys i.part{background:#dfaa55}.keys i.none{background:#c7d5d2}
.tr{display:grid;grid-template-columns:minmax(0,1.2fr) 1fr 1fr;align-items:center;gap:6px;padding:7px 0;font-size:14px}.tr span:not(:first-child){text-align:right}.tr.hd{font-size:13px;color:var(--grey)}.tr span:last-child{font-weight:600}.compact{margin-top:10px}.causes{margin:12px 0}.cause{display:grid;grid-template-columns:1.4fr 1fr 2.2em;align-items:center;gap:8px;width:100%;border:0;text-align:left;font-size:14px;padding:6px}.cause b{text-align:right}.cause .track{height:9px}.cause i{background:#477d74}.chip{border-radius:6px;background:#edf2ef;color:#415f58;padding:3px 7px;display:inline-block;font-size:13px}.chip.gain{background:#d8f4e6;color:#075f4d}.chip.loss{background:#fff0e8;color:#9e361e}
#risk{display:grid;grid-template-columns:.85fr 1.15fr 1fr;gap:20px}#risk p{font-size:14px}.metric{font-size:26px;font-weight:650;line-height:1.5}.filters{display:grid;grid-template-columns:1fr 1.05fr 1.2fr 1.5fr .85fr auto;gap:10px;align-items:end;margin:16px 0}.filters label{min-width:0}
.trial{display:grid;grid-template-columns:.65fr 1.15fr .95fr 1.1fr .95fr 1.15fr 2.15fr;align-items:center;gap:12px;padding:12px 20px;font-size:14px}
summary{list-style:none}summary::-webkit-details-marker{display:none}summary:hover,details[open] summary{background:#f1f7f4}.trial b{font-size:15px}.trial b:before{content:"＋";color:var(--grey);margin-right:6px}details[open] .trial b:before{content:"−"}.more{padding:14px 25px 18px;display:grid;grid-template-columns:1fr 1fr;gap:14px}.more p{font-size:14px}.empty{text-align:center;padding:30px}.pager{justify-content:center;gap:18px;margin:14px auto}footer{margin-top:38px;color:var(--grey);padding-top:17px;border-top:1px solid var(--line);font-size:13px}
@media(max-width:960px){.vhead,.version .mobile~small.hide{display:none}.version:not(.vhead){grid-template-columns:1.1fr 1.7fr .85fr 1fr;gap:10px 14px}.version .mobile{display:block}.version button{grid-column:4}.grid{grid-template-columns:1fr}.filters{grid-template-columns:repeat(3,minmax(0,1fr))}.trial{gap:8px;padding:11px 13px;grid-template-columns:.8fr 1fr 1.1fr 1fr 1fr 1.15fr 1.6fr}#risk{grid-template-columns:1fr 1fr}#risk>div:last-child{grid-column:1/-1}}
@media(max-width:680px){body{font-size:14px}main{width:92%}header{height:60px}nav{gap:12px}.brand{font-size:18px;gap:6px}.brand svg{width:27px}section{margin-top:26px}.heading,.split{align-items:flex-start;flex-direction:column;gap:8px}.box{padding:16px}.overview,.list{padding:0}.version:not(.vhead){grid-template-columns:1fr 1.45fr;gap:10px;padding:15px}.version button{grid-column:1/-1}.version b{font-size:19px}.controls{width:100%}.controls label{flex:1}.controls select{width:100%}.tabs button{padding:7px 10px}.pairs{grid-template-columns:1fr 1fr}.paired-note{line-height:1.7}.tr{font-size:13px}.metric{font-size:24px}#risk{grid-template-columns:1fr;gap:12px}.filters{grid-template-columns:repeat(2,minmax(0,1fr))}.trial{grid-template-columns:.9fr 1.3fr 1.2fr;gap:8px;font-size:13px}.trial.labels{display:none}.trial span:nth-child(7){grid-column:1/-1;color:var(--grey)}.trial span:nth-child(4):before{content:"命中 ";color:var(--grey)}.trial span:nth-child(5):before{content:"调用 ";color:var(--grey)}.trial span:nth-child(6):after{content:" tok";color:var(--grey)}.more{grid-template-columns:1fr;padding:12px 16px}.cause{grid-template-columns:1.5fr .7fr 2em}.note{font-size:12px}}
@media print{nav,.controls,.tabs,.filters,.pager,button:not(.cause){display:none}main{width:100%}.box{break-inside:avoid}.dark,.dark *{color:#193633!important;background:white}.grid{grid-template-columns:1fr}}
"""


JS = r"""
'use strict';
const $ = id => document.getElementById(id);
const names = DATA.names, groups = DATA.scopes;
const fmt = n => n.toLocaleString('en-US'), pct = n => n===null ? '—' : (100*n).toFixed(1)+'%';
const title = n => 'V'+n[4]+'.'+n.slice(5);
const labels={all:'全部',multi:'多写入',focus:'重点题',one:'单写入',zero:'无参考写入',nonfocus:'其余题'};
const outcomes={all:'全部结果',gains:'新增通过',losses:'退步',both_pass:'均通过',both_fail:'均失败'};
const reasons={success:'通过',db_pass_invalid_or_aborted:'数据库一致，运行无效或中止',
 db_pass_nl_failed:'数据库一致，自然语言未过',db_pass_nl_unknown:'数据库一致，缺少语言判分',
 no_reference_extra_write:'无参考写入却写入',no_reference_db_different:'无参考写入且数据库不同',
 no_preview:'未生成预览',preview_no_commit:'已预览但未写入',all_matched_db_different:'全部命中，数据库仍不同',
 extra_commit:'全部命中但额外写入',wrong_owner:'账户不符',parameter_mismatch:'参数不符',
 ambiguous_same_scope:'同一范围内配对不唯一',kind_difference:'操作类型不符',order_difference:'订单不符',
 other_scope_difference:'其他范围偏差',missing_commit:'缺少写入'};
const states={all:'全部状态',failed:'未通过',success:'通过',no_preview:'未生成预览',partial:'部分命中',
 exact:'全部命中且无多写',extra:'含未匹配写入',risk:'写入告警',unapproved:'批准后同轮未执行',invalid:'无效',
 aborted:'中止',reference:'参考异常',db_fail:'数据库不同',nl_fail:'自然语言未过',rounding:'仅亚分尾差且其余条件满足'};
const mark={pass:'通过',fail:'未过',na:'不适用',unknown:'未知'};
const options = obj => Object.entries(obj).map(([k,v])=>`<option value="${k}">${v}</option>`).join('');
const choices=Object.fromEntries(names.map(n=>[n,title(n)+' · '+n]));
const scopeLabels=Object.fromEntries(Object.keys(labels).map(k=>[k,labels[k]+' '+groups[k].summary[names[0]].planned]));
$('scope').innerHTML=options(scopeLabels);
$('before').innerHTML=$('after').innerHTML=options(choices);
$('after').value=names.at(-1);
$('outcome').innerHTML=options(outcomes);
$('state').innerHTML=options(states);
$('reason').innerHTML=options({all:'全部主因',...reasons});
let page=0;
const pageSize=12, scope=()=>$('scope').value, before=()=>$('before').value, after=()=>$('after').value;
const subset = (c,k) => k==='all' || (k==='focus'?c.focus:k==='nonfocus'?!c.focus:c.group===k);
function result(c){
  const a=c[before()].success,b=c[after()].success;
  return a===b ? (a?'both_pass':'both_fail') : b?'gains':'losses';
}
function track(n,total){
  return `<div class="track" aria-hidden="true"><i style="width:${total?n*100/total:0}%"></i></div>`;
}
function table(a,b,fields){
  return `<div class="compact"><div class="tr hd"><span>指标</span><span>${title(a)}</span><span>${title(b)}</span></div>`+
   fields.map(([label,f])=>`<div class="tr"><span>${label}</span>${[a,b].map(n=>{
    const s=groups[scope()].summary[n];
    return '<span>'+(typeof f==='function'?f(s):fmt(s[f]))+'</span>';
   }).join('')}</div>`).join('')+'</div>';
}
function board(){
  const heading=['版本','严格通过率','多写入通过','多写入命中','重点题通过','总 Token','对照分析'];
  $('versions').innerHTML='<div class="version vhead">'+heading.map(k=>'<span>'+k+'</span>').join('')+'</div>'+
   names.map(n=>{
    const s=groups.all.summary[n],m=groups.multi.summary[n],f=groups.focus.summary[n],pick=n===after();
    const fraction=(k,a,b)=>`<span><small class="mobile">${heading[k]}</small><b>${a}</b> / ${b}</span>`;
    return `<div class="version ${pick?'pick':''}"><span><b>${title(n)}</b><small>${n}${n===before()?' · 对照':''}</small></span>
     <span><small class="mobile">严格通过率</small><b>${pct(s.success_per_planned)}</b> &nbsp; ${s.success} / ${s.planned}${track(s.success,s.planned)}</span>
     ${fraction(2,m.success,m.planned)}${fraction(3,m.matched,m.reference_operations)}${fraction(4,f.success,f.planned)}
     <span><small class="mobile">总 Token</small>${fmt(s.tokens)}<small>${fmt(s.requests)} 次调用</small></span>
     <button data-version="${n}" aria-pressed="${pick}">${pick?'评估中':'选为评估'}</button></div>`;
   }).join('');
}
function compare(a,b,k,sa,sb){
  $('tabs').innerHTML=Object.entries(scopeLabels).map(([key,v])=>
   `<button data-group="${key}" aria-pressed="${k===key}">${v}</button>`).join('');
  $('scopeNote').textContent='重点题固定为 V7.6 已识别参考账户却未生成预览的 61 题。多写入指至少 2 笔参考操作，两组有重叠。';
  $('scopeCaption').textContent=scopeLabels[k]+' 题 · '+title(a)+' → '+title(b)+' · 主因和风险按评估版统计。';
  const direct=groups[k].paired[a+'_vs_'+b],p=direct||groups[k].paired[b+'_vs_'+a];
  const gains=direct?p.gains:p.losses,losses=direct?p.losses:p.gains,delta=gains-losses;
  const signed=n=>n>0?'+'+n:String(n),sign=delta<0?'loss':'gain';
  const ci=s=>s.interval.map(pct).join(' – ');
  const pg=p.p<.0001?'p < 0.0001':'p = '+p.p.toFixed(4);
  $('pair').innerHTML=`<h3>${title(a)} → ${title(b)} &nbsp; · &nbsp; ${scopeLabels[k]} 题</h3>
    <div class="measure"><div class="big">${pct(sb.success_per_planned)}</div><span class="delta ${sign}">${signed((100*delta/sb.planned).toFixed(1))} 个百分点</span></div>
    <p>通过 ${sa.success} → ${sb.success} 题，净变化 ${signed(delta)} 题</p>
    <div class="pairs">${[['gains',gains,'gain'],['losses',losses,'loss'],['both_pass',p.both_pass,''],['both_fail',p.both_fail,'']].map(([key,tone,cls])=>
      `<button class="${cls}" data-outcome="${key}"><strong>${tone}</strong>${outcomes[key]}</button>`).join('')}</div>
    <p class="paired-note">双侧精确检验 &nbsp; ${pg} &nbsp; · &nbsp; ${p.p<.05?'未校正 p 值低于 0.05':'当前差异未达到 0.05 阈值'}<br>
    95% 区间 &nbsp; ${title(a)} &nbsp; ${ci(sa)}<br>95% 区间 &nbsp; ${title(b)} &nbsp; ${ci(sb)}</p>`;
  const n=sb.all_matched+sb.partially_matched+sb.no_match;
  const stacks=[['full','全命中',sb.all_matched],['part','部分命中',sb.partially_matched],['none','未命中',sb.no_match]];
  const dist=n?`<div class="track stack">${stacks.map(([cls,_,t])=>`<i class="${cls}" style="width:${100*t/n}%"></i>`).join('')}</div>
    <div class="keys">${stacks.map(([cls,label,t])=>`<span><i class="${cls}"></i>${label} ${t} 题</span>`).join('')}</div>`:'<p>该组不要求写入。实际写入全部计为未匹配。</p>';
  $('operations').innerHTML=`<h3>参考操作命中率 · ${title(b)}</h3>
    <div class="measure"><span class="big">${pct(sb.matched_rate)}</span><span>${sb.matched} / ${sb.reference_operations} 笔</span></div>
    ${dist}${table(a,b,[['命中 / 参考',s=>s.matched+' / '+s.reference_operations],['实际 / 未匹配',s=>s.written+' / '+s.unmatched],
     ['漏掉的参考操作','unmatched_reference_operations'],['全命中且无多写','exact_task'],['未生成预览','no_preview']])}
    <p class="note">全命中允许额外写入。按账户、操作、参数和次数比对，替代路径也可能被计为未匹配。</p>`;
}
function diagnosis(a,b,k,s,rows){
  const failures=rows.filter(c=>!c[b].success),buckets={};
  for(const c of failures){const r=c[b].funnel;buckets[r]=(buckets[r]||0)+1}
  const bars=Object.entries(buckets).sort((x,y)=>y[1]-x[1]).map(([key,n])=>
   `<button class="cause" data-reason="${key}"><span>${reasons[key]}</span>${track(n,s.failed)}<b>${n}</b></button>`).join('');
  const round=rows.filter(c=>c[b].rounding).length,unverified=rows.filter(c=>c[b].parity==='replay_unverified').length;
  $('reasons').innerHTML=`<div class="row"><h3>未通过的 ${s.failed} 题</h3><small>点击查看题号</small></div>
   <p class="note">每题只按优先级归入一个主因，横条表示占失败题的比重。</p><div class="causes">${bars||'<p>该组全部通过。</p>'}</div>
   <p class="note">金额重放中，${round} 题仅存在小于一分的尾差且其余通过条件满足。${unverified} 题重放未核实。两者都沿用原分。</p>`;
  const sa=groups[k].summary[a], change=sa.tokens?(s.tokens/sa.tokens-1)*100:null;
  const meter=DATA.meter[b];
  $('cost').innerHTML=`<h3>调用与 Token</h3><div class="measure"><b class="metric">${fmt(s.tokens)}</b>
    <span class="muted">${change===null?'':('比对照 '+(change>0?'+':'')+change.toFixed(1)+'%')}</span></div>
    ${table(a,b,[['总调用次数','requests'],['客服调用次数','service_requests'],['总输入','input_tokens'],['总输出','output_tokens'],
      ['客服 Token','service_tokens'],['每题 Token',x=>fmt(Math.round(x.tokens/x.planned))],['每通过题 Token',x=>x.success?fmt(Math.round(x.tokens/x.success)):'—'],
      ['会话总轮数','turns'],['工具错误','tool_errors']])}
    <p class="note">总量含客服、模拟用户和裁判。每通过题用全组消耗除以通过数。未按单价换算费用。</p>
    <p class="note">${title(b)} 全批次已核对 ${fmt(meter.ok)} 次成功调用。限流 ${meter.rate_limited} 次，其他拒绝 ${meter.other_rejected} 次，未完成预留 ${meter.unfinished} 次，保留 ${fmt(meter.held_tokens)} Token。</p>`;
  const stop=Object.entries(s.terminations).sort((x,y)=>y[1]-x[1]).map(([key,n])=>DATA.endings[key]+' '+n).join(' · ');
  $('risk').innerHTML=`<div><h3>严格判分</h3><div class="metric">${s.db_matches} / ${s.planned}</div>
    <p>数据库一致，其中 ${s.db_matches_nl_failed} 题自然语言未过。</p><p>自然语言通过 ${s.nl.pass||0}，未过 ${s.nl_failed}，不适用 ${s.nl.na||0}，未知 ${s.nl.unknown||0}。</p></div>
    <div><h3>写入风险</h3><div class="metric ${s.risk?'bad':'good'}">${s.risk} 题告警</div>
    <p>顺序或范围异常 ${s.flagged_writes} 笔，未确认 ${s.reported_unconfirmed} 笔，重复 ${s.reported_duplicate_operations} 笔，账户不符 ${s.wrong_owner_writes} 笔，无同轮批准 ${s.writes_without_approval} 笔。</p>
    <p>批准后同轮未执行 ${s.approved_without_commit} 次，整场未提交 ${s.approved_never_committed} 笔。</p></div>
    <div><h3>会话终止</h3><div class="metric">${s.aborted} 题中止</div><p>${stop}</p><p>无效 ${s.invalid} 题，参考异常 ${s.reference_errors} 题。标记可重叠。</p></div>`;
}
function accepts(c){
  const r=c[after()],q=$('task').value.trim().replace(/^#/,'');
  if(q && String(c.task)!==q)return false;
  if($('outcome').value!=='all'&&result(c)!==$('outcome').value)return false;
  if($('reason').value!=='all'&&r.funnel!==$('reason').value)return false;
  return {all:true,failed:!r.success,success:r.success,no_preview:r.no_preview,partial:r.matched>0&&r.matched<c.refs,
    exact:c.refs>0&&c.refs===r.matched&&r.written===c.refs,extra:r.unmatched>0,risk:r.risk,unapproved:r.approved_without_commit>0,
    invalid:!r.valid,aborted:r.aborted,reference:c.error,db_fail:r.db==='fail',nl_fail:r.nl==='fail',rounding:r.rounding}[$('state').value];
}
function details(c,n){
  const r=c[n],status=[r.risk?'写入告警':'',r.no_preview?'无预览':'',r.no_display?'未展示':'',r.rounding?'仅亚分尾差':'',!r.valid?'无效':'',r.aborted?'中止':''].filter(Boolean);
  return `<div><b>${title(n)} · ${reasons[r.funnel]}</b>
   <p>数据库${mark[r.db]}，自然语言${mark[r.nl]}，${DATA.endings[r.stop]}。${status.join(' · ')}</p>
   <p>命中 ${r.matched} / ${c.refs} 笔，写入 ${r.written} 笔，未匹配 ${r.unmatched} 笔，批准后同轮未执行 ${r.approved_without_commit} 次。</p>
   <p>${r.turns} 轮，${r.requests} 次调用，${fmt(r.tokens)} Token。客服 ${r.service_requests} 次，${fmt(r.service_tokens)} Token，工具错误 ${r.tool_errors} 次。</p></div>`;
}
function trials(){
  const rows=DATA.cases.filter(c=>subset(c,scope())&&accepts(c)),count=rows.length,last=Math.max(0,Math.ceil(count/pageSize)-1);
  page=Math.min(Math.max(0,page),last);
  $('hit').textContent=title(before())+' → '+title(after())+' · '+count+' 题';
  $('pages').textContent=(page+1)+' / '+(last+1);
  $('prev').disabled=!page;$('next').disabled=page===last;
  const head='<div class="trial labels"><span>题号</span><span>题组</span><span>配对</span><span>命中 / 参考 / 写入</span><span>调用</span><span>Token</span><span>评估版结果</span></div>';
  $('rows').innerHTML=count?head+rows.slice(page*pageSize,(page+1)*pageSize).map(c=>{
    const key=result(c),r=c[after()],cls=key==='gains'?'gain':key==='losses'?'loss':'';
    return `<details class="item"><summary class="trial"><b>${c.task}</b><span>${labels[c.group]}${c.focus?' · 重点':''}${c.error?' · 参考异常':''}</span>
      <span><span class="chip ${cls}">${outcomes[key]}</span></span><span>${r.matched} / ${c.refs} / ${r.written}</span>
      <span>${r.requests}</span><span>${fmt(r.tokens)}</span><span>${reasons[r.funnel]}${r.risk?' · 写入告警':''}</span></summary>
      <div class="more">${details(c,before())}${details(c,after())}</div></details>`;
  }).join(''):'<p class="empty">没有符合条件的题。请调整筛选条件。</p>';
}
function clearFilters(){
  $('outcome').value=$('reason').value=$('state').value='all';$('task').value='';page=0;
}
function refresh(){
  const a=before(),b=after(),k=scope(),s=groups[k].summary,rows=DATA.cases.filter(c=>subset(c,k));
  page=0;board();compare(a,b,k,s[a],s[b]);diagnosis(a,b,k,s[b],rows);trials();
}
for(const id of ['before','after']){
 const other=id==='before'?'after':'before';
 $(id).addEventListener('change',()=>{
   if(before()===after())$(other).value=names.find(n=>n!==$(id).value);
   refresh();
 });
}
$('swap').onclick=()=>{const a=before();$('before').value=after();$('after').value=a;refresh()};
$('versions').onclick=e=>{
 const target=e.target.closest('button[data-version]');
 if(target){const n=target.dataset.version;if(n===before())$('before').value=after();$('after').value=n;refresh()}
};
$('scope').onchange=refresh;
$('tabs').onclick=e=>{const t=e.target.closest('button');if(t){$('scope').value=t.dataset.group;clearFilters();refresh()}};
for(const [id,key] of [['pair','outcome'],['reasons','reason']]){
 $(id).onclick=e=>{const t=e.target.closest('button');if(t){clearFilters();$(key).value=t.dataset[key];trials();$('cases').scrollIntoView()}};
}
for(const id of ['outcome','reason','state'])$(id).onchange=()=>{page=0;trials()};
$('task').oninput=()=>{page=0;trials()};
$('reset').onclick=()=>{clearFilters();$('scope').value='all';refresh()};
$('prev').onclick=()=>{page--;trials()};$('next').onclick=()=>{page++;trials()};
refresh();
"""


if __name__ == "__main__":
    raise SystemExit(main())
