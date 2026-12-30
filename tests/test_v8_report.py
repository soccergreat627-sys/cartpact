"""Synthetic full-size audits. No run directories, credentials or browser connection."""
from base64 import b64encode
from hashlib import sha256
import json
import re
import shutil
import subprocess

import pytest

from evaluation.harness import v7_compare, v8_progress, v8_report


NAMES = ("full61", "full76", "full80", "full81")
SENTINEL = "</script><script>private_message()</script>"


def _case(task, name, refs):
    wins = {"full61": {0, 3, 69}, "full76": {69}, "full80": {0, 2, 69, 82}, "full81": {3, 82}}
    success = task in wins[name]
    written = int(success and refs > 0)
    preview = bool(refs and not written)
    status = dict.fromkeys(v7_compare.SUMS, 0)
    status.update(success=success, valid=task != 113, aborted=task == 112, reference_error=task == 113,
                  stop="USER_STOP" if task != 112 else "DIALOGUE_LIMIT",
                  db="pass" if success else "fail", nl="na", turns=3, written=written, matched=written,
                  requests=5, input_tokens=70, output_tokens=30, tokens=100, service_input_tokens=30,
                  service_output_tokens=10, service_tokens=40, service_requests=2, no_preview=preview,
                  no_display=preview, private=SENTINEL)
    return status


def _report(names=NAMES):
    cases = []
    for task in range(114):
        refs = 1 if task < 40 else 2 if task < 80 else 0
        row = dict(task=task, refs=refs, focus=task < 61, group=v7_compare.GROUPS[refs],
                   reference_error=task == 113, note=SENTINEL)
        row.update({name: _case(task, name, refs) for name in names})
        cases.append(row)
    groups = {key: v7_compare._block([row for row in cases if row["group"] == key], names)
              for key in v7_compare.GROUPS}
    groups.update(focus=v7_compare._block(cases[:61], names), nonfocus=v7_compare._block(cases[61:], names))
    return dict(version=1, cases=cases, groups=groups, focus_ids=list(range(61)), notes=[SENTINEL],
                **v7_compare._block(cases, names))


def _event(case, before):
    step = dict.fromkeys(v8_progress.REPLIES, 0)
    step.update(slot="order", reply_turn=2, prompt_turn=1, model_calls=int(not before),
                model_turns=int(not before), replan_turns=int(not before),
                repeat_question=int(before), planner_turns=int(not before))
    last = dict(step, reply_turn=3, prompt_turn=2, writes=case["written"])
    return dict(status="complete", valid=case["valid"], success=case["success"], aborted=case["aborted"],
                reference_error=case["reference_error"], first_bound_turn=1,
                turns=3, prompt_turns=2, repeated_prompt_turns=int(before), reply_turns=2, unanswered=0,
                writes_since_reply=case["written"], handoffs_since_reply=0, plan_requests=2*step["model_calls"],
                transfer_end=False, request_gap=False, replies=[step, last], extra=SENTINEL,
                **{key: step[key]+last[key] for key in v8_progress.COUNTERS})


def _progress(report, name="full80"):
    rows = [dict(task=r["task"], before=_event(r["full76"], True), after=_event(r[name], False))
            for r in report["cases"] if r["focus"]]
    summary = {side: v8_progress.summarize([r[side] for r in rows]) for side in ("before", "after")}
    return dict(version=1, batch=name, partial=False, cases=rows, notes=[SENTINEL],
                coverage=dict(focus=61, planned=61, planned_ids=list(range(61)), paired=61), **summary)


def test_focus_breakdown_checks_every_member_before_embedding():
    report = _report()
    data = v8_report.dashboard(report)
    batches = {}
    for batch in data["candidates"]:
        groups = {"success": [], "no_preview": []}
        for row in data["cases"]:
            if row["focus"]:
                groups["success" if row[batch]["success"] else "no_preview"].append(row["task"])
        batches[batch] = {"focus": {"partition_ids": groups}}
    assert '"funnel":' in v8_report.render(report, funnel={"batches": batches})
    groups["no_preview"].append(999)
    with pytest.raises(ValueError):
        v8_report.render(report, funnel={"batches": batches})


def test_projection_and_exact_pairs():
    report = _report()
    data = v8_report.dashboard(report, [_progress(report, name) for name in NAMES[2:]])
    assert set(data["progress"]) == {"full80", "full81"}
    assert data["progress"]["full80"]["full76"]["reply"]["repeat_question"] == 122
    assert data["progress"]["full80"]["full80"]["first_reply"]["replan_turns"] == 61
    assert data["scopes"]["all"]["paired"]["full61_vs_full80"] == dict(
        gains=2, losses=1, both_pass=2, both_fail=109, p=1.0)
    assert data["scopes"]["focus"]["summary"]["full80"]["success"] == 2
    assert data["scopes"]["all"]["summary"]["full80"]["tokens"] == 11400
    assert data["scopes"]["nonfocus"]["summary"]["full81"]["invalid"] == 1
    assert len(data["cases"]) == 114
    assert "private_message" not in json.dumps(data)


@pytest.mark.parametrize("problem", ["bad-id", "bad-counter", "pair", "focus", "different-batch",
                                      "partial", "duplicate", "missing", "events", "stats"])
def test_mismatches_rejected(problem):
    report = _report()
    progress = _progress(report)
    sources = [progress]
    if problem == "bad-id":
        report["cases"][1]["task"] = 0
    elif problem == "bad-counter":
        report["cases"][2]["full80"]["tokens"] = SENTINEL
    elif problem == "pair":
        report["groups"]["focus"]["paired"]["full76_vs_full80"]["gain_ids"] = [1, 2]
    elif problem == "focus":
        report["focus_ids"].pop()
    elif problem == "different-batch":
        progress["batch"] = "pilot80"
    elif problem == "partial":
        progress["partial"] = True
    elif problem == "duplicate":
        sources.append(progress)
    elif problem == "missing":
        progress["cases"].pop()
    elif problem == "events":
        progress["cases"][0]["after"]["writes"] += 1
    elif problem == "stats":
        progress["after"]["reply"]["turns"] += 1
    with pytest.raises(ValueError):
        v8_report.dashboard(report, sources)


def test_render_cli_offline_new_file_only(tmp_path):
    paths = [tmp_path / p for p in ("report.json", "progress.json", "second.json")]
    report = _report()
    for path, data in zip(paths, [report, _progress(report), _progress(report, "full81")], strict=True):
        path.write_text(json.dumps(data), encoding="utf8")
    out = tmp_path / "offline.html"
    args = ["--report", str(paths[0]), "--progress", str(paths[1]), str(paths[2]), "--out", str(out)]
    assert v8_report.main(args) == 0
    html = out.read_bytes().decode("utf8")
    assert "旧版最高" in html and "目标筛选基线" in html
    assert "private_message" not in html and "http:" not in html and "https:" not in html
    assert html.count("<script>") == html.count("</script>") == 1
    digest = b64encode(sha256(html.split("<script>")[1].split("</script>")[0].encode()).digest()).decode()
    assert "script-src 'sha256-" + digest + "'" in html
    assert "default-src 'none'" in html
    with pytest.raises(SystemExit):
        v8_report.main(args)
    assert out.read_text(encoding="utf8") == html
    assert v8_report.dashboard(_report(NAMES[:-1]))["progress"] == {}


# Drive the actual embedded script and event handlers in Node without installing a DOM library.
_DASHBOARD_TEST = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const html = require('node:fs').readFileSync(0,'utf8');
const elements = {};
for (const match of html.matchAll(/\bid="([^"]+)"/g)){
  const node={
    value:'',listeners:{},html:'',
    addEventListener(type,fn){ this.listeners[type]=fn; },
    scrollIntoView(){this.scrolled=true;},
    set innerHTML(markup){
      this.html=markup;
      const first=markup.match(/<option value="([^"]+)"/);
      if(first) this.value=first[1];
    },
    get innerHTML(){return this.html;}
  };
  elements[match[1]]=node;
}
const get=id=>elements[id];
for(const match of html.matchAll(/<select id="([^"]+)">([^]*?)<\/select>/g)) get(match[1]).innerHTML=match[2];
vm.runInNewContext(html.split('<script>')[1].split('</script>')[0],{document:{getElementById:get}});
function set(id,value){
  get(id).value=value;
  get(id).listeners[id==='query'?'input':'change']();
}
function click(id,dataset={}){
  get(id).listeners.click({target:{closest:()=>({dataset})}});
}
assert.equal(get('candidate').value,'full81');
assert.match(get('progress').innerHTML,/未提供 V8.1/);
assert.match(get('overviewCards').innerHTML,/2 \/ 114/);
assert.equal(get('prev').disabled,true);
click('next');
assert.match(get('detailBody').innerHTML,/#12</);
set('candidate','full80');
assert.match(get('overviewCards').innerHTML,/4 \/ 114/);
assert.match(get('usage').innerHTML,/11,400/);
assert.match(get('progress').innerHTML,/用户回复轮数<\/th><td>122</);
set('mode','first_reply');
assert.match(get('progress').innerHTML,/每题首次回复/);
assert.match(get('progress').innerHTML,/用户回复轮数<\/th><td>61</);
assert.match(get('progress').innerHTML,/全程规划与语义调用<\/th><td>0<\/td><td>122</);
click('groups',{group:'focus'});
assert.equal(get('caseScope').value,'focus');
assert.match(get('found').textContent,/61 \/ 61/);
click('paired',{result:'gains'});
assert.match(get('found').textContent,/1 \/ 61/);
assert.match(get('detailBody').innerHTML,/#2</);
set('baseline','full76');
assert.match(get('found').textContent,/2 \/ 61/);
assert.match(get('detailBody').innerHTML,/#0</);
set('query','3');
assert.match(get('detailBody').innerHTML,/没有符合条件/);
click('reset');
assert.match(get('found').textContent,/114 \/ 114/);
set('state','error');
assert.match(get('found').textContent,/1 \/ 114/);
assert.match(get('detailBody').innerHTML,/#113</);
set('caseScope','one');
assert.equal(get('scope').value,'one');
assert.match(get('found').textContent,/0 \/ 40/);
set('state','all');
set('baseline','full61');
set('result','losses');
assert.match(get('detailBody').innerHTML,/#3</);
set('candidate','full81');
assert.equal(get('modeLabel').hidden,true);
assert.match(get('found').textContent,/1 \/ 40/);
assert.match(get('detailBody').innerHTML,/#0</);
assert.doesNotMatch(get('detailBody').innerHTML,/#3</);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="Node needed for offline script integration")
def test_dashboard_event_handlers():
    report = _report()
    page = v8_report.render(report, [_progress(report)])
    assert len(re.findall(r'\bid="([^"]+)"', page)) == len(set(re.findall(r'\bid="([^"]+)"', page)))
    result = subprocess.run([shutil.which("node"), "-e", _DASHBOARD_TEST], input=page, text=True,
                            encoding="utf8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr[-3000:]
