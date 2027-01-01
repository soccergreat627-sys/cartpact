"""Build the local report index from sanitized per-arm metrics and whitelisted graph events."""
from __future__ import annotations

import argparse
from collections import Counter
from html import escape
import json
from pathlib import Path

from evaluation.harness.service_report import arm


PAIRS = (
    ("原 14 题", "上轮交付版", "service-base"),
    ("原 14 题", "第一版", "service-candidate"),
    ("原 14 题", "第二版", "service-final"),
    ("原 14 题", "第三版", "service-release"),
    ("新题 A · 12", "上轮交付版", "unseen-base"),
    ("新题 A · 12", "第一版", "unseen-candidate"),
    ("新题 B · 10", "上轮交付版", "fresh2-base"),
    ("新题 B · 10", "第二版", "fresh2-final"),
)
NOTES = (
    ("核验身份", "还缺核验信息，先询问邮箱或姓名和邮编。本轮无工具调用。"),
    ("绑定会话", "查找结果来自业务库。后续只使用当前会话绑定的账户。"),
    ("定位全部待发货单", "按订单状态筛选两笔目标，向顾客询问原因。这里不能用模型猜测的原因代填。"),
    ("生成两张预览", "加载取消政策后逐单预览。两次工具成功，只是两张已展示的待确认记录，业务订单还未变。"),
    ("恢复并执行", "用户确认后恢复图。这次是模型发起两次工具调用，业务库再次按单核对授权、参数与版本。"),
    ("回执与结束", "两笔取消已有执行事件。结束轮没有新增写入，订单变化与回答要求都通过了核验。"),
)
NODES = {"wait_user", "resume_input", "prepare_state", "route_agent", "select_role",
         "general", "billing", "handoff_role", "compose_roles", "update_result"}
TOOLS = {"find_user_id_by_name_zip", "load_skill", "cancel_pending_order", "get_user_details"}


def flow(runs):
    lanes = []
    for name in ("service-base", "service-candidate"):
        path = runs / name / "113" / "trial-1" / "events.jsonl"
        rows, done = [], 0
        for line in path.read_text("utf-8").splitlines():
            e = json.loads(line)
            events = Counter(r["event_type"] for r in e["store_events"])
            done += events["cancel_executed"]
            rows.append(dict(nodes=" → ".join(x for x in e["workflow"]["node_path"] if x in NODES),
                             tools=" · ".join(x for x in e["tools_used"] if x in TOOLS) or "无",
                             waiting=len(e["pending_after"]), done=done))
        lanes.append(rows)
    if [len(x) for x in lanes] != [6, 6] or [x[-1]["done"] for x in lanes] != [1, 2]:
        raise ValueError("The fixed example must be reviewed before replacing the trace.")
    return lanes


def paired_outcomes(verified, control, candidate):
    """Compare identical task/trial IDs only when both final-state audits are usable."""
    def index(batch):
        rows = verified[batch]["cases"]
        keyed = {(r["task"], r["trial"]): r for r in rows}
        if len(keyed) != len(rows):
            raise ValueError("Duplicate trial")
        return keyed

    left, right = index(control), index(candidate)
    if left.keys() != right.keys():
        raise ValueError("Unpaired trial plans")
    keys = sorted(k for k in left if left[k]["status"] == right[k]["status"] == "ok")
    for key in keys:
        if left[key]["entities"]["target_entities"] != right[key]["entities"]["target_entities"]:
            raise ValueError("Inconsistent targets")
    fields = ("target_entities", "fulfilled", "missed", "wrong_fields", "off_target")
    totals = [{f: sum(side[k]["entities"][f] for k in keys) for f in fields} for side in (left, right)]
    return dict(trials=keys, control=totals[0], candidate=totals[1])


def collect(runs, outcome_file):
    verified = json.loads(outcome_file.read_text("utf-8"))["batches"]
    rows = []
    for title, version, name in PAIRS:
        side = arm(runs, name)
        s = side["summary"]
        if s["pending"] or s["planned"] == 0:
            raise ValueError("Incomplete report: " + name)
        outcome = {k: v for k, v in verified[name].items() if k != "cases"}
        stages, written, unconfirmed, duplicates = Counter(), 0, 0, 0
        for c in side["cases"]:
            path = runs / name / str(c["task"]) / ("trial-" + str(c["trial"])) / "result.json"
            result = json.loads(path.read_text("utf-8"))
            for stage, metrics in result["cost"]["stages"].items():
                if stage not in {"user", "judge"}:
                    stages["agent_in"] += metrics["input_tokens"]
                    stages["agent_out"] += metrics["output_tokens"]
                if stage == "roles":
                    stages["role_in"] += metrics["input_tokens"]
                    stages["roles"] += metrics["requests"]
            safety = result.get("safety") or {}
            written += safety.get("writes", 0)
            unconfirmed += len(safety.get("unconfirmed_writes", []))
            duplicates += len(safety.get("duplicate_writes", []))
        rows.append(dict(group=title, version=version, batch=name, **s, **stages, writes=written,
                         unconfirmed=unconfirmed, duplicate=duplicates, replay=outcome))
    for before, after in ((0, 3), (4, 5), (6, 7)):
        rows[after]["paired"] = paired_outcomes(verified, rows[before]["batch"], rows[after]["batch"])
    # Keep the task IDs and counts, with no messages, tool inputs or customer identifiers.
    release = rows[3]
    tasks = verified[release["batch"]]["cases"]
    scores = {(c["task"], c["trial"]): c["success"] for c in arm(runs, release["batch"])["cases"]}
    release["outcomes"] = [dict(task=c["task"], trial=c["trial"], status=c["status"],
                                entities=c.get("entities"), success=scores[c["task"], c["trial"]])
                           for c in sorted(tasks, key=lambda c: (c["task"], c["trial"]))]
    return rows


def paired_table(rows):
    body = []
    for row in rows:
        if "paired" not in row:
            continue
        pair = row["paired"]
        old, new = pair["control"], pair["candidate"]
        metrics = [f"{old[f]} → {new[f]}" for f in ("fulfilled", "missed", "wrong_fields", "off_target")]
        body.append([row["group"], row["version"], len(pair["trials"]), old["target_entities"], *metrics])
    return table("样本 与上轮交付版对照 双方可比题 目标 办对 漏办 字段错 目标外", body)


def task_breakdown(rows):
    cases = next((r["outcomes"] for r in rows if "outcomes" in r), [])
    if not cases:
        return ""
    usable = [c for c in cases if c["status"] == "ok"]
    writes = [c for c in usable if c["entities"]["target_entities"]]
    reads = [c for c in usable if not c["entities"]["target_entities"]]
    def rate(group):
        return f'{sum(c["success"] for c in group)}/{len(group)}' if group else "无样本"
    lines = []
    for item in cases:
        e = item["entities"] or {}
        label = {"ok": "可比", "invalid_run": "运行无效", "reference_error": "参考异常"}
        lines.append([item["task"], "通过" if item["success"] else "未过", label.get(item["status"], "未核实"),
                      *(e.get(k, "—") for k in ("target_entities", "fulfilled", "missed", "wrong_fields", "off_target"))])
    detail = table("题号 整题 核验 目标 办对 漏办 字段错 目标外", lines)
    return (f"<h3>第三版的通过题需要改数据库吗？</h3><p>在 {len(usable)} 道可比题中，"
            f"参考终态无需变更的任务通过 {rate(reads)}，要求变更的任务通过 {rate(writes)}。"
            "不要求变更的题仍可能需要查证、解答、拒绝或转接。</p>"
            f"<details><summary>展开第三版逐题变更明细 · {len(cases)} 题</summary>{detail}"
            "<small>仅此处按参考终态分组。无效运行与参考异常重叠时优先标注参考异常。</small></details>")


def table(labels, values):
    head = "".join(f"<th>{escape(x)}</th>" for x in labels.split())
    body = "".join("<tr>" + "".join(f"<td>{escape(str(x))}</td>" for x in row) + "</tr>" for row in values)
    return f"<div class=scroll><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def views(rows):
    scores, work, cost = [], [], []
    for row in rows:
        n = row["planned"]
        key = [row["group"], row["version"]]
        scores.append(key + [f'{row["success"]}/{n}', f'{100*row["success"]/n:.1f}%', row["aborted"],
                             row["db"]["pass"], row["reference_errors"]])
        e = row["replay"]["entities"]
        work.append(key + [row["replay"]["statuses"]["ok"], e["target_entities"], e["fulfilled"],
                           e["missed"], e["wrong_fields"], e["off_target"]])
        cost.append(key + [row["turns"], sum(row["errors"].values()), row["errors"]["skill"],
                           row["errors"]["single_tool"], row["usage"]["service_requests"],
                           f'{row.get("role_in",0)/max(row.get("roles",0),1):,.0f}',
                           f'{row["usage"]["service_cny"]:.3f}'])
    return (table("样本 版本 通过 通过率 中止 数据库通过 参考异常", scores),
            table("样本 版本 可比题 目标 办对 漏办 字段错 目标外", work),
            table("样本 版本 轮数 工具错误 Skill 单步限制 服务请求 每次角色输入 估算费用/元", cost))


STYLE = """
:root{font-family:Inter,'Microsoft YaHei',sans-serif;color:#192e32;background:#f3f5f2}
body{margin:0}main,header>div{max-width:1100px;padding:0 5%;margin:auto}
header{background:#103839;color:#fff;padding:42px 0 34px}header b{letter-spacing:.14em;color:#85e3c2}
h1{font-size:clamp(25px,4vw,40px);margin:16px 0}h2{font-size:22px}h3{margin:10px 0}
p{line-height:1.8;font-size:15px}main{padding-bottom:6vh}article{background:white;margin:24px 0;border:1px solid #dae3df;border-radius:17px;padding:18px 26px}
nav{display:flex;gap:12px;flex-wrap:wrap}a,button{font:inherit;border-radius:8px;padding:10px 15px;cursor:pointer;border:1px solid #b6d4ca;text-decoration:none;background:#fff;color:#15534b}
button[aria-pressed=true],button:hover{background:#116d5c;color:white}
.scroll{overflow:auto}table{width:100%;white-space:nowrap;border-collapse:collapse;text-align:right;font-size:14px}td,th{padding:12px;border-bottom:1px solid #e4eae7}
td:first-child,th:first-child,td:nth-child(2),th:nth-child(2){text-align:left}
tr:nth-child(5),tr:nth-child(7){border-top:2px solid #afc1bb}tr:nth-child(4),tr:nth-child(6),tr:nth-child(8){background:#eef8f3}
th{background:#f2f5f4;color:#587171}small{color:#50696a;line-height:1.7;display:block;margin:14px 0}
.cards{display:grid;grid-template-columns:1fr 1fr;gap:14px}.lane{background:#f1f4f5;padding:15px 20px;border-radius:10px}.lane+div{background:#eaf7f1}
code{font-size:13px;line-height:1.7;overflow-wrap:anywhere;display:block}button{margin:0 6px 6px 0}.stat{font-size:18px;font-weight:bold;margin:10px 0;color:#075e51}
@media(max-width:730px){.cards{grid-template-columns:1fr}article{padding:13px}}
"""


def scope_check(runs):
    prior, patch = (arm(runs, name) for name in ("service-release", "service-scope"))
    items = []
    if patch["summary"]["pending"] or patch["summary"]["planned"] != 2:
        raise ValueError("The two focused checks are incomplete")
    for current in patch["cases"]:
        counterpart = next(c for c in prior["cases"] if c["task"] == current["task"] and c["trial"] == current["trial"])
        if counterpart["pending"]:
            raise ValueError("The previous case is incomplete")
        for name, row in (("第三版", counterpart), ("范围修正", current)):
            items.append([row["task"], name, row["turns"], row["usage"]["service_requests"],
                          "是" if row["db"] == "pass" else "否", "是" if row["success"] else "否"])
    return items


def render(rows, lanes, scoped=()):
    scores, work, cost = views(rows)
    panels, buttons = [], []
    for idx, (title, note) in enumerate(NOTES):
        buttons.append(f'<button aria-pressed="{str(idx == 3).lower()}">T{idx+1}　{title}</button>')
        cards = []
        for name, lane in zip(("上轮交付版", "第一版"), lanes):
            r = lane[idx]
            cards.append(f"""<div class=lane><b>{name}</b>
            <div class=stat>待确认 {r['waiting']}　累计取消 {r['done']}</div>
            <code>{escape(r['nodes'])}</code><small>工具</small><code>{escape(r['tools'])}</code></div>""")
        panels.append(f"""<section {'' if idx == 3 else 'hidden'}><p>{note}</p>
                       <div class=cards>{''.join(cards)}</div></section>""")
    return f"""<!doctype html><html lang=zh-CN><meta charset=utf-8>
    <meta name=viewport content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'">
    <title>CartPact · 从取消订单到评测</title><style>{STYLE}
    summary{{cursor:pointer;font-weight:600;color:#126350;padding:10px 0}}
    details{{border-top:1px solid #dae3df}}</style>
    <header><div><b>ORDERWEAVE　/　RETAIL ENGINEERING</b><h1>两笔订单，从预览到入账</h1>
    <p>沿着真实评测的六轮对话追踪业务状态，再看两轮独立的新题检验。</p>
    <nav><a href="#flow">逐轮回放</a><a href="#scores">整题结果</a><a href="#orders">业务终态</a>
    <a href="#cost">调用消耗</a><a href="service-release.html">第三版逐题报告 ↗</a>
    <a href="service-report.html">第二版逐题报告 ↗</a>
    <a href="service-first.html">第一版逐题报告 ↗</a></nav></div></header>
    <main><article id="flow"><h2>01　取消全部待发货订单 · #113</h2>
    <p>点击轮次查看图节点、调用工具和实际入账数。两版使用同一任务，模拟顾客的原话可能不同。</p>
    {''.join(buttons)}{''.join(panels)}
    <small>本例选自第一版已跑通的案例。每个计数来自该轮快照和已执行事件，省略了身份字段、工具参数与顾客原文。</small></article>
    <article id="scores"><h2>02　τ² Retail 整题通过率</h2>
    <p>同一 GLM 模型分别扮演客服、用户和裁判。每题每版运行一次，中止也计入分母。样本小，单次升降不能证明稳定提升。</p>
    {scores}<small>原 14 题用于开发回归。新题 A 和 B 是不同样本，只在各自组内比较。上轮交付版 d9b892f，第一版 a866c04，第二版 dd28128，第三版 05bdf4e。第三版只复测原 14 题。最后两项修正单独验证，没有替换表内成绩。三组均未覆盖完整零售题库。</small></article>
    <article id="orders"><h2>03　业务库里到底办对了几笔</h2>
    <p>一笔指一条需要发生变化的订单、用户或商品记录。按初始、参考和实际终态逐字段核对。只要一笔漏办，整题数据库就可能判零。</p>
    {work}<small>这项诊断单列参考执行异常和无效运行，不参与上方整题评分。目标外表示多改了参考方案未变更的记录。各行可比题数不同时，不直接比较办对比例。</small>
    <h3>再看两版都能核验的同一批题</h3>
    {paired_table(rows)}
    <small>按题号和试次一一对应，只要有一版中止或参考异常就从这张表排除。箭头从上轮交付版指向本轮各版本。这里有样本筛选，整题成绩仍保留全部中止题。</small>
    {task_breakdown(rows)}</article>
    <article id="cost"><h2>04　把轮数和每次输入分开看</h2>
    {cost}<small>服务请求包含规划、意图、角色等调用，排除模拟顾客和判分。每次角色输入为角色输入 token 总数除以角色请求数。费用按本地计价估算。工具错误按逐轮轨迹计数，包括 Skill 和单步限制。运行中止时与总表的差额见逐题报告。</small></article>
    <article><h2>05　两题定向复测</h2>
    <p>第三版之后补了两个细节。明确批准两笔取消时逐笔执行，清单中“取消全部待发货订单”的范围用订单状态重新核对。</p>
    {table("题号 版本 轮数 服务请求 数据库通过 整题通过", scoped)}
    <small>范围修正版本 3e0db38。仅覆盖两道原题，顾客与模型重新生成对话。不能把定向复测结果并入上面的整组通过率。</small>
    <p>随后增加了发布检查。#100 中客服索要完整卡号，#104 中客服宣称操作已提交却没有对应回执。新检查在离线回放中替换这些回复，保留历史成绩。退款时间与金额也分开判断，未重跑整组。</p></article>
    <article><h2>06　重启与授权故障演示</h2>
    <p>在项目根目录运行以下离线命令。真实 LangGraph 与隔离数据库处理两张预览，确认分类器故意批准所有操作。服务重启后顾客只确认了 A 单，B 单继续等待。顾客最后拒绝 B，只有 A 发生变更。</p>
    <code>python -B -m evaluation.harness.service_demo</code>
    <small>这是可重复的故障注入实验，和上方真实 GLM 评测分开统计。需本地零售种子和政策文件。</small>
    <p>23 条离线风险用例从 17 条通过提升到 23 条通过。另用 136 条历史判定回放，严格全匹配 127 条，与上轮交付版一致。保守规则的中间版本一度降至 120 条，后续按订单和提问范围重新区分。</p></article></main>
    <script>const buttons=[...document.querySelectorAll('#flow button')],panels=[...document.querySelectorAll('#flow section')];
    buttons.forEach((b,i)=>b.onclick=()=>buttons.forEach((v,j)=>{{v.setAttribute('aria-pressed',i===j);panels[j].hidden=i!==j}}))</script></html>"""


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--runs", type=Path, required=True)
    cli.add_argument("--reports", type=Path, default=Path("reports/archive"))
    args = cli.parse_args()
    rows = collect(args.runs, args.reports / "retail-outcomes.json")
    output = args.reports / "service-walkthrough"
    scoped = scope_check(args.runs)
    lanes = flow(args.runs)
    output.with_suffix(".html").write_text(render(rows, lanes, scoped), encoding="utf8", newline="\n")
    (args.reports / "service-flow.json").write_text(json.dumps(
        dict(lanes=lanes, scoped=scoped), ensure_ascii=False, indent=2), encoding="utf8", newline="\n")
    (args.reports / "service-scope.json").write_text(json.dumps(
        arm(args.runs, "service-scope"), ensure_ascii=False, indent=2), encoding="utf8", newline="\n")
    output.with_suffix(".json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                           encoding="utf8", newline="\n")


if __name__ == "__main__":
    main()
