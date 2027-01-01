"""Synthetic, offline V9 dashboard checks. Optional local browser, never an installed profile."""
from base64 import b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from evaluation.harness import v7_compare, v8_funnel, v8_parity, v9_audit, v9_report


SENTINEL = "</script><script>private_message()</script>"


def _trial(task, refs, build):
    success = (task + build) % (5 - build) == 0
    no_preview = not success and refs > 0 and task % 2 == 0
    actual = refs if success else int(not no_preview and refs > 1)
    row = dict.fromkeys(v7_compare.SUMS, 0)
    row.update(success=success, valid=True, aborted=False, reference_error=task == 109,
               stop="STOP" if success else "TRANSFER", db="pass" if success else "fail", nl="na",
               written=actual, matched=actual, turns=4, requests=10, input_tokens=15000,
               output_tokens=1500, tokens=16500, service_requests=5, service_input_tokens=3000,
               service_output_tokens=1000, service_tokens=4000, no_preview=no_preview,
               no_display=no_preview, private=SENTINEL)
    return row


def _report(names=("full82", "full90", "full91")):
    cases = []
    for task in range(114):
        refs = 0 if task >= 104 else 1 if task < 60 else 2 if task < 76 else 3
        case = dict(task=task, refs=refs, group=v7_compare.GROUPS[min(2, refs)], focus=task < 61,
                    reference_error=task == 109, dialogue=SENTINEL)
        case.update({name: _trial(task, refs, build) for build, name in enumerate(names)})
        cases.append(case)
    report = dict(version=1, cases=cases, groups={}, focus_ids=list(range(61)), notes=[SENTINEL],
                  settings=dict(model="glm-4-flashx-250414", trials=1, dialogue_limit=24, parallel=5),
                  parity={}, funnel={}, meter={})
    for group in v9_report.GROUPS:
        rows = [r for r in cases if group == "all" or group == r["group"] or
                group == ("focus" if r["focus"] else "nonfocus")]
        block = v7_compare._block(rows, names)
        block["safety"] = {n: v9_audit._safety(rows, n) for n in names}
        for name, summary in block["summary"].items():
            v9_audit._extend(summary, rows, name)
        if group == "all":
            report.update(block)
        else:
            report["groups"][group] = block
    for name in names:
        meter = dict.fromkeys(v9_report.METER, 0)
        meter.update(verified_trials=114, ok=1140, label=SENTINEL)
        report["meter"][name] = meter
        funnel, parity = {}, {}
        for c in cases:
            r = c[name]
            reason = ("success" if r["success"] else "no_preview" if r["no_preview"] else
                      "missing_commit" if r["written"] else "preview_no_commit" if c["refs"]
                      else "no_reference_db_different")
            funnel[c["task"]] = {reason}
            parity[c["task"]] = {"success" if r["success"] else "mismatch_other"}
        report["funnel"][name] = dict(all=v8_funnel._summary(funnel))
        report["parity"][name] = dict(all=v8_parity._summary(parity))
    return report


@pytest.mark.parametrize("names", [("full82", "full90"), ("full82", "full90", "full91")])
def test_allowlisted_dashboard_and_default_cli(tmp_path, monkeypatch, names):
    report = _report(names)
    data = v9_report.dashboard(report)
    assert data["names"] == list(names)
    assert data["scopes"]["multi"]["summary"]["full90"]["reference_operations"] == 116
    assert data["scopes"]["focus"]["summary"]["full90"]["planned"] == 61
    assert data["scopes"]["all"]["paired"]["full82_vs_full90"]["gains"] > 0
    low, high = data["scopes"]["all"]["summary"]["full90"]["interval"]
    assert low < report["summary"]["full90"]["success_per_planned"] < high
    assert "private_message" not in json.dumps(data)
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "reports" / "archive"
    target.mkdir(parents=True)
    (target / "plan-v9-full.json").write_text(json.dumps(report), encoding="utf8")
    assert v9_report.main([]) == 0
    html = (target / "plan-v9.html").read_text(encoding="utf8")
    assert "private_message" not in html and "https://" not in html and "http://" not in html
    script, = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
    digest = b64encode(sha256(script.encode("utf8")).digest()).decode("ascii")
    assert f"script-src 'sha256-{digest}'" in html
    with pytest.raises(SystemExit):
        v9_report.main([])
    with pytest.raises(SystemExit):
        v9_report.main(["--out", str(tmp_path / "not-html.json")])


@pytest.mark.parametrize("issue", ["pair", "rollup", "trace", "cohort", "stop", "usage", "risk", "partition"])
def test_reject_mismatches_or_untrusted_labels(issue):
    report = _report()
    if issue == "pair":
        report["paired"]["full82_vs_full90"]["p"] = 2.0
    elif issue == "rollup":
        report["groups"]["multi"]["summary"]["full90"]["exact_task"] += 1
    elif issue == "trace":
        report["cases"][0]["full90"]["matched"] += 1
    elif issue == "cohort":
        report["focus_ids"][-1] = 66
    elif issue == "stop":
        report["cases"][0]["full90"]["stop"] = SENTINEL
    elif issue == "usage":
        report["meter"]["full90"]["ok"] -= 1
    elif issue == "risk":
        report["safety"]["full90"]["affected_ids"].append(1)
    elif issue == "partition":
        report["funnel"]["full90"]["all"]["partition_ids"]["success"].append(1)
    with pytest.raises(ValueError):
        v9_report.render(report)


# Enabled explicitly for offline browser QA on a workstation with Node, Playwright
# and Chrome. No downloads, external pages or user browser profiles are required.
@pytest.mark.skipif(os.environ.get("ORDERWEAVE_BROWSER_TESTS") != "1", reason="local Chromium opt-in")
@pytest.mark.parametrize("names", [("full82", "full90"), ("full82", "full90", "full91")])
def test_responsive_dom(tmp_path, names):
    node = shutil.which("node")
    browser = os.environ.get("ORDERWEAVE_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    assert node and Path(browser).exists()
    path = tmp_path / "test.html"
    path.write_text(v9_report.render(_report(names)), encoding="utf8")
    env = dict(os.environ, NODE_PATH=str(Path(node).parent.parent / "node_modules"))
    subprocess.run([node, "-e", BROWSER, browser, path.as_uri(), str(len(names))], env=env,
                   cwd=tmp_path, check=True, timeout=60)


BROWSER = r"""
const {chromium} = require("playwright"), assert = require("node:assert/strict");
(async()=>{
 const browser=await chromium.launch({executablePath:process.argv[1],headless:true,
    args:["--disable-background-networking","--disable-component-update","--no-first-run"]});
 try{
   const page=await browser.newPage({offline:true});
   const errors=[];
   page.on("pageerror",e=>errors.push(e.message));
   page.on("console",e=>{if(e.type()==="error")errors.push(e.text())});
   page.on("request",r=>{if(!r.url().startsWith("file:"))errors.push("remote resource")});
   await page.goto(process.argv[2]);page.setDefaultTimeout(3000);
   assert.deepEqual(errors,[]);
   assert.equal(await page.locator("#versions button").count(),Number(process.argv[3]));
   assert.equal(await page.locator("#pair .big").evaluate(el=>getComputedStyle(el).color),"rgb(255, 255, 255)");
   for(const width of [1440,1024,768,390,320]){
     await page.setViewportSize({width,height:850});
     assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),String(width));
     assert.match(await page.innerText("#hit"),/114 题/);
     await page.click("#next");assert.match(await page.innerText("#pages"),/^2 /);
     await page.click("[data-group=multi]");assert.match(await page.innerText("#operations"),/116 笔/);
     await page.click("[data-group=focus]");assert.match(await page.innerText("#hit"),/61 题/);
     await page.click("[data-outcome=gains]");
     assert.equal(await page.inputValue("#outcome"),"gains");
     assert.ok(await page.locator(".item").count()>0);
     await page.click("#swap");
     assert.equal(await page.inputValue("#after"),"full82");
     await page.click("#reset");
     await page.locator(".cause").first().click();
     assert.notEqual(await page.inputValue("#reason"),"all");
     await page.click("#reset");
     await page.fill("#task","0");assert.equal(await page.locator(".item").count(),1);
     await page.click(".trial:not(.labels)");assert.ok(await page.locator(".more").isVisible());
     await page.fill("#task","999");assert.ok(await page.locator(".empty").isVisible());
     await page.click("#reset");await page.click("#swap");
     await page.selectOption("#state","risk");assert.ok(await page.locator(".empty").isVisible());
     await page.click("#reset");
     assert.ok(await page.evaluate(()=>!document.body.innerText.match(/undefined|NaN|Infinity/)));
   }
   assert.deepEqual(errors,[]);
 }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
"""
