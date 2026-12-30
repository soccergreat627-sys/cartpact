import { useEffect, useRef, useState, type CSSProperties } from "react";
import { stories, type Story, type StoryGoal, type StoryRun, type StoryTurn } from "./stories";
import { Product, Icon, Orbit, type IconName } from "./Art";
import { Drawer, Source, JsonBlock, Player, pad, repo, site } from "./Shared";

const cases: Record<number, string> = {
  30: "三项请求，一次改口",
  87: "一个新地址，四次确认",
  86: "两笔都提交，为什么只对一笔？",
  95: "换货已提交，答复却没过关",
};
const context: Record<number, string> = {
  30: "取消充电宝订单、退回运动鞋，还要把平板换成同一规格。换货规则卡住了第三项，前两项还能继续吗？",
};
const themes: Record<number, string> = { 30: "跨轮改口", 87: "逐笔授权", 86: "操作回退", 95: "答复校验" };
const focusLabels = {
  ask: "收集信息",
  plan: "任务规划",
  preview: "操作预览",
  commit: "交易提交",
  revise: "意图变更",
  conflict: "处理冲突",
  handoff: "转交人工",
  finish: "结束对话",
};
type Mark = "commit" | "preview" | "revise" | "conflict" | "handoff" | "";
const signs: Record<Exclude<Mark, "">, IconName> = {
  commit: "check",
  preview: "eye",
  revise: "fork",
  conflict: "warn",
  handoff: "out",
};

function mark(t: StoryTurn, key: string): Mark {
  if (t.commits.includes(key)) return "commit";
  if (t.previews.includes(key)) return "preview";
  if (t.focus === "revise" && (key === "A" || t.route === "withdraw")) return "revise";
  if (t.focus === "conflict" && key === "A") return "conflict";
  return "";
}
function Pill({ text }: { text: string }) {
  const tone =
    text === "已提交"
      ? "done"
      : /改选|改为|撤回|冲突|待确认|待退款/.test(text)
        ? "hold"
        : text === "已预览"
          ? "fresh"
          : "";
  return <span className={"pill " + tone}>{text}</span>;
}
function Order({ goal, changed = false }: { goal: StoryGoal; changed?: boolean }) {
  const name = goal.icon === "tablet" ? (changed ? "平板退货" : "平板换新") : goal.title;
  return (
    <span className="goods">
      <Product kind={goal.icon} />
      <span>
        <strong>{name}</strong>
        <small><span className="order-prefix">{goal.key === "ACCOUNT" ? "默认值" : "订单 "}</span>{goal.order}</small>
      </span>
    </span>
  );
}
function RunScore({ story, run, name }: { story: Story; run: StoryRun; name: string }) {
  return (
    <div className="score">
      <span>{name}</span>
      <b>
        {run.matched}
        <small> / {story.refs}</small>
      </b>
      <div className="meter">
        {Array.from({ length: story.refs }, (_, i) => (
          <i key={i} className={i < run.matched ? "filled" : ""} />
        ))}
      </div>
    </div>
  );
}
function CasePicker({ pick, story, close }: { pick: (s: Story) => void; story: Story; close: () => void }) {
  return (
    <Drawer title="选择多任务案例" close={close}>
      <p className="hint">选自 τ² Retail 的四组真实运行。每组包含两个版本，按分记账。</p>
      {stories.map((s) => (
        <button className={"pick " + (s === story ? "selected" : "")} key={s.id} onClick={() => pick(s)}>
          <span className="pick-id">#{s.id}</span>
          <span>
            <b>{cases[s.id]}</b>
            <small>
              {s.tag}　·　匹配 {s.baseline.matched}/{s.refs} → {s.current.matched}/{s.refs}
            </small>
          </span>
          <Icon name={s === story ? "check" : "next"} />
        </button>
      ))}
    </Drawer>
  );
}
function Metrics({ story }: { story: Story }) {
  return (
    <>
      <div className="section-head">
        <h2>这次运行的结果</h2>
        <Source url={story.links[0].href}>逐轮对照</Source>
      </div>
      <div className="comparisons">
        {[story.baseline, story.current].map((r, i) => (
          <article key={i}>
            <div className="between">
              <b>{i ? "V10.2" : "V9.4"}</b>
              <span className={"pill " + (r.pass ? "done" : "hold")}>
                {r.pass ? "整题通过" : story.id === 87 && !i ? "达到轮次上限" : "整题未通过"}
              </span>
            </div>
            <p>{r.summary}</p>
            <div className="numbers">
              <span>
                匹配操作{" "}
                <b>
                  {r.matched}/{story.refs}
                </b>
              </span>
              <span>
                未匹配提交 <b>{r.unmatched}</b>
              </span>
              <span>
                轮次 <b>{r.turns.length}</b>
              </span>
            </div>
          </article>
        ))}
      </div>
      <p className="hint">
        两次对话由模拟客户独立生成，逐轮说明根据记录整理。订单字母是题内别名。提交表示沙箱写入，整题判分还会核对终态及适用的语言要求。
      </p>
      <div className="links">
        {story.links.slice(1).map((link) => (
          <Source key={link.href} url={link.href}>
            {link.label}
          </Source>
        ))}
      </div>
    </>
  );
}
function Method({ story, turn, version }: { story: Story; turn: StoryTurn; version: string }) {
  return (
    <>
      <p className="eyebrow">
        τ² RETAIL · #{story.id} / {version} · 第 {turn.turn} 轮
      </p>
      <h3>{turn.title}</h3>
      <p>{turn.detail}</p>
      <div className="summary-list">
        {story.goals.map((goal, i) => (
          <div className="between" key={goal.key}>
            <Order goal={goal} changed={story.id === 30 && version === "V10.2" && turn.turn >= 6} />
            <Pill text={turn.states[i]} />
          </div>
        ))}
      </div>
      <h3>运行记录</h3>
      <p className="hint">以下为评测轨迹中的路由、参数、未完成任务数和本轮事件。订单编号仅在本题内有效。</p>
      <JsonBlock
        data={{
          route: turn.route,
          slot: turn.slot,
          active: turn.active,
          preview: turn.previews,
          commit: turn.commits,
        }}
      />
      <div className="links">
        <Source url={story.links[0].href}>评测记录</Source>
        <Source url={repo + "/blob/main/reports/plan-v10-traces.json"}>原始轨迹</Source>
      </div>
      <h3>V10.2 相关实现</h3>
      {[
        ["把跨轮诉求分配给各笔订单", "v10_plan"],
        ["识别补充信息与改口", "v10_revision"],
        ["校验互斥条件", "v10_constraints"],
        ["核验本次授权", "v10_consent"],
        ["安排交易顺序", "v10_controller"],
      ].map(([description, module]) => (
        <div key={module} className="file-row">
          <span>{description}</span>
          <Source url={repo + "/blob/main/agents/" + module + ".py"}>{module}.py</Source>
        </div>
      ))}
    </>
  );
}

function Timeline({
  story,
  run,
  index,
  go,
  inspect,
}: {
  story: Story;
  run: StoryRun;
  index: number;
  go: (i: number) => void;
  inspect: () => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const selected = run.turns[index];
  useEffect(() => {
    const el = scroller.current,
      pick = el?.querySelector<HTMLButtonElement>(".column.current");
    if (!pick || !el) return;
    const x = pick.getBoundingClientRect().left - el.getBoundingClientRect().left;
    const left = el.querySelector(".goals")!.getBoundingClientRect().width;
    if (x < left || x + pick.offsetWidth > el.clientWidth)
      el.scrollLeft += x - (el.clientWidth + left - pick.offsetWidth) / 2;
  }, [run, index]);
  return (
    <div className="chart-scroll" ref={scroller}>
      <div
        className="chart"
        style={{ "--rows": story.goals.length, "--cols": run.turns.length } as CSSProperties}
      >
        <div className="goals">
          <span className="col-caption">任务 / 当前状态</span>
          {story.goals.map((goal, i) => (
            <button key={goal.key} className="goal" onClick={inspect}>
              <Order goal={goal} changed={story.id === 30 && run === story.current && selected.turn >= 6} />
              <Pill text={selected.states[i]} />
            </button>
          ))}
        </div>
        <div className="columns" role="group" aria-label="点击轮次查看对应的任务状态">
          {run.turns.map((t, i) => (
            <button
              key={t.turn}
              className={"column " + (i === index ? "current" : i > index ? "future" : "past")}
              onClick={() => go(i)}
              aria-pressed={i === index}
              title={"第 " + t.turn + " 轮 · " + t.title}
              aria-label={"第 " + t.turn + " 轮 " + t.title}
            >
              <b>{pad(i + 1)}</b>
              {story.goals.map((g, j) => {
                const m = mark(t, g.key);
                const stage = t.states[j];
                const windowOpen = /已预览|待确认/.test(stage);
                const prev = run.turns[i - 1];
                const continued = prev && /已预览|待确认/.test(prev.states[j]);
                return (
                  <span
                    className={
                      "slot " +
                      (windowOpen ? "open " : "") +
                      (continued ? "continued " : "") +
                      (stage === "已提交" ? " settled" : "")
                    }
                    key={g.key}
                  >
                    <span className={"point " + m}>{m ? <Icon name={signs[m]} size={13} /> : null}</span>
                  </span>
                );
              })}
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
type Panel = "" | "cases" | "details" | "results";
export function Lab({ enabled }: { enabled: boolean }) {
  const [story, select] = useState(stories[0]),
    [old, baseline] = useState(false),
    [index, setIndex] = useState(5);
  const [panel, open] = useState<Panel>("");
  const [revision, bump] = useState(0);
  const run = old ? story.baseline : story.current;
  const t = run.turns[index],
    version = old ? "V9.4" : "V10.2";
  const stop = () => bump((v) => v + 1);
  function go(n: number) {
    setIndex(n);
    stop();
  }
  function choose(s: Story) {
    select(s);
    baseline(false);
    go(s.id === 30 ? 5 : s.current.turns.length - 1);
    open("");
  }
  function switchRun(previous: boolean) {
    if (previous === old) return;
    baseline(previous);
    go(previous ? story.baseline.turns.length - 1 : story.id === 30 ? 5 : story.current.turns.length - 1);
  }
  function inspect() {
    open("details");
  }
  function close() {
    open("");
  }
  const legend = (["preview", "revise", "conflict", "commit"] as const).filter((m) =>
    run.turns.some((t) => story.goals.some((g) => mark(t, g.key) === m)),
  );
  const submitted = run.turns.slice(0, index + 1).reduce((n, row) => n + row.commits.length, 0);
  useEffect(() => {
    const keys = (e: KeyboardEvent) => {
      if (
        !enabled ||
        panel ||
        e.altKey ||
        e.ctrlKey ||
        e.metaKey ||
        /INPUT|TEXTAREA|SELECT/.test((e.target as HTMLElement).tagName)
      )
        return;
      if (["ArrowLeft", "ArrowRight"].includes(e.key)) {
        e.preventDefault();
        go(Math.max(0, Math.min(index + (e.key === "ArrowLeft" ? -1 : 1), run.turns.length - 1)));
      }
    };
    window.addEventListener("keydown", keys);
    return () => window.removeEventListener("keydown", keys);
  }, [panel, enabled, index, run]);
  return (
    <main className="shell lab">
      <section className="hero">
        <div className="intro">
          <div className="case-line">
            <button className="switch-case" onClick={() => open("cases")} aria-label="切换案例">
              <span>案例 #{story.id}</span>
              <Icon name="down" size={15} />
            </button>
            <span>τ² RETAIL</span>
            <i /> <span>{themes[story.id]}</span>
          </div>
          <h1>{cases[story.id]}</h1>
          <p>{context[story.id] || story.intro}</p>
        </div>
        <Orbit items={story.goals.map((g) => g.icon)} />
        <div className="result">
          <div className="between">
            <strong>最终匹配的操作</strong>
            <button onClick={() => open("results")}>
              对照详情
              <Icon name="next" size={14} />
            </button>
          </div>
          <div className="scores">
            <RunScore story={story} run={story.baseline} name="V9.4" />
            <Icon name="arrow" size={22} />
            <RunScore story={story} run={story.current} name="V10.2" />
          </div>
        </div>
      </section>
      <div className="workspace">
        <section className="card timeline">
          <div className="title-row">
            <h2>任务时间线</h2>
            <div className="segments" aria-label="选择运行版本">
              {[false, true].map((v) => (
                <button key={String(v)} aria-pressed={old === v} onClick={() => switchRun(v)}>
                  {v ? "V9.4" : "V10.2"}
                </button>
              ))}
            </div>
            <div className="legend">
              {legend.map((m) => (
                <span key={m}>
                  <i className={"point " + m}>
                    <Icon name={signs[m]} size={11} />
                  </i>
                  {{ preview: "预览", revise: "改口", conflict: "冲突", commit: "提交" }[m]}
                </span>
              ))}
            </div>
          </div>
          <Timeline story={story} run={run} index={index} go={go} inspect={inspect} />
          <Player
            key={revision}
            index={index}
            go={setIndex}
            count={run.turns.length}
            enabled={enabled && !panel}
          >
            <input
              className="seek"
              aria-label="跳转轮次"
              type="range"
              min="1"
              max={run.turns.length}
              value={index + 1}
              onChange={(e) => setIndex(+e.target.value - 1)}
              style={
                { "--progress": (100 * index) / Math.max(run.turns.length - 1, 1) + "%" } as CSSProperties
              }
            />
          </Player>
        </section>
        <aside className="card decision">
          <div className="between">
            <h2>本轮决策</h2>
            <span className="round">第 {pad(t.turn)} 轮</span>
          </div>
          <div className="decision-text" key={t.turn + version + story.id} aria-live="polite">
            <span className={"category " + t.focus}>
              <Icon
                name={
                  t.focus === "commit"
                    ? "done"
                    : t.focus === "preview"
                      ? "eye"
                      : t.focus === "revise"
                        ? "fork"
                        : "layers"
                }
                size={16}
              />
              {focusLabels[t.focus]}
            </span>
            <h3>{t.title}</h3>
            <p>{t.detail}</p>
          </div>
          <div className="counts">
            <span>
              已提交 <b>{submitted}</b>
            </span>
            <span>
              未完成任务 <b>{t.active}</b>
            </span>
            <span>
              本轮预览 <b>{t.previews.length}</b>
            </span>
          </div>
          <button className="details" onClick={inspect}>
            <Icon name="code" /> 查看本轮证据与源码
            <Icon name="arrow" />
          </button>
        </aside>
      </div>
      <div className="replay-note">
        <span>
          <Icon name="clock" size={15} /> 两次独立运行的记录摘要 · 点击轮次或用 ← → 键浏览
        </span>
        <button onClick={() => open("cases")}>
          切换案例
          <Icon name="next" size={14} />
        </button>
      </div>
      <section className="card compare-block">
        <div className="section-head">
          <h2>
            多任务评测 <em>44 题</em>
          </h2>
          <Source url={site}>完整评测报告</Source>
        </div>
        <div className="bench">
          {[
            ["匹配的参考操作", "33", "60", " / 116"],
            ["整题通过", "3", "7", " / 44"],
            ["未匹配提交", "16", "10", ""],
            ["客服模型调用", "352", "265", ""],
          ].map(([name, from, to, total]) => (
            <div key={name}>
              <small>{name}</small>
              <div className="figure">
                {from}
                <Icon name="arrow" size={19} />
                <b>{to}</b>
                <span>{total}</span>
              </div>
            </div>
          ))}
        </div>
        <p className="hint">
          V9.4 → V10.2，按分记账。完整 114 题通过数从 27 增至 28。每题每版仅运行一次，部分题目参与开发。
        </p>
      </section>
      {panel === "cases" && <CasePicker story={story} pick={choose} close={close} />}
      {panel === "results" && (
        <Drawer title={"案例 #" + story.id + " · 版本对照"} close={close}>
          <h3>{cases[story.id]}</h3>
          <p>{story.takeaway}</p>
          <Metrics story={story} />
        </Drawer>
      )}
      {panel === "details" && (
        <Drawer title="本轮证据与源码" close={close}>
          <Method story={story} turn={t} version={version} />
        </Drawer>
      )}
    </main>
  );
}
