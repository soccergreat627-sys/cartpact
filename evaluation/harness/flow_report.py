"""Render sanitized per-task evidence. No runtime, dataset, network or secrets required."""
from __future__ import annotations

from html import escape
import json
from pathlib import Path
from . import plan_report as ui

SIDES = ("before", "after")
NAMES = ("V3c", "V4")
ACTIONS = {"cancel": "取消", "exchange": "换货", "modify_items": "改商品", "return": "退货",
           "modify_address": "配送地址", "modify_user_address": "默认地址", "modify_payment": "改支付"}
SIGNALS = {"quote_not_in_message": "任务证据校验未通过", "accepted_without_execution": "确认后缺少执行回执",
           "repeated_failed_call": "跨轮重复失败调用", "write_guard_blocked": "写工具遭拦截",
           "write_payment_error": "写工具返回支付错误", "write_tool_errors": "写工具失败总数",
           "write_tool_traces": "写工具调用记录", "tool_traces": "全部工具记录", "tool_errors": "全部工具错误"}
OBS = {"plan_attempts": "有提取结果或报错的轮数", "accepted_add": "接纳新增任务", "accepted_drop": "接纳撤销任务",
       "rejected_ops": "拒绝计划更新", "failed_extraction": "提取报错", "verified_fallback": "按原文恢复任务",
       "resumed_item_choice": "沿用已核实商品", "verified_item_tool": "按订单状态调整工具",
       "payment_choice_prompt": "支付方式澄清", "refund_method_prompt": "退款渠道澄清",
       "verified_refund_terms": "核实取消退款渠道", "preview_repeated": "重新展示预览",
       "guided_followup": "追问未完成任务"}
MARKS = {"bound": "绑定", "approved": "判为同意", "evidence": "证据不足", "unsubmitted": "缺回执"}
STAGES = {"target_bound": "正确绑定账户", "preview": "已生成预览", "displayed": "已展示预览",
          "classifier_approved": "收到确认", "committed": "至少一次写入", "passed": "严格通过"}
SOURCE = {"before": "flow-base", "after": "flow-next"}
BLIND = "8cc8a8bd13c87053760c4cddede90ca1536a2c73674341d437d31f1c73f1c5b6"
SEALED = "7cea929622371015a641ff562c4deba150a812353a274653a75f5b50e03c0dd5"


def load(directory, label):
    return json.loads((directory/f"plan-flow-{label}.json").read_text("utf8"))


def table(label, rows):
    return ui.table([label, *NAMES], rows)


def mark(value):
    if value in MARKS:
        return MARKS[value]
    prefix, op = value.split(" ")
    return {"show": "展示", "matched": "命中", "other": "其他写入·"}[prefix] + ACTIONS[op]


def path(row, name):
    prefix = (f'{name}　{ui.integer(row["matched"])} 笔匹配 · {ui.integer(row["written"])} 笔写入')
    timeline = []
    for t in row["trace"]:
        tags = [mark(x) for x in t["marks"]] + [OBS[x] for x in t["flags"]]
        if tags:
            badges = "".join(f"<em>{tag}</em>" for tag in tags)
            timeline.append(f'<li><b>T{ui.integer(t["turn"])}</b><div>{badges}</div></li>')
    return (f'<div class="trace"><b>{prefix}</b><ol>' +
            ("".join(timeline) or "<li>未命中关键事件</li>") + "</ol></div>")


def flows(report, pair):
    a, b = [report[s] for s in SIDES]
    per = [a, b]
    total = ui.integer(report["reference_operations"])
    ui.check(total == sum(len(c["goals"]) for c in report["cases"]))
    scores = {x["task"]: x for x in pair["trial_results"]}
    ui.check(len(scores) == len(report["cases"]) == len({c["task"] for c in report["cases"]}))
    for s in SIDES:
        ui.check(report[s]["matched"] == sum(c[s]["matched"] for c in report["cases"]))
        ui.check(report[s]["summary"]["committed_ops"] == pair[s]["authorization"]["writes"])
    tab = (f'<button class="tab" aria-controls="journey"><span>02 · 执行链路</span>'
           f'<strong>参考动作匹配</strong><b>{a["matched"]} → {b["matched"]} / {total}</b>'
           f'<span>展开逐轮事件</span></button>')
    def row(label, fn):
        return label, *(ui.integer(fn(x)) for x in per)
    def steps(x, key):
        return x["breakdown"]["with_reference_write"][key]["retained"]
    progression = table("有参考写入的题", [
        row("需要写入", lambda x: x["summary"]["cases"] - x["breakdown"]["no_reference_write"]),
        *(row(label, lambda x: steps(x, k)) for k, label in STAGES.items())])
    detail = table("达成情况", [
        row("参考要求多笔的题", lambda x: x["multi_tasks"]),
        row("其中实际写入至少两笔", lambda x: x["multi_two_writes"]),
        row("其中匹配至少两笔", lambda x: x["multi_two_matched"]),
        row("全部题的写入总数", lambda x: x["summary"]["committed_ops"]),
        row(f"匹配的写入 / {total}", lambda x: x["matched"]),
        row("对话总轮数", lambda x: x["summary"]["turns"])])
    signals = table("事件总数", [row(label, lambda x: x["summary"]["signals"].get(k, {}).get("count", 0))
                                 for k, label in SIGNALS.items()])
    obs = table("计划与恢复", [row(label, lambda x: x["observations"].get(k, 0)) for k, label in OBS.items()])
    cards = []
    for c in report["cases"]:
        key = ui.integer(c["task"])
        goals = "、".join(ACTIONS[g] for g in c["goals"]) or "无写入"
        flags = []
        if len(c["goals"]) > 1:
            flags.append("multi")
        after = c["after"]
        if "preview" not in after["stages"] and c["goals"]:
            flags.append("miss")
        if after["signals"]["accepted_without_execution"]:
            flags.append("stuck")
        if after["written"] and not scores[key]["after"]["success"]:
            flags.append("partial")
        if not scores[key]["after"]["success"]:
            flags.append("failed")
        for s in SIDES:
            ui.check((("passed" in c[s]["stages"]) == scores[key][s]["success"]) and
                     c[s]["matched"] <= min(len(c["goals"]), c[s]["written"]))
        outcome = "通过" if scores[key]["after"]["success"] else "未过"
        role = "gain" if outcome == "通过" else "same"
        evidence = "".join(path(c[s], name) for s, name in zip(SIDES, NAMES))
        errors = table("异常次数", [(SIGNALS[k], *(ui.integer(c[s]["signals"][k]) for s in SIDES))
                                     for k in after["signals"]])
        cards.append(f'<details class="task" data-id="{key}" data-tags="{" ".join(flags)}">'
                     f'<summary><strong>#{key}</strong><span class="{role}">V4 {outcome}</span>'
                     f'<span>{goals}</span></summary><div class="grid">{evidence}</div>{errors}</details>')
    body = f"""<article id="journey"><div class="intro"><h2>从请求到写入</h2><span>同一批历史题 · 每题每版一次</span></div>
    <div class="grid"><section><h3>有多少题走到下一步</h3>{progression}
    <p>按题逐层计数，任一操作到达即可进入下一层。确认与落库可能属于不同动作，单笔授权另查首屏审计。</p></section>
    <section><h3>有多少笔真正匹配</h3>{detail}<p>离线按动作类型、目标、参数及次数匹配。商品保留新旧配对。
    每个参考动作最多匹配一次。复核只用于诊断，严格判分不变。</p></section>
    <section><h3>失败发生在哪里</h3>{signals}
    <p>同一轮可有多个信号。预检拒绝也计为工具错误。V4 的证据不足还包括条件、否定和无效分句，不能把次数变化直接换算成模型能力变化。</p></section>
    <section><h3>实际走了哪些分支</h3>{obs}<p>新增分支的下半部分按轮统计。命中分支不代表整题成功。0 表示该批轨迹里没有记录到。</p></section></div>
    <section class="cases"><h3>按题追踪</h3><p>仅列关键轮次。命中表示与参考写操作的参数匹配，其他写入仍需结合终态复核。工具全链路见第一屏。</p>
    <div class="filters"><select aria-label="按执行阶段筛选"><option value="">全部</option><option value="multi">多笔任务</option>
    <option value="failed">V4 未通过</option><option value="miss">V4 未预览</option><option value="stuck">V4 同意后缺回执</option>
    <option value="partial">V4 已写未过</option></select><input type="search" aria-label="题号" placeholder="输入题号">
    <output aria-live="polite"></output><button type="button" class="expand">展开全部</button></div>
    {''.join(cards)}</section></article>"""
    return tab, body


def follow_up(data):
    """Post-hoc checks are displayed by case only and never pooled with the earlier 25."""
    selected = {13: "多单退货", 65: "无法办理的请求", 76: "取消与历史总价", 113: "两笔取消"}
    rows = data["trial_results"]
    ui.check(len(rows) == 4 and {r["task"] for r in rows} == selected.keys())
    for side in SIDES:
        ui.check(data[side]["planned"] == len(rows) and
                 sum(r[side]["success"] for r in rows) == data[side]["success"])

    def label(row):
        if row["success"]:
            ui.check(row["db"] == "pass" and row["nl"] in ("pass", "na") and not row["aborted"])
            return "通过"
        if row["aborted"]:
            return "中止 · " + escape(row["stop"])
        why = (["终态"] if row["db"] != "pass" else []) + (["问答"] if row["nl"] == "fail" else [])
        return "、".join(why) + "未过"

    table = ui.table(["定向回归", "V5.1", "V5.2"],
                     [(f'#{r["task"]} · {selected[r["task"]]}', label(r["before"]), label(r["after"]))
                      for r in rows])
    return f"""<section><h3>后续四题复测能说明什么</h3>
    <p>从历史结果选取两道失败题和两道新增通过题。每版各跑一次，顾客表述可能不同。用于发现退步，不计入前述 25 题对照。</p>
    {table}<p>后续 V5.3 为缺取消条件的拦截加入当轮追问，并读取真实退款选项。该版本只做了离线验证，没有独立通过率。</p></section>"""


def build(directory):
    pair, audit, stages, blind = [load(directory, k) for k in ("paired", "outcomes", "stages", "blind")]
    ui.check(blind["tasks"] == BLIND and set(audit["batches"]) == set(SOURCE.values()))
    ui.check(len(stages["cases"]) == pair["before"]["planned"] == 25)
    tab, body = ui.batch(("01", "τ² Retail 历史复测", "V4", 25), dict(pair, arms=SOURCE), audit, stages)
    for name, side in zip(NAMES, SIDES):
        count = pair[side].get("verified_omitted_errors", 0)
        if count:
            explanation = (f'<p>{name} 的旧计数器在失败末轮提前退出，原汇总漏记 {ui.integer(count)} 次工具错误。'
                           '已逐项比对两份轨迹后计入工具统计。原始判分、中止原因和分母均保留。</p>')
            body = body.replace('<section class="cases">', '<section>' + explanation + '</section><section class="cases">')
    path_tab, path_body = flows(stages, pair)
    evidence = probe(load(directory, "probe"))
    evidence += follow_up(load(directory, "recheck"))
    path_body = path_body.replace('<section class="cases">', evidence + '<section class="cases">')
    views = [(tab.replace("V2", "V3c"), body.replace("V2", "V3c")), (path_tab, path_body)]
    tab, body = ui.challenge(blind)
    views.append(tuple(part.replace("V2", "V3c").replace("V3b", "V4").replace("独立专项", "03 · 双任务新题")
                       .replace("代码冻结后另行编题。", "独立出题，出题者未查看两版实现与评测轨迹。")
                       for part in (tab, body)))
    sealed = load(directory, "sealed")
    ui.check(sealed["tasks"] == SEALED)
    tab, body = ui.challenge(sealed)
    evidence = receipt_parity(load(directory, "receipts"), sealed)
    body = body.replace("</article>", evidence + "</article>")
    views.append(tuple(part.replace("V2", "V4").replace("V3b", "V5")
                       .replace('aria-controls="custom"', 'aria-controls="sealed"')
                       .replace('id="custom"', 'id="sealed"')
                       .replace("独立专项", "04 · 第二套新题")
                       .replace("代码冻结后另行编题。", "第二套题独立编写，客户和订单均与第一套不同。V5 冻结后才查阅输入。")
                       for part in (tab, body)))
    views.append(parity(directory))
    page = ui.PAGE.replace("任务编排配对评测", "执行可靠性复测")
    start, end = page.index("<h1>"), page.index("</div></header>")
    headline = """<h1>多任务执行究竟卡在哪一步</h1>
    <p>所有客服使用同一款 GLM-4-FlashX-250414。前两页是 V3c 与 V4 在同一组 25 道历史题上的表现。
    两套双任务新题各自配对，最后一页只检验数据库。114 道 τ² 原题都曾用过，本次没有未见过的 τ² 原题。</p>"""
    page = page[:start] + headline + page[end:]
    css = """nav{grid-template-columns:repeat(5,minmax(0,1fr))}
    @media(max-width:950px){nav{grid-template-columns:repeat(2,minmax(0,1fr))}}
    @media(max-width:600px){nav{grid-template-columns:1fr}.task summary span{overflow-wrap:anywhere}}
    .trace em{margin:2px 3px 2px 0}.cases table{margin-bottom:10px}"""
    html = (page.replace("</style>", css + "</style>").replace("__TABS__", "".join(t for t, _ in views))
            .replace("__REPORTS__", "".join(p for _, p in views)))
    return "\n".join(line.rstrip() for line in html.splitlines()) + "\n"


def receipt_parity(probe, sealed):
    ui.check(probe["offline"] and probe["tasks"] == sealed["tasks"])
    completed = {(c["task"], side): c[side] for c in sealed["cases"] for side in SIDES
                 if c[side]["completed"] == 2 and not c[side]["unexpected"] and not c[side]["flagged"]}
    rows = []
    ui.check(len(completed) == probe["eligible"] == len(probe["rows"]))
    for r in probe["rows"]:
        key = ui.integer(r["task"]), r["side"]
        ui.check(key in completed and r["cents"] is r["observed"] is completed.pop(key)["db"])
        if r["observed"]:
            ui.check(r["tau2-float"] and r["difference"] == "none")
            continue
        ui.check(r["difference"] == "subcent_amount_only" and r["fields"] == {"subcent_payment_amount": 1})
        ui.check(0 < float(r["gap"]) < .01 and r["tau2-float"])
        rows.append((f'#{key[0]} · {"V4" if key[1] == "before" else "V5"}',
                     escape(r["gap"]) + " 美元", "不一致 → 一致"))
    ui.check(not completed)
    return f"""<section><h3>为什么完成了两笔，整题仍没过</h3>
      <p>逐笔复核全部 {probe['eligible']} 条已完成两项操作且没有授权告警的记录。按实际提交顺序从原始数据库重放，
      默认模式逐条复现当时的整库结果。以下记录只差一笔流水的浮点表示。</p>
      {ui.table(["记录", "绝对差额", "默认格式 → 沙箱重放"], rows)}
      <p>沙箱重放没有再次调用模型，不改动原始数据库和上面的通过率。交易层复核页展示同一机制对历史题的影响。</p></section>"""


def probe(data):
    ui.check(data["offline"] and data["version"] == 1)
    names = {"account": "默认地址提交", "terms": "核实退款渠道后生成取消预览", "payment": "重启后补付款方式并退货"}
    matrix = []
    for side in SIDES:
        ui.check([r["case"] for r in data[side]] == list(names))
        for row in data[side]:
            ui.check(row["turns"][-1]["writes"] <= row["judge_approvals"])
    old, new = [data[side][0] for side in SIDES]
    ui.check(old["judge_approvals"] == new["judge_approvals"] == 1 and old["turns"][-1]["invalid_input"]
             and not old["target"] and new["target"] and new["turns"][-1]["writes"] == 1)
    for i, label in enumerate(names.values()):
        def cell(row):
            return ("达成" if row["target"] else "未达成") + f' · {ui.integer(row["turns"][-1]["writes"])} 笔写入'
        matrix.append((label, *(cell(data[s][i]) for s in SIDES)))
    return f"""<section><h3>固定模型决定后再运行服务</h3>{table("离线功能复现", matrix)}
    <p>用相同的脚本代替模型，两个版本分别运行真实图和临时数据库。两边都判定同意修改默认地址。
    旧版少传了工具必需的账户标识，新版从已核实会话重新取得。相同决定下的结果差异可以归到执行逻辑。</p>
    <p>后两项两版都达到目标。取消场景只要求生成预览，不能提前写入。退货场景在追问后重启，V4 恢复了已核实的商品。
    这三项属于定向回归，未计入开放对话或双任务新题。</p></section>"""


def parity(directory):
    base, native = [load(directory, k) for k in ("cents", "native")]
    ui.check(base["summary"] == load(directory, "parity")["summary"])
    a, b = base["summary"], native["summary"]
    n = ui.integer(a["complete_reference_write_tasks"])
    ui.check(base["identical_replay"] and native["identical_replay"])
    ui.check(base["source_sha256"] == native["source_sha256"])
    ui.check(base["amount_format"] == "cents" and native["amount_format"] == "tau2-float")
    ui.check(b["complete_reference_write_tasks"] == n and a["tasks"] == b["tasks"] == 114)
    labels = dict(reference_error="参考流程出现异常", no_write="无写入且无异常", local_rejected="本地拒绝",
                  strict_match="数据库严格一致", subcent_amount_only="仅分以下金额不同",
                  structure_or_value_difference="其他字段差异")
    for entry in (a, b):
        flat = []
        for k in labels:
            group = entry["partition"][k]
            ui.check(len(group["task_ids"]) == ui.integer(group["count"]))
            flat.extend(group["task_ids"])
        ui.check(len(flat) == len(set(flat)) == 114)
        ui.check(entry["strict_matches"] == entry["partition"]["strict_match"]["count"])
    counts = ui.table(["互斥分类 · 114 题", "默认按分", "沙箱格式"],
                      [(v, *(entry["partition"][k]["count"] for entry in (a, b))) for k, v in labels.items()])
    def ids(values):
        return "、".join(f"#{ui.integer(x)}" for x in sorted(values)) or "无"
    recovered = (set(b["partition"]["strict_match"]["task_ids"]) -
                 set(a["partition"]["strict_match"]["task_ids"]))
    outstanding = set(b["partition"]["structure_or_value_difference"]["task_ids"])
    tag = (f'<button class="tab" aria-controls="parity"><span>05 · 交易层复核</span>'
           f'<strong>固定参考动作</strong><b>{a["strict_matches"]} → {b["strict_matches"]} / {n}</b>'
           f'<span>仅比较数据库</span></button>')
    content = f"""<article id="parity"><div class="intro"><h2>如果每一步动作都给对了</h2>
    <span>无模型 · 未经过客服规划、确认和授权</span></div>
    <div class="grid"><section><h3>固定写操作，独立执行</h3>
    <div class="big">{b['strict_matches']} / {n}</div>
    <p>两种模式各从干净种子开始，复现官方执行成功的写操作，再由同一套官方数据模型计算完整数据库摘要，逐题正序、倒序各核对一次。
    主分母只取参考流程无异常且需要写入的 {n} 题。没有为 Agent 增加任何通过题。</p></section>
    <section><h3>完整分母</h3>{counts}<p>两套运行均使用原始严格匹配，保留所有参考异常。前述客服实验都使用默认按分模式。</p></section></div>
    <section><h3>为什么相同金额仍可能不同</h3>
    <p>例如 120.35 减 120，按分得到 0.35，而二进制浮点数直接相减得到 {120.35 - 120}。官方待发货改款的交易记录会保留后者。
    新增的可选沙箱模式只改变该交易记录的数值表示。客户预览、扣款、余额和授权仍使用分。两种模式使用独立数据库。</p>
    <p><b>新增严格一致题号</b>　{ids(recovered)}</p><p><b>仍有结构或数值差异</b>　{ids(outstanding)}</p>
    <p>多件商品改款时，本地逐件核对价格与规格。官方结果中符合复用最后一件规格特征的题号为 {ids(b['observed_last_variant_reuse']['task_ids'])}。
    本地保留逐件更新。</p><p>默认模式单纯金额尾差的最大绝对值为 {escape(a['largest_subcent_only_gap'])} 美元。</p></section></article>"""
    return tag, content


if __name__ == "__main__":
    directory = Path("reports/archive")
    (directory/"plan-flow.html").write_bytes(build(directory).encode("utf8"))
