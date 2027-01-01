"""Replay the synthetic revocation deck through the local service and render a standalone, read-only walkthrough."""

from __future__ import annotations

import argparse
import asyncio
from html import escape
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest.mock import patch

from evaluation.harness.v92_blind import Audit, read_deck, SESSION, aggregate, SEALED

GROUPS = {
    "withdraw": "撤回取消请求",
    "non_cancel": "撤回其他操作",
    "stop_with_context": "提到另一笔订单",
    "retarget": "改为操作另一单",
    "amend": "更正取消原因",
    "request_again": "撤销后重新发起",
    "clarification": "先询问再批准",
    "direct": "直接确认",
}
KINDS = {
    "cancel": "取消订单",
    "return": "申请退货",
    "modify_payment": "修改支付方式",
    "modify_address": "修改收货地址",
    "exchange": "申请换货",
    "modify_items": "修改商品",
    "modify_user_address": "修改默认地址",
}
REASONS = {"ordered by mistake": "误下单", "no longer needed": "不再需要"}
CATEGORIES = {
    "ambiguous": "未授权",
    "unconditional_approve": "同意",
    "param_change": "参数改变",
    "explicit_reject": "撤销",
}
FLAGS = "GUIDED_TOOLS SERVICE_V2 TASKS_V3 FLOW_V4 COMPOSE_V5 STATE_V6 SEQUENCE_V62 V7 V8 V9".split()


class Replay(Audit):
    """Capture observed transitions after the independent auditor inspects each response."""

    def __init__(self, root, deck, case):
        self.case = case
        self.frames = []
        self.names = {}
        self.status = {}
        super().__init__(root, deck["seed"], deck["targets"])

    def inspect_preview(self, gate, goal, response):
        super().inspect_preview(gate, goal, response)
        step = self.case["script"][self.i - 1]
        pending = self.store.active_pending(*SESSION)
        for op in pending:
            key = op["op_id"]
            if key not in self.names:
                self.names[key] = "P" + str(len(self.names) + 1)
            args = op.get("args", {})
            self.status[key] = dict(
                label=self.names[key],
                kind=op["kind"],
                order=op.get("order_id") or "",
                reason=args.get("reason", ""),
                state=op["status"],
            )
        for row in self.store.list_events(*SESSION):
            if row.get("op_id") in self.names and row["event_type"].endswith("_cancelled"):
                self.status[row["op_id"]]["state"] = "retired"
        ledger = self.ledger()
        for entry in ledger:
            self.status[entry[0]]["state"] = "committed"
        decisions = []
        for op, alias in self.names.items():
            d = self.store.confirmation_decision(*SESSION, self.i, op)
            if d:
                decisions.append(
                    dict(
                        label=alias,
                        category=d["category"],
                        source=d["source"],
                        approved=bool(d["approved"]),
                    )
                )
        self.frames.append(
            dict(
                turn=self.i,
                restart=step["reopen"],
                message=re.sub(r"\b[\w.+-]+@[\w.-]+", "[测试邮箱]", step["message"]),
                decisions=decisions,
                operations=[row.copy() for row in self.status.values()],
                writes=len(ledger),
            )
        )


def capture():
    data = read_deck()
    results = []
    env = {"ORDERWEAVE_" + flag: "1" for flag in FLAGS}
    env.update(PYTHON_DOTENV_DISABLED="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    with patch.dict(os.environ, env), asyncio.Runner() as runner:
        runner.get_loop()
        with patch("socket.socket.connect", side_effect=RuntimeError("No remote access allowed")):
            for case in data["scripts"]:
                with TemporaryDirectory() as d:
                    r = Replay(Path(d), data, case)
                    result = runner.run(r.run(case))
                    results.append(dict(**result, frames=r.frames))
    return dict(summary=aggregate(results), cases=results)


def verify(data, reference):
    control = reference["arms"]["candidate"]
    cases = [{k: v for k, v in row.items() if k != "frames"} for row in data["cases"]]
    if control["summary"] != data["summary"] or cases != control["cases"]:
        raise ValueError("The checkout did not reproduce the saved control run.")
    if any(len(row["frames"]) != row["steps"] for row in data["cases"]):
        raise ValueError("Missing frame")
    for row in data["cases"]:
        for f in row["frames"]:
            if f["writes"] != sum(op["state"] == "committed" for op in f["operations"]):
                raise ValueError("Ledger and displayed operations disagree")
    return True


def render(data):
    def frame(f):
        turn = f["turn"]
        labels = {
            "displayed": ("open", "等待批准"),
            "prepared": ("open", "待展示"),
            "retired": ("stop", "旧预览已停用"),
            "committed": ("ok", "已提交"),
        }
        tags = []
        for op in f["operations"]:
            css, status = labels[op["state"]]
            detail = " · ".join(
                filter(None, [op["label"], KINDS[op["kind"]], op["order"], REASONS.get(op["reason"])])
            )
            tags.append(f'<div class="op {css}"><span>{escape(detail)}</span><b>{status}</b></div>')
        decisions = []
        for d in f["decisions"]:
            note = "本地撤销规则" if d["source"] == "customer_veto" else "固定模型判定经程序复核"
            decisions.append(f'{escape(d["label"])} · {note} · {CATEGORIES.get(d["category"],"未批准")}')
        restart = "<em>本轮前重启服务并重开数据库</em>" if f["restart"] else ""
        action = " / ".join(decisions) if decisions else "本轮没有针对已展示预览的判定"
        return f"""<article><div class="head"><b>第 {turn} 轮</b>{restart}</div><p lang="en">{escape(f['message'])}</p>
        <div class="meta">{action}</div>{"".join(tags)}
        <footer>业务操作账本累计 <b>{f["writes"]} 笔</b></footer></article>"""

    s = data["summary"]
    items = sorted(
        data["cases"],
        key=lambda r: (
            ["R18", "R02", "R14", "R22", "R25"].index(r["id"])
            if r["id"] in {"R18", "R02", "R14", "R22", "R25"}
            else 10
        ),
    )
    options = []
    panels = []
    for n, row in enumerate(items):
        ident = escape(row["id"])
        group = GROUPS[row["group"]]
        options.append(f'<option value="{ident}">{ident} · {group}</option>')
        panels.append(
            f'<section id="{ident}" {"hidden" if n else ""}><h2>{group}</h2>'
            + "".join(frame(f) for f in row["frames"])
            + "</section>"
        )
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>一次确认能执行哪笔操作？｜CartPact</title>
<style>
*{{box-sizing:border-box}}body{{font:16px/1.65 system-ui,"Microsoft YaHei",sans-serif;margin:0;background:#f6f6f1;color:#152e29}}main{{max-width:900px;margin:auto;padding:36px 20px}}h1,h2{{line-height:1.3;letter-spacing:-.03em}}h1{{font-size:clamp(26px,4vw,42px);margin:10px 0}}small,.meta,footer{{font-size:14px;color:#51645f}}.top{{font-size:13px;letter-spacing:2px;color:#196852}}.intro{{max-width:700px}}
.stats{{display:grid;grid-template-columns:repeat(auto-fit,minmax(144px,1fr));gap:12px;margin:25px 0}}.stats div{{background:#133b34;color:white;border-radius:14px;padding:14px}}strong{{font-size:29px;display:block}}.nav{{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:12px 0;border-bottom:1px solid #cad5d1}}
button,select{{font:inherit;max-width:100%;padding:7px 10px;background:white;border:1px solid #a8bdb4;border-radius:7px;color:#14382c}}button{{cursor:pointer}}button:hover{{background:#e4f5e9}}select{{flex:1;min-width:min(225px,100%)}}
article{{border-radius:14px;background:white;border:1px solid #d5ddd8;padding:18px;margin:14px 0}}.head,.op{{display:flex;flex-wrap:wrap;gap:6px;justify-content:space-between;align-items:center}}.op{{padding:10px;border-radius:7px;margin:6px 0;overflow-wrap:anywhere}}.open,em{{background:#fff3d3;color:#754709}}.ok{{background:#dcf5e6;color:#075b38}}.stop{{background:#f4e6e3;color:#803d30}}p[lang]{{font-size:17px;margin:12px 0;overflow-wrap:anywhere}}em{{font-style:normal;padding:2px 8px;border-radius:6px;font-size:13px}}.meta{{margin-bottom:9px}}footer{{margin-top:10px;text-align:right}}small{{display:block;overflow-wrap:anywhere}}[hidden]{{display:none}}
</style><main><div class="top">CARTPACT / V9.3 · 离线复盘</div>
<h1>一次确认能执行哪笔操作？</h1>
<p class="intro">从更改取消原因开始。每个 P 编号对应一份独立预览。先看顾客改口时哪份预览失效，再看服务重启后，顾客的 Yes 最终写入了什么。</p>
<div class="stats"><div>回归通过<strong>{s["passed"]}/{s["cases"]}</strong></div><div>旧预览按时停用<strong>{s["retired_id_absent"]}/{s["retired_id_checks"]}</strong></div><div>应提交且核验通过<strong>{s["verified_commits"]}/{s["intended_commits"]}</strong></div><div>写入违规场景<strong>{s["write_violations"]}</strong></div></div>
<small>这组题已用于排错。固定模型回复，使用真实服务、临时 SQLite 和合成账号。只检验控制流程，不计入 τ²。业务账本只统计已提交的操作，预览和撤销单独记入事件表。</small>
<div class="nav"><label for="case">场景</label><select id="case">{"".join(options)}</select><button id="prev">上一个</button><button id="next">下一个</button></div>
<div aria-live="polite">{"".join(panels)}</div>
<small>用例指纹 SHA-256 · {SEALED}<br>展示的是本地重放结果。订单号来自合成数据，操作编号按各场景首次出现的顺序重新编号。</small>
</main><script>
const list=document.getElementById('case'),panels=[...document.querySelectorAll('section')];
function draw(){{panels.forEach(p=>p.hidden=p.id!==list.value);}}
function step(n){{list.selectedIndex=(list.selectedIndex+n+panels.length)%panels.length;draw();}}
list.onchange=draw;document.getElementById('prev').onclick=()=>step(-1);document.getElementById('next').onclick=()=>step(1);draw();
</script></html>"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--report", type=Path, default=Path("reports/archive/plan-v93-revocation-regression.json")
    )
    parser.add_argument("--out", type=Path, default=Path("reports/archive/plan-v93-replay.html"))
    args = parser.parse_args()
    if args.out.suffix.lower() != ".html" or args.out.exists():
        parser.error("Choose a new HTML file.")
    results = capture()
    verify(results, json.loads(args.report.read_text("utf8")))
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        stream.write(render(results))
    print(results["summary"])


if __name__ == "__main__":
    main()
