"""Build an offline, case-level comparison of the paired synthetic retail runs."""

from __future__ import annotations

import argparse
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path

from .v94_matrix import matrix, verify_records

REPORTS = Path("reports/archive")
DECK = Path("evaluation/fixtures/v9_blind/final32/deck.json")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def render(fixed, live, deck):
    checked = matrix(fixed, live, deck)
    scripts = {
        row["id"]: [
            dict(message=turn["text"], restart=turn["restart"], confirm=turn["consent"])
            for turn in row["steps"]
        ]
        for row in deck["cases"]
    }
    data = dict(
        rows=checked["rows"],
        cells=checked["cells"],
        pairs=checked["paired"],
        scripts=scripts,
        columns=checked["columns"],
    )
    literal = json.dumps(data, allow_nan=False, ensure_ascii=True, separators=(",", ":")).replace(
        "<", "\\u003c"
    )
    view = "const D=" + literal + ";\n" + JS
    digest = b64encode(sha256(view.encode("utf8")).digest()).decode("ascii")
    return PAGE.replace("@HASH@", digest).replace("@CODE@", view)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=REPORTS / "plan-v94-matrix.html")
    parser.add_argument("--runs", type=Path, help="Optional raw local GLM usage and trace validation")
    args = parser.parse_args(argv)
    if args.out.suffix.lower() != ".html" or args.out.exists():
        parser.error("Choose a new .html path")
    fixed = read(REPORTS / "plan-v94-blind.json")
    live = read(REPORTS / "plan-v94-live.json")
    if args.runs:
        verify_records(live, args.runs.resolve())
    document = render(fixed, live, read(DECK))
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(document)


PAGE = r"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-@HASH@'; base-uri 'none'; form-action 'none'">
<title>CartPact · 同一段话，四种结果</title>
<style>
:root{--deep:#11362f;--ink:#193d34;--sub:#51675f;--rule:#d8e2da;--mint:#dff4e9;--good:#006747;--paper:#f5f6f2;--bad:#95421e}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:15px/1.68 system-ui,"Microsoft YaHei",sans-serif}
main,header{width:min(1180px,94%);margin:auto}header,.row,nav{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header{padding:18px 0;justify-content:space-between;border-bottom:1px solid var(--rule)}a{color:var(--good);text-underline-offset:4px}
strong,.mono,.score{font-variant-numeric:tabular-nums}h1{font-size:clamp(28px,4vw,43px);line-height:1.2;letter-spacing:-.035em;margin:12px 0}
h2{font-size:20px;margin:0}h3{font-size:16px;margin:12px 0 4px}p{margin:6px 0;color:var(--sub)}.cap{font-size:13px;letter-spacing:.1em;font-weight:650}
.hero{padding:28px 0 20px}.hero p{max-width:840px}button,select{border:1px solid #cad8d1;color:var(--ink);background:white;padding:8px 12px;border-radius:8px;font:inherit;cursor:pointer;max-width:100%}
button[aria-pressed=true]{background:var(--deep);color:#fff;border-color:var(--deep)}button:focus-visible,select:focus-visible,a:focus-visible{outline:3px solid #008e72;outline-offset:2px}
button:hover{border-color:var(--good)}.pair,.board{display:grid;gap:15px;grid-template-columns:1fr 1fr}
.panel{min-width:0;border:1px solid var(--rule);background:white;border-radius:14px;padding:21px}
.score{font:600 31px/1.3 system-ui;font-variant-numeric:tabular-nums;margin:6px 0 9px}.score small{font-weight:450;font-size:17px}
.band{height:7px;background:#e7efea;border-radius:9px;overflow:hidden}.band i{display:block;background:#17896b;height:7px}
.tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;margin:14px 0}
.sub,small{color:var(--sub);font-size:13px}.tile{min-width:0}.foot{background:#eaf1eb;padding:11px 14px;border-radius:8px;font-size:14px}
.board{grid-template-columns:minmax(290px,.87fr) minmax(360px,1.13fr);margin:15px 0}h2+small{display:block}
#cases{display:grid;grid-template-columns:repeat(4,1fr);gap:7px;margin-top:14px}
#cases button{padding:8px 3px;display:grid;place-items:center;gap:4px;font:600 14px/1.3 ui-monospace,monospace}
.dots{display:flex;gap:4px;align-items:center}.dots i{font:700 12px/16px system-ui;width:16px;height:16px;background:#d7efe4;color:var(--good);border-radius:4px}.dots i:nth-child(2){margin-right:4px}.dots .miss,.miss{background:#f9e8db;color:var(--bad)}
#detail{overflow-wrap:anywhere}ol{list-style:none;margin:12px 0;padding:0}li{border-top:1px solid var(--rule);padding:8px 0}
li b{font-size:12px;color:var(--good)}li div{line-height:1.5;margin-top:3px;font-size:14px}
.badge{background:var(--mint);color:var(--good);border-radius:6px;padding:3px 6px;font-size:12px}
.res{display:grid;grid-template-columns:1.3fr 1.7fr .9fr .8fr;gap:4px;padding:7px 5px;font-size:14px;border-bottom:1px solid #e9ede6}
.res span:nth-child(n+3){text-align:right}.pass{color:var(--good);font-weight:600}.fail{color:var(--bad);font-weight:600}
.end{padding:0 0 40px;font-size:14px}.end p{max-width:940px}
@media(max-width:840px){.pair,.board{grid-template-columns:1fr}.panel{padding:15px}.hero{padding:20px 0}.score{font-size:28px}}
@media(max-width:435px){#cases{grid-template-columns:repeat(3,1fr)}.res{font-size:12px;grid-template-columns:1.25fr 1.6fr .75fr .7fr}.tiles{gap:10px}.panel{padding:12px}.foot{font-size:13px}.row{gap:6px}button,select{padding:7px}}
@media(max-width:348px){#cases{grid-template-columns:repeat(2,1fr)}}
</style></head><body>
<header><strong>CartPact　／　交易实验</strong><nav><a href="plan-v9.html">完整 τ² 评测</a><a href="plan-v93-replay.html">撤销回放</a></nav></header>
<main><section class="hero"><div class="cap">32 段合成对话　/　56 笔预期写入</div>
<h1>同一段话，四种结果</h1>
<p>固定客户的每一句话，让 V8.2 和 V9.4 分别使用预设候选和真实 GLM。四组都运行零售服务、检查预览并核对 SQLite 账本。下方可按场景切换，寻找真正改变结果的那一步。</p></section>
<div class="pair" id="cards"></div>
<section class="board"><div class="panel"><h2>逐段核对</h2>
<small>每格从左到右对应固定 8.2、固定 9.4、GLM 8.2、GLM 9.4。勾表示通过，叉表示未通过。</small>
<div class="row" style="margin:14px 0 9px"><select id="filter" aria-label="筛选结果">
<option value="all">全部场景</option><option value="gain">GLM 新增通过</option><option value="loss">GLM 退步</option><option value="model">V9.4 换模型输出后有变化</option><option value="multi">涉及多笔操作</option><option value="allfail">四次均未通过</option></select>
<span id="count" class="sub" aria-live="polite"></span></div>
<div id="cases"></div></div>
<article class="panel" id="detail" aria-live="polite"></article></section>
<section class="end"><h2>这些数字能说明什么</h2>
<p>固定组用封存的语义候选和确认分类，针对相同输入比较控制逻辑。在线组把规划、候选选择及确认分类交给 GLM-4-FlashX-250414。两组中用户说什么、何时重启、允许提交哪一笔都提前确定。固定组的候选也可能有误。</p>
<p>测试器在第一处断言失败时停止，错误预览无法获得下一句授权。已核验写入包含中途失败前的正确提交。脚本没有动态顾客，无法评估客服能否主动追问出遗漏的需求。每个条件只测一次，场景数较少。配对 p 值采用双侧精确检验，供探索使用。</p>
<p>主表只含正确配置的两种条件。另一次对接试跑传入了测试模型名，触发确认分类解析错误，单独记录在<a href="plan-v9.md">实验说明</a>。所有页面均可离线阅读。</p></section></main>
<script>@CODE@</script></body></html>"""

JS = r"""
'use strict';
const $=id=>document.getElementById(id);
const names={fixed82:'固定 8.2',fixed94:'固定 9.4',live82:'GLM 8.2',live94:'GLM 9.4'};
const groups={hold_then_approve:'先暂缓，后确认',independent:'独立任务',noisy:'有干扰信息',order_dependency:'同一订单的依赖',refusal:'拒绝',revision:'中途改口',successive:'分轮提出'};
const tags={success:'通过',identity:'未核验身份',wrong_preview:'预览与预期不符',no_preview:'缺少预览',unwanted_preview:'额外预览',approved_not_committed:'确认后未提交',open_at_end:'还有未关闭的预览',incomplete:'任务未完成',missing_preview:'缺少待确认项',parallel_preview:'多份并存',turn_error:'本轮出错',not_displayed:'未完整展示',unapproved_commit:'缺少授权',wrong_commit:'提交与预期不符'};
function el(parent,tag,txt='',cls=''){const x=document.createElement(tag);x.textContent=txt;if(cls)x.className=cls;parent.append(x);return x}
function card(a,b,title){
 const h=el($('cards'),'div','','panel'),p=D.pairs[a+'_vs_'+b];el(h,'h2',title);const grid=el(h,'div','','tiles');
 for(const col of [a,b]){
  const cell=D.cells[col],tile=el(grid,'div','','tile');
  el(tile,'strong',col===a?'V8.2':'V9.4');const score=el(tile,'div',cell.passed,'score');el(score,'small',' / 32');
  const bar=el(tile,'div','','band');el(bar,'i').style.width=(100*cell.passed/32)+'%';
  el(tile,'p','写入核验 '+cell.verified_operations+'/56','sub')
 }
 el(h,'div','新增通过 '+p.gain_ids.length+' 段　退步 '+p.loss_ids.length+' 段　配对 p = '+Number(p.p).toFixed(3),'foot');
}
card('fixed82','fixed94','固定候选与分类');card('live82','live94','真实 GLM 处理客户话术');
function select(row){
 document.querySelectorAll('#cases button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.id===row.id));
 let d=$('detail');d.replaceChildren();const head=el(d,'div','','row');el(head,'h2',row.id+' · '+groups[row.group]);el(head,'span','预计写入 '+row.planned+' 笔','badge');
 const ol=el(d,'ol');
 D.scripts[row.id].forEach((s,i)=>{
  const item=el(ol,'li');el(item,'b','第 '+(i+1)+' 轮'+(s.restart?'　·　服务重启':'')+(s.confirm?'　·　仅在预览正确时发送确认':''));
  el(item,'div',s.message).lang='en'
 });
 el(d,'h3','各次运行停在哪里');
 const line=(values,cls='')=>{let r=el(d,'div','','res');values.forEach((v,i)=>el(r,'span',v,i===1?cls:''))};
 line(['配置','结果','到第几轮','核验']);
 for(const col of D.columns){const m=row[col];line([names[col],tags[m.status]||m.status,m.steps,m.verified+'/'+row.planned],m.status==='success'?'pass':'fail')}
 el(d,'p','上面展示完整客户脚本。运行可能提前停止，轮次仅计实际走到的步骤。','sub')
}
const filters={all:r=>true,gain:r=>r.pattern.slice(-2)==='01',loss:r=>r.pattern.slice(-2)==='10',model:r=>r.pattern[1]!==r.pattern[3],multi:r=>r.planned>1,allfail:r=>r.pattern==='0000'};
function list(){
 const rows=D.rows.filter(filters[$('filter').value]);$('count').textContent=rows.length+' 段';$('cases').replaceChildren();
 for(const row of rows){
  let b=el($('cases'),'button',row.id);b.dataset.id=row.id;b.setAttribute('aria-label',row.id+' '+groups[row.group]);let icons=el(b,'span','','dots');
  for(const status of row.pattern)el(icons,'i',status==='1'?'✓':'×',status==='1'?'':'miss');b.onclick=()=>select(row)
 }
 if(rows.length)select(rows[0]);else $('detail').textContent='这一组没有符合条件的对话。'
}
$('filter').onchange=list;list();
"""

if __name__ == "__main__":
    main()
