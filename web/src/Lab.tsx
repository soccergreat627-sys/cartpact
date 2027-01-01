import { useEffect, useState } from "react";
import { stories, type Story, type StoryTurn } from "./stories";
import { examples, rows, steps } from "./workflow";
import { Drawer, Source, JsonBlock, repo, site } from "./Shared";
import "./lab.css";

function Comparison({
  story,
  change,
  old,
}: {
  story: Story;
  change: (previous: boolean) => void;
  old: boolean;
}) {
  return (
    <>
      <h3>{examples[story.id].name}</h3>
      <p>{story.takeaway}</p>
      <div className="comparisons">
        {[story.baseline, story.current].map((r, i) => {
          const selected = old === (i === 0);
          return (
            <article key={i}>
              <div className="between">
                <b>{i ? "V10.2" : "V9.4"}</b>
                <span className={"pill " + (r.pass ? "done" : "")}>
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
              <button className="review-link" disabled={selected} onClick={() => change(!i)}>
                {selected ? "正在查看" : "查看此版本的流程"}
              </button>
            </article>
          );
        })}
      </div>
      <p className="hint">
        两个版本分别与模拟顾客对话，按分记账。操作匹配数按参考答案统计，整题判分还要核对数据库终态及适用的语言要求。
      </p>
      <div className="links">
        {story.links.map((link) => (
          <Source key={link.href} url={link.href}>
            {link.label}
          </Source>
        ))}
      </div>
      <h3>44 道多任务题的整体表现</h3>
      <table className="compare-data">
        <thead>
          <tr>
            <th>指标</th>
            <th>V9.4</th>
            <th>V10.2</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>匹配的参考操作</td>
            <td>33 / 116</td>
            <td>60 / 116</td>
          </tr>
          <tr>
            <td>整题通过</td>
            <td>3 / 44</td>
            <td>7 / 44</td>
          </tr>
          <tr>
            <td>未匹配的提交</td>
            <td>16</td>
            <td>10</td>
          </tr>
          <tr>
            <td>客服模型调用</td>
            <td>352</td>
            <td>265</td>
          </tr>
        </tbody>
      </table>
      <p className="hint">完整 114 题通过数从 27 增至 28。每题每版运行一次，部分题目参与开发。</p>
      <Source url={site}>完整评测报告</Source>
    </>
  );
}

function Method({ story, turn, version }: { story: Story; turn: StoryTurn; version: string }) {
  return (
    <>
      <p className="hint">
        案例 {story.id}　{version}　 第 {turn.turn} 轮
      </p>
      <h3>{turn.title}</h3>
      <p>{turn.detail}</p>
      <h3>执行记录</h3>
      <p>
        这一轮展示了 {turn.previews.length} 笔操作预览，提交了 {turn.commits.length} 笔操作。日志中仍有{" "}
        {turn.active} 项正在处理、等待或受阻的任务。
      </p>
      <p className="hint">字母为本题内的订单代号。ACCOUNT 指账户的默认地址。</p>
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
        <Source url={story.links[0].href}>逐轮对照</Source>
        <Source url={repo + "/blob/main/reports/archive/plan-v10-traces.json"}>原始轨迹</Source>
      </div>
      <h3>V10.2 相关实现</h3>
      {[
        ["关联不同轮次的请求", "v10_plan"],
        ["区分补充信息和改口", "v10_revision"],
        ["检查冲突", "v10_constraints"],
        ["核验本次授权", "v10_consent"],
        ["安排交易顺序", "v10_controller"],
      ].map(([name, module]) => (
        <div key={module} className="file-row">
          <span>{name}</span>
          <Source url={repo + "/blob/main/agents/" + module + ".py"}>{module}.py</Source>
        </div>
      ))}
    </>
  );
}

function Orders({ story, old, turn }: { story: Story; old: boolean; turn: StoryTurn }) {
  const run = old ? story.baseline : story.current;
  const items = rows(story, run, turn);
  const submitted = items.filter((g) => g.tone === "complete").length;
  return (
    <section className="case-status">
      <div className="status-heading">
        <h2>当前状态</h2>
        <span>
          {story.goals.length} 项请求中，已提交 {submitted} 项
        </span>
      </div>
      <table className="orders-table" aria-label="各项请求的当前状态">
        <thead>
          <tr>
            <th>{story.id === 30 ? "商品" : "对象"}</th>
            <th>顾客请求</th>
            <th>处理状态</th>
            <th>处理说明</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr key={item.key}>
              <th scope="row">
                {item.product}
                {story.id === 30 && <small>订单 {item.key}</small>}
              </th>
              <td>{item.request}</td>
              <td>
                <span className={"state-label " + (item.tone ?? "")}>{item.label}</span>
              </td>
              <td>{item.note}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

type Panel = "" | "compare" | "evidence";
export function Lab({ enabled }: { enabled: boolean }) {
  const [story, select] = useState(stories[0]),
    [old, baseline] = useState(false);
  const [index, setIndex] = useState(examples[stories[0].id].start - 1);
  const [panel, open] = useState<Panel>(""),
    [playing, play] = useState(false);
  const example = examples[story.id];
  const run = old ? story.baseline : story.current;
  const version = old ? "V9.4" : "V10.2";
  const t = run.turns[index],
    last = run.turns.length - 1;
  const stages = steps(story, run);
  const current = stages.findIndex((s) => t.turn >= s.from && t.turn <= s.to);
  function go(n: number) {
    play(false);
    setIndex(Math.max(0, Math.min(n, last)));
  }
  function choose(s: Story) {
    select(s);
    baseline(false);
    play(false);
    setIndex(examples[s.id].start - 1);
  }
  function switchRun(previous: boolean) {
    play(false);
    baseline(previous);
    setIndex(previous ? story.baseline.turns.length - 1 : example.start - 1);
    open("");
  }
  function close() {
    open("");
  }
  useEffect(() => {
    if (!enabled || panel || index >= last) {
      play(false);
      return;
    }
    if (!playing) return;
    const id = window.setTimeout(() => setIndex(index + 1), 3600);
    return () => window.clearTimeout(id);
  }, [enabled, playing, index, last, panel]);
  useEffect(() => {
    function handle(event: KeyboardEvent) {
      if (
        !enabled ||
        panel ||
        event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        /INPUT|TEXTAREA|SELECT/.test((event.target as HTMLElement).tagName)
      )
        return;
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        event.preventDefault();
        go(index + (event.key === "ArrowLeft" ? -1 : 1));
      }
    }
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  }, [enabled, index, last, panel]);

  return (
    <main className="shell lab">
      <div className="lab-header">
        <div>
          <h1>{example.name}</h1>
          <p>{example.request}</p>
        </div>
        <div className="case-menu">
          <select
            aria-label="切换案例"
            value={story.id}
            onChange={(e) => choose(stories.find((s) => s.id === +e.target.value)!)}
          >
            {stories.map((s) => (
              <option key={s.id} value={s.id}>
                案例 {s.id} · {examples[s.id].topic}
              </option>
            ))}
          </select>
          <button aria-label="版本对比" className="review-link" onClick={() => open("compare")}>
            <span className="phone-version">{version}　</span>版本对比
          </button>
        </div>
      </div>
      <div className="process">
        <aside className="step-list">
          <div className="step-heading">
            <h2>处理步骤</h2>
            <span>{version}</span>
          </div>
          <ol aria-label="按步骤回放">
            {stages.map((s, i) => (
              <li key={s.from} className={current === i ? "here" : current > i ? "past" : ""}>
                <button
                  aria-label={s.name + "，第 " + s.from + " 轮起"}
                  aria-current={i === current ? "step" : undefined}
                  onClick={() => go(s.from - 1)}
                >
                  <span className="ordinal">{i + 1}</span>
                  <span className="node-text">
                    <span className="long-step">{s.name}</span>
                    <span className="brief-step">{s.brief}</span>
                    <small>
                      第 {s.from}
                      {s.from !== s.to ? "–" + s.to : ""} 轮
                    </small>
                  </span>
                </button>
              </li>
            ))}
          </ol>
        </aside>
        <div className="turn-content">
          <div className="turn-bar">
            <select aria-label="选择对话轮次" value={index} onChange={(e) => go(+e.target.value)}>
              {run.turns.map((row, i) => (
                <option value={i} key={i}>
                  第 {row.turn} 轮 / 共 {last + 1} 轮
                </option>
              ))}
            </select>
            <div className="turn-controls">
              <button
                className="autoplay"
                onClick={() => {
                  if (index === last) setIndex(0);
                  play(!playing);
                }}
              >
                {playing ? "暂停" : index === last ? "重新播放" : "自动播放"}
              </button>
              <button className="action-back" disabled={index === 0} onClick={() => go(index - 1)}>
                上一轮
              </button>
              <button className="action-next" disabled={index === last} onClick={() => go(index + 1)}>
                下一轮
              </button>
            </div>
          </div>
          <section className="what-changed" aria-live="polite" aria-atomic>
            <h2>{t.title}</h2>
            <p>{t.detail}</p>
          </section>
          <Orders story={story} old={old} turn={t} />
          <div className="case-foot">
            <span>
              {index === last
                ? run.pass
                  ? "本次运行通过评测"
                  : "本次运行未通过评测"
                : "根据 τ² Retail 运行记录回放"}
            </span>
            <button className="review-link" onClick={() => open("evidence")}>
              查看本轮执行记录
            </button>
          </div>
        </div>
      </div>
      {panel === "compare" && (
        <Drawer title="版本对比" close={close}>
          <Comparison story={story} old={old} change={switchRun} />
        </Drawer>
      )}
      {panel === "evidence" && (
        <Drawer title="本轮执行记录" close={close}>
          <Method story={story} turn={t} version={version} />
        </Drawer>
      )}
    </main>
  );
}
