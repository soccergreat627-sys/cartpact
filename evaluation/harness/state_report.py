"""Self-contained report from sanitized manifests and paired evidence only."""
from __future__ import annotations

import argparse
from hashlib import sha256
from html import escape
import json
from pathlib import Path

from . import flow_report as flow, plan_report as ui

FRESH = "bda9473341b5488381b90ec00a7f40dc036ade4e28cbb526e84dffaaef41fbcb"
FRESH2 = "ebbff82cf529f0717985e7c74751471430a826c04a527f23ad1a0ac8ba50d73a"
LABELS = ("V5.3", "V6", "V6.1")
FRESH3 = "4e5f4cf2d1e6e7f8cff57d675eef0eced6a7864ce741e35a8776e07e139f49c7"
FRESH4 = "4bc63dee4033708a537d91a6361c5df065c9b2c241af651e77a4936821de216d"


def matrix(headers, rows):
    head = "".join(f'<th scope="col">{escape(str(h))}</th>' for h in headers)
    body = []
    for row in rows:
        ui.check(len(row) == len(headers))
        cells = "".join(f"<td>{escape(str(v))}</td>" for v in row[1:])
        body.append(f'<tr><th scope="row">{escape(str(row[0]))}</th>{cells}</tr>')
    return (f'<div style="max-width:100%;overflow-x:auto"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def load(directory, key):
    return json.loads((directory/f"plan-state-{key}.json").read_text("utf8"))


def verify(records, tag):
    pair, audit, stages = records
    arms = dict(before="full53", after="full"+tag[1:])
    ui.check(stages["arms"] == arms and set(audit["batches"]) == set(arms.values()))
    ui.check(len(stages["cases"]) == pair["before"]["planned"] == pair["after"]["planned"] == 114)
    ui.check(stages["reference_operations"] == 176)
    ui.check({r["task"] for r in stages["cases"]} == set(range(114)))
    ui.check([r["planned"] for r in stages["groups"]] == [10, 60, 44])
    ui.check(pair["before"]["success"] == 11 and pair["before"]["reference_errors"] == 15)
    for side in ("before", "after"):
        stats = stages[side]
        ui.check(stats["agenda"]["scopes"] == sum(c[side]["agenda"]["scopes"] for c in stages["cases"]))
        ui.check(stats["multi_tasks"] == 44 and stats["agenda"]["all_matched"] <= stats["multi_two_matched"])
    return dict(pair, arms=arms), audit, stages


def result(directory, tag):
    records = [load(directory, tag+"-"+suffix) for suffix in ("paired", "outcomes", "stages")]
    for key, value in records[-1]["hashes"].items():
        ui.check(key in ("paired", "outcomes"))
        ui.check(value == sha256((directory/f"plan-state-{tag}-{key}.json").read_bytes().replace(b"\r\n", b"\n")).hexdigest())
    return verify(records, tag)


def progression(early, final):
    ui.check(early[0]["before"] == final[0]["before"] and early[2]["before"] == final[2]["before"])
    stats = []
    for records, side in ((final, "before"), (early, "after"), (final, "after")):
        pair, _, stages = records
        groups = stages["groups"]
        multi = [c[side] for c in stages["cases"] if len(c["goals"]) >= 2]
        ui.check(len(multi) == 44)
        hits = {stage:sum(stage in c["stages"] for c in multi) for stage in
                ("target_bound", "preview", "committed", "passed")}
        ui.check(hits["passed"] == groups[2][side]["success"])
        stats.append((dict(pair[side], by_size=[g[side]["success"] for g in groups]),
                      stages[side], dict(hits, matched=sum(c["matched"] for c in multi))))
    def table(rows):
        return matrix(["统计口径", *LABELS], [(label, *(ui.integer(fn(*args)) for args in stats))
                                                for label, fn in rows])
    targets = table([
        ("整题严格通过 / 114", lambda p, t, m:p["success"]),
        ("无参考写入题通过 / 10", lambda p, t, m:p["by_size"][0]),
        ("单笔题通过 / 60", lambda p, t, m:p["by_size"][1]),
        ("多笔题通过 / 44", lambda p, t, m:m["passed"]),
        ("清单命中动作和订单 / 176", lambda p, t, m:t["agenda"]["scopes"]),
        ("多笔题全部目标进入清单 / 44", lambda p, t, m:t["agenda"]["all_scopes"]),
        ("写入总数", lambda p, t, m:p["authorization"]["writes"]),
        ("参考动作及参数命中 / 176", lambda p, t, m:t["matched"]),
        ("未匹配参考动作的写入", lambda p, t, m:p["authorization"]["writes"]-t["matched"]),
        ("多笔题覆盖全部参考动作 / 44", lambda p, t, m:t["agenda"]["all_matched"]),
        ("仅差不足一美分的流水", lambda p, t, m:t["amounts"].get("only_subcent",0)),
        ("写入审计告警", lambda p, t, m:p["authorization"]["flagged_writes"])])
    skips = table([
        ("未形成预览 / 104", lambda p, t, m:t["agenda"]["no_preview"]),
        ("同意后缺少执行回执的题", lambda p, t, m:t["agenda"]["no_record"]),
        ("重复对话中止", lambda p, t, m:t["agenda"].get("simulator_cycle",0)),
        ("用尽轮次", lambda p, t, m:t["agenda"].get("dialogue_limit",0)),
        ("无效会话", lambda p, t, m:p["invalid"]),
        ("参考异常", lambda p, t, m:p["reference_errors"]),
        ("服务端模型请求", lambda p, t, m:p["usage"]["service_requests"]),
        ("服务端 token", lambda p, t, m:p["usage"]["service_tokens"])])
    multiple = table([
        ("至少绑定过一个目标", lambda p, t, m:m["target_bound"]),
        ("至少形成过一份预览", lambda p, t, m:m["preview"]),
        ("至少提交过一笔", lambda p, t, m:m["committed"]),
        ("覆盖全部参考动作", lambda p, t, m:t["agenda"]["all_matched"]),
        ("严格通过", lambda p, t, m:m["passed"]),
        ("按笔计 · 参考动作命中 / 116", lambda p, t, m:m["matched"])])
    return f"""<section><h3>先看 44 道多笔题</h3>{multiple}
    <p>前五项分别按题计数。绑定、预览和提交各自记录是否发生过一次，三者可能指向不同的订单。
    最后一行按操作计数。V6 第 11、29、97 题都已匹配两笔，仍分别因对话超限、语言判分或数据库终态失败。</p></section>
    <div class="grid"><section><h3>三个冻结版本 · 从清单到结果</h3>{targets}
    <p>清单对照最终保存的历史任务，按动作和订单扣除重复，不核对参数。提交匹配按真实操作账本复核参数和次数。
    覆盖率不扣除多写。例如 V6 第 13、84 题各命中 1 笔参考退货，实际各写入 2 笔，整库均未通过。
    未匹配的写入可能涉及不同参数、其他操作或多余次数。授权审计只能核对流程及范围，不能保证理解正确。
    金额诊断按实际提交顺序重放，先重现原始数据库，再只切换支付差额的数值表示并核对参考终态。
    诊断不补分。</p></section>
    <section><h3>卡在哪一步</h3>{skips}<p>未形成预览只统计有参考写入的题。“同意后缺少执行回执”按题去重，
    一题可能同时触发多类问题。参考异常与无效会话也可能重叠。</p></section></div>"""


def fresh_view(directory, second=False):
    suffix = "2" if second else ""
    fresh, probe = [load(directory, key+suffix) for key in ("fresh", "receipts")]
    ui.check(fresh["tasks"] == probe["tasks"] == (FRESH2 if second else FRESH))
    ui.check(probe["offline"] and probe["eligible"] == len(probe["rows"]))
    expected = {(c["task"], side):c[side] for c in fresh["cases"] for side in ("before", "after")
                if c[side]["completed"] == 2 and not c[side]["unexpected"] and not c[side]["flagged"]}
    for row in probe["rows"]:
        data = expected.pop((row["task"],row["side"]))
        ui.check(row["cents"] is row["observed"] is data["db"])
    ui.check(not expected)
    counts = [sum(x["side"] == side and not x["cents"] and x["tau2-float"] and
                  x["difference"] == "subcent_amount_only" for x in probe["rows"]) for side in ("before","after")]
    version = "V6.2" if second else "V6.1"
    title = "06 · 第二套新题" if second else "03 · 第一套新题"
    tab, body = (x.replace("V2","V5.3").replace("V3b",version).replace("独立专项",title)
                 .replace("代码冻结后另行编题。", f"独立编写并封存，冻结 {version} 后再运行。")
                 for x in ui.challenge(fresh))
    if second:
        tab = tab.replace('aria-controls="custom"', 'aria-controls="fresh2"')
        body = body.replace('id="custom"', 'id="fresh2"')
    info = f"""<section><h3>金额差异复核</h3><p>按真实执行顺序重放两笔操作都完成且未触发审计告警的
      {len(probe['rows'])} 条轨迹。只更换金额表示即可复现参考终态的失败样本，V5.3 有 {counts[0]} 条，
      {version} 有 {counts[1]} 条。原始成绩不变。两组新题使用不同客户和任务组合，不能直接比较两组百分比。</p></section>"""
    return tab, body.replace("</article>",info+"</article>")


def release_views(directory):
    new = load(directory, "fresh63")
    ui.check(new["tasks"] == FRESH3)
    tab, body = (x.replace("V2", "V5.3").replace("V3b", "V6.3").replace("独立专项","07 · 第三套新题")
                 .replace("代码冻结后另行编题。", "独立出题，与前两组用户无重叠，冻结 V6.3 后运行。")
                 .replace('aria-controls="custom"', 'aria-controls="fresh3"')
                 .replace('id="custom"', 'id="fresh3"') for x in ui.challenge(new))
    rows, changes = [], []
    for i, key in enumerate(("fresh", "fresh2"), 1):
        prior = load(directory, key)
        again = load(directory, f"repeat63-{i}")
        ui.check(again["tasks"] == prior["tasks"] and again["code"] == prior["code"])
        ui.check(again["before"] == prior["before"])
        ui.challenge(again)
        a, b, c = prior["before"], prior["after"], again["after"]
        rows.append((f"第 {i} 套",a["success"],b["success"],c["success"],c["completed"],c["unexpected"]))
        for x,y in zip(prior["cases"],again["cases"]):
            ui.check(x["task"] == y["task"] and x["before"] == y["before"] and x["operations"] == y["operations"])
            changes.append((f'{i} · {x["task"]}',"、".join(flow.ACTIONS[k] for k in x["operations"]),
                            *("通过" if z["success"] else "未过" for z in (x["before"],x["after"],y["after"]))))
    total = sum(row[3] for row in rows)
    repeat = f"""<button class="tab" aria-controls="repeat63"><span>08 · 已见题回归</span>
        <strong>V6.3 两组合计</strong><b>{total} / 24</b><span>单独回放，未并入新题</span></button>"""
    stat = matrix(["已见题","V5.3","首次候选","V6.3","执行目标 / 24","意外写入"],rows)
    details = matrix(["组 · 题","操作组合","V5.3","首次候选","V6.3"],changes)
    review = f"""<article id="repeat63"><div class="intro"><h2>修补后重跑前两套题</h2>
      <span>每套 12 题</span></div><section><h3>同题复测</h3>
      <p>第一套的首次候选为 V6.1，第二套为 V6.2。复用各组 V5.3 的完整原始对照，只重新运行候选。
      这 24 题已经用于排查付款、身份和地址问题。第三套才是 V6.3 的独立检验。</p>{stat}</section>
      <section><h3>逐题成绩</h3>{details}</section></article>"""
    fourth = load(directory, "fresh64")
    ui.check(fourth["tasks"] == FRESH4)
    last = tuple(x.replace("V2", "V5.3").replace("V3b", "V6.4").replace("独立专项","09 · 第四套新题")
                 .replace("代码冻结后另行编题。", "第四套由独立出题者封存，与前三组用户无重叠，冻结 V6.4 后运行。")
                 .replace('aria-controls="custom"', 'aria-controls="fresh4"')
                 .replace('id="custom"', 'id="fresh4"') for x in ui.challenge(fourth))
    return [(tab,body), (repeat,review),last]


def reminder_probe(directory, controls):
    probe = load(directory, "scope62")
    cases = probe["cases"]
    ui.check(probe["on_seen_tasks"] and probe["all_controls"] == len(controls) == 44)
    ui.check(len(cases) == len({r["task"] for r in cases}) == probe["planned"] == 5)
    by_id = {c["task"]: c["after"] for c in controls}
    for row in cases:
        ui.check(row["before"]["mixed"] >= 5)
        for field in ("success", "matched", "written", "turns", "aborted"):
            ui.check(row["before"][field] == by_id[row["task"]][field])
    def change(row, key):
        return f'{int(row["before"][key])} → {int(row["after"][key])}'
    labels = ("mixed", "pending", "turns", "written", "matched", "success")
    for s in flow.SIDES:
        for key in labels:
            ui.check(sum(c[s][key] for c in cases) == probe[s][key])
    grid = matrix(["题号", "同时询问其他任务", "有待确认项的轮数", "轮数", "写入", "命中", "整题通过"],
                  [(c["task"], *(change(c, key) for key in labels)) for c in cases + [dict(task="合计", **probe)]])
    return f"""<section><h3>单独复测 · 待确认时延后其他任务的提醒</h3>
      <p>V6.2 在 {probe["affected"]} 道题的 {probe["mixed"]} 轮中，一边有操作等待确认，一边询问是否继续其他任务。
      选择出现至少 5 次的全部题，只改提醒逻辑，重新运行顾客、客服和评测流程。表内 0 表示未过，1 表示通过。</p>
      {grid}<p>按已观察到的问题挑题，不能用于估计泛化通过率。真实模型生成会波动，减少特定话术也不能证明所有歧义都消失。</p></section>"""


def focused(directory, final):
    data = load(directory, "focus62")
    cases = data["cases"]
    baseline = {c["task"]:c for c in final[2]["cases"] if len(c["goals"]) >= 2}
    ui.check({r["task"] for r in cases} == baseline.keys() and len(cases) == data["planned"] == 44)
    ui.check(data["references"] == sum(len(c["goals"]) for c in cases) == 116)
    for r in cases:
        c = baseline[r["task"]]
        ui.check(c["goals"] == r["goals"] and c["before"]["matched"] == r["before"]["matched"])
        ui.check(("passed" in c["before"]["stages"]) == r["before"]["success"])
    names = ("V5.3", "V6.2")
    rows = []
    for key, label in (("success","整题通过 / 44"), ("written","写入总数"), ("matched","参考动作命中 / 116"), ("all_matched","覆盖全部参考动作的题"),
                       ("scopes","清单命中订单和动作 / 116"), ("aborted","异常中止"), ("reference_error","参考异常"),
                       ("subcent_only","仅差不足一美分的流水"), ("unsubmitted","同意后缺回执的题"), ("turns","总轮数")):
        vals = [sum(c[s][key] for c in cases) for s in flow.SIDES]
        ui.check(vals == [data[s][key] for s in flow.SIDES])
        rows.append((label,*vals))
    a,b = rows[0][1:]
    stats = data["paired"]["all_trials_pass"]
    changed = ui.table(["指标",*names],rows)
    details = matrix(["题号","目标",*names],[(c["task"],"、".join(flow.ACTIONS[g] for g in c["goals"]),
         *(("通过" if c[s]["success"] else "未过")+f' · {c[s]["matched"]}/{len(c["goals"])}' for s in flow.SIDES))
         for c in cases])
    tab = f"""<button class="tab" aria-controls="focus"><span>05 · 多笔题专项</span><strong>V5.3 → V6.2</strong>
      <b>{a} → {b} / 44</b><span>仅含多笔题</span></button>"""
    body = f"""<article id="focus"><div class="intro"><h2>44 道多笔任务</h2><span>共 116 笔参考写入</span></div>
      <div class="grid"><section><h3>新旧版对照</h3>{changed}</section>
      <section><h3>复测方法</h3><p>按参考写入次数筛选全部多笔题。复用 V5.3 全量运行的原始结果，V6.2 每题重跑一次。
      没有重跑另外 70 题，不推算 114 题成绩。</p>
      <p>同题转好 {len(stats["gains"])} 道，退步 {len(stats["losses"])} 道。双侧精确 McNemar
      p = {stats["exact_mcnemar_two_sided_p"]:.4f}。V6.2 有 {ui.integer(data["authorization"]["writes"])} 笔写入，
      其中 {ui.integer(data["authorization"]["flagged_writes"])} 笔触发授权时序或范围告警。该检查无法识别所有自然语言误解。</p>
      <p>这一轮检查复述去重、按单恢复下一项、付款续答和地址来源。各项一起变更，不能分摊为单项的收益。</p></section></div>
      <section><h3>整题结果和动作匹配数</h3>{details}</section></article>"""
    return tab,body.replace("</article>", reminder_probe(directory, cases)+"</article>")


def build(directory):
    early, final = [result(directory, k) for k in ("v6", "v61")]
    pair, audit, stages = final
    def batch(num, title, label, records):
        tab, body = ui.batch((num, title, label, 114), *records)
        return tab.replace("V2","V5.3"), body.replace("V2","V5.3")
    tab, body = batch("01", "τ² Retail 全量", "V6.1", final)
    body = body.replace('<section class="cases">', progression(early, final)+'<section class="cases">')
    views = [(tab, body)]
    views.append(tuple(x.replace("V3c","V5.3").replace("V4","V6.1")
                       .replace("V6.1 的证据不足还包括条件、否定和无效分句，不能把次数变化直接换算成模型能力变化。",
                                "新版本会在进入清单前过滤部分无效提议，校验次数不能直接反映模型能力。")
                       for x in flow.flows(stages, pair)))
    views.append(fresh_view(directory))
    views.append(batch("04", "中间版完整记录", "V6", early))
    views.extend([focused(directory, final), fresh_view(directory, second=True)])
    views.extend(release_views(directory))
    page = ui.PAGE.replace("任务编排配对评测", "多任务执行复盘")
    start, end = page.index("<h1>"), page.index("</div></header>")
    delta = pair["after"]["success"] - pair["before"]["success"]
    multi = stages["groups"][2]
    changes = [g["after"]["success"] - g["before"]["success"] for g in stages["groups"]]
    ui.check(sum(changes) == delta)
    headline = f"""<h1>114 道题，哪些操作真正办完了？</h1>
    <p>V6.1 比 V5.3 的整题通过数变化为 {delta:+d} 道。需要多笔写入的 44 题中，
    通过数从 {multi["before"]["success"]} 到 {multi["after"]["success"]}。无参考写入题净变化 {changes[0]:+d} 道，单笔题净变化 {changes[1]:+d} 道。
    每版每题一次，全部中止和参考异常保留。</p>
    <p>三版都用 GLM-4-FlashX-250414，顾客和裁判也用同一模型。历史题均已用于开发，
    金额按分，最多 24 轮。V6.2 复测全部多笔题。四套各 12 道新题使用固定顾客脚本，成绩单列。V6.3 和 V6.4 只测了专项。</p>"""
    page = page[:start] + headline + page[end:]
    css = """nav{grid-template-columns:repeat(3,minmax(0,1fr))}
    @media(max-width:950px){nav{grid-template-columns:repeat(2,minmax(0,1fr))}}
    @media(max-width:600px){nav{grid-template-columns:1fr}.task summary span{overflow-wrap:anywhere}}
    .trace em{margin:2px 3px 2px 0}.cases table{margin-bottom:10px}"""
    page = (page.replace("</style>", css+"</style>").replace("__TABS__", "".join(t for t, _ in views))
            .replace("__REPORTS__", "".join(p for _, p in views)))
    return "\n".join(line.rstrip() for line in page.splitlines()) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reports", type=Path, default=Path("reports/archive"))
    folder = parser.parse_args().reports
    (folder/"plan-state.html").write_text(build(folder), encoding="utf8", newline="\n")
