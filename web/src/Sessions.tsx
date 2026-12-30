import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, isPages, replayTitle } from "./api";
import { Icon } from "./Art";
import { Player, Source, JsonBlock, Drawer, repo, pad } from "./Shared";
import { evidence } from "./evidence";
import { countKinds, formatCost, type ProfileName, type Turn, type State } from "./model";
import { useSessions } from "./useSessions";
import "./session-audit.css";

type SessionTools = ReturnType<typeof useSessions>;
const profiles: Record<ProfileName, string> = {
  semantic: "语义规划（实验）",
  v10: "V10 对照",
  classic: "基础服务",
};
type InspectorTab = "changes" | "snapshot" | "trace" | "search";
const titles: Record<InspectorTab, string> = {
  changes: "写入明细",
  snapshot: "数据快照",
  trace: "模型与工具",
  search: "搜索沙箱",
};
const groupNames: Record<string, string> = {
  orders: "订单",
  users: "用户",
  products: "商品",
  pending_actions: "待确认操作",
  request_plan: "任务计划",
  retail_events: "交易事件",
};
function Search({ id }: { id: string }) {
  const [text, set] = useState(""),
    [data, update] = useState<unknown>(),
    [busy, wait] = useState(false);
  async function query(e: FormEvent) {
    e.preventDefault();
    wait(true);
    try {
      update(await api.search(id, text.trim()));
    } catch (error) {
      update(String(error));
    } finally {
      wait(false);
    }
  }
  return (
    <form onSubmit={query}>
      <div className="query">
        <input
          value={text}
          onChange={(e) => set(e.target.value)}
          placeholder="输入订单号、用户或商品"
          aria-label="搜索沙箱"
        />
        <button className="btn primary" disabled={busy}>
          {busy ? "查询中" : "搜索"}
        </button>
      </div>
      <p className="hint">查询当前本地会话的最新沙箱数据。</p>
      {data !== undefined && <JsonBlock data={data} />}
    </form>
  );
}

function Inspector({
  state,
  t,
  live,
  tab,
  close,
}: {
  state: State;
  t: Turn;
  live: boolean;
  tab: InspectorTab;
  close: () => void;
}) {
  const [at, select] = useState(tab),
    [filter, choose] = useState("all"),
    [n, switchTo] = useState(t.n);
  const snap = state.snapshots[n] ?? (n === state.turns.at(-1)?.n ? state.snapshot : null);
  const nodes = Object.values(t.nodes);
  const changed = t.changes;
  return (
    <Drawer title={"第 " + t.n + " 轮 · 运行证据"} close={close}>
      <div className="filter">
        {(Object.keys(titles) as InspectorTab[])
          .filter((k) => live || k !== "search")
          .map((k) => (
            <button key={k} aria-pressed={k === at} onClick={() => select(k)}>
              {titles[k]}
            </button>
          ))}
      </div>
      {at === "changes" &&
        (["business", "state"] as const).map((key) => {
          const rows = changed.filter((c) => c.group === key);
          return (
            <div key={key}>
              <h3>
                {key === "business" ? "业务数据" : "会话状态"} · {rows.length}
              </h3>
              {!rows.length && <p className="hint">本轮没有变更。</p>}
              {rows.map((row) => (
                <details open={key === "business"} className="fold" key={row.table + row.key}>
                  <summary>
                    {groupNames[row.table] || row.table} · {row.key} <small>{row.op}</small>
                  </summary>
                  {row.fields?.length ? (
                    row.fields.map((f) => (
                      <div key={f.path} className="delta">
                        <b>{f.path}</b>
                        <s>{JSON.stringify(f.before) ?? "—"}</s>
                        <strong>{JSON.stringify(f.after) ?? "—"}</strong>
                      </div>
                    ))
                  ) : (
                    <JsonBlock data={state.snapshots[t.n]?.[key]?.[row.table]?.[row.key] ?? row} />
                  )}
                </details>
              ))}
            </div>
          );
        })}
      {at === "snapshot" && (
        <>
          <div className="filter">
            {[0, ...state.turns.map((r) => r.n)].map((i) => (
              <button key={i} aria-pressed={n === i} onClick={() => switchTo(i)}>
                T{i}
              </button>
            ))}
          </div>
          {snap ? (
            (["business", "state"] as const).map((key) => (
              <div key={key}>
                <h3>{key === "business" ? "关联业务记录" : "会话状态"}</h3>
                {Object.keys(snap[key] || {}).length ? (
                  Object.entries(snap[key]).map(([group, rows]) => (
                    <details key={group} className="fold">
                      <summary>
                        {groupNames[group] || group} · {Object.keys(rows).length}
                      </summary>
                      {Object.entries(rows).map(([id, record]) => (
                        <details key={id} className="fold second">
                          <summary>{id}</summary>
                          <JsonBlock data={record} />
                        </details>
                      ))}
                    </details>
                  ))
                ) : (
                  <p>此快照没有关联记录。</p>
                )}
              </div>
            ))
          ) : (
            <p>本轮快照尚未生成。</p>
          )}
        </>
      )}
      {at === "trace" && (
        <>
          <div className="filter">
            {[
              ["all", "全部"],
              ["model", "模型"],
              ["tool", "工具"],
              ["guard", "守卫"],
            ].map(([k, v]) => (
              <button key={k} aria-pressed={filter === k} onClick={() => choose(k)}>
                {v}
              </button>
            ))}
          </div>
          {filter !== "all" && !nodes.some((v) => v.kind === filter) && <p>本轮没有此类事件。</p>}
          {nodes
            .filter((v) => filter === "all" || v.kind === filter)
            .map((v) => (
              <details key={v.id} className="fold">
                <summary>
                  <small>{v.kind}</small> {v.name}　
                  <small>{v.ms == null ? v.status : Math.round(v.ms) + " ms"}</small>
                </summary>
                <JsonBlock data={{ ...v.start }} />
                {v.end && <JsonBlock data={v.end} />}
              </details>
            ))}
        </>
      )}
      {at === "search" && live && state.session && <Search id={state.session.id} />}
    </Drawer>
  );
}

function Ledger({ state, t, live }: { state: State; t: Turn; live: boolean }) {
  const [tab, open] = useState<InspectorTab | null>(null);
  const proof = evidence(state, t.n, "zh");
  const counts = countKinds(t);
  const latest = t.n === state.turns.at(-1)?.n;
  // Keep full references for mixed transactions, where the same turn may contain
  // both a committed order and a different pending proposal.
  const single = proof.tasks.length <= 1 && proof.pending.length + proof.writes.length <= 1;
  const repeated = new Set(single ? proof.detail.split(" · ") : []);
  const steps = proof.audit.map((step) => {
    const details = step.detail.split(" · ").filter((part) => !repeated.has(part));
    if (single && details.includes(proof.opId)) repeated.add(proof.opId);
    const label = proof.writes.length === 1 && step.label === proof.title ? "已写入沙箱" : step.label;
    return { ...step, label, detail: details.join(" · ") };
  });
  const showOperation = proof.opId && !steps.some((step) => step.detail.includes(proof.opId));
  const next = !live && !latest
    ? "切到下一轮，查看客户的回复。"
    : live && latest && !t.running && !t.error && proof.pending.length
      ? "核对预览后，可确认、修改或撤回请求。"
      : "";

  return (
    <aside className="card ledger">
      <div className="between">
        <h2>交易核对</h2>
        <span className="round">第 {pad(t.n)} 轮</span>
      </div>
      <div className={"outcome " + proof.phase} aria-live="polite">
        <h3>{proof.title}</h3>
        {proof.detail && <p>{proof.detail}</p>}
        {showOperation && <code>{proof.opId}</code>}
      </div>
      {steps.length > 0 && (
        <ol className="audit" aria-label="本轮处理步骤">
          {steps.map((step, i) => (
            <li key={step.id} className={"audit-step " + step.tone}>
              <span className="step-number" aria-hidden="true">{i + 1}</span>
              <div>
                <b>{step.label}</b>
                {step.detail && <p>{step.detail}</p>}
              </div>
            </li>
          ))}
        </ol>
      )}
      {next && <p className="audit-next">{next}</p>}
      {proof.tasks.length > 1 && (
        <details className="fold">
          <summary>关联任务 · {proof.tasks.length}</summary>
          {proof.tasks.map((r, i) => (
            <p key={i}>
              {[r.orderId, r.label, r.statusLabel].filter(Boolean).join(" · ")}
            </p>
          ))}
        </details>
      )}
      <div className="turn-meter">
        <span>模型调用 {counts.model || 0} 次</span>
        <span>工具调用 {counts.tool || 0} 次</span>
        {t.latency != null && <span>{(t.latency / 1000).toFixed(1)} 秒</span>}
        {t.cost != null && <span title="原始运行估算费用">¥{formatCost(t.cost)}</span>}
      </div>
      <div className="inspect-links">
        {(Object.keys(titles) as InspectorTab[])
          .filter((k) => live || k !== "search")
          .map((k) => (
            <button key={k} aria-haspopup="dialog" onClick={() => open(k)}>
              {titles[k]}
            </button>
          ))}
      </div>
      {tab && <Inspector tab={tab} t={t} state={state} live={live} close={() => open(null)} />}
    </aside>
  );
}

function Dialogue({
  rows,
  index,
  select,
  pending,
}: {
  rows: Turn[];
  index: number;
  select: (i: number) => void;
  pending: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const active = rows[index];
  useEffect(() => {
    const host = ref.current;
    if (!host) return;
    const line = host.querySelector<HTMLElement>(".active-line");
    host.scrollTop = line && index < rows.length - 1 ? line.offsetTop - 8 : host.scrollHeight;
  }, [index, active?.response, active?.running, pending, rows.length]);
  return (
    <div className="dialogue" ref={ref}>
      {rows.map((row, i) => (
        <section key={row.n} className={index === i ? "active-line" : ""} onClick={() => select(i)}>
          <div className="bubble-head">
            <button className="index-link" aria-pressed={index === i}>
              第 {pad(row.n)} 轮
            </button>
            <span>客户</span>
          </div>
          <div className="user-body">{row.message}</div>
          <div className="agent-title">CartPact</div>
          <p className="conversation">
            {row.error || row.response || (row.running ? "正在处理…" : "本轮未返回文本。")}
          </p>
        </section>
      ))}
      {pending && <div className="user-body">{pending}</div>}
    </div>
  );
}

function Replay({ store, enabled }: { store: SessionTools; enabled: boolean }) {
  const { replays, replayKey, setReplayKey, replay: s, replayError, replayLoading } = store;
  const [index, seek] = useState(0);
  const i = Math.min(index, Math.max(0, s.turns.length - 1)),
    turn = s.turns[i];
  return (
    <>
      <div className="page-title">
        <div>
          <h1>对话回放</h1>
          {(turn?.controller || s.session?.controller) && (
            <span className="hint">录制路径 {turn?.controller || s.session?.controller}</span>
          )}
        </div>
        <select
          className="record-select"
          aria-label="选择回放"
          value={replayKey}
          onChange={(e) => {
            seek(0);
            setReplayKey(e.target.value);
          }}
        >
          {replays.map((r) => (
            <option key={r.source + r.name} value={r.source + "/" + r.name}>
              {replayTitle(r, "zh")} · {r.turns} 轮
            </option>
          ))}
        </select>
      </div>
      {replayError ? (
        <div className="alert" role="alert">
          {replayError}
          <button onClick={() => void store.refreshReplays()}>重试</button>
        </div>
      ) : replayLoading ? (
        <p>正在读取录制内容…</p>
      ) : turn ? (
        <>
          <div className="sessions">
            <section className="card chat-card">
              <div className="between">
                <h2>对话原文</h2>
                <span className="hint">只读回放，不调用模型</span>
              </div>
              <Dialogue rows={s.turns.slice(0, i + 1)} index={i} select={seek} pending="" />
              <Player key={replayKey} go={seek} index={i} count={s.turns.length} enabled={enabled}>
                <div className="turn-picks">
                  {s.turns.map((t, num) => (
                    <button
                      key={t.n}
                      aria-label={"跳至第 " + t.n + " 轮"}
                      aria-pressed={num === i}
                      onClick={() => seek(num)}
                    >
                      {pad(t.n)}
                    </button>
                  ))}
                </div>
              </Player>
            </section>
            <Ledger state={s} t={turn} live={false} key={replayKey + ":" + turn.n} />
          </div>
          <p className="hint">
            费用和耗时来自原始录制。业务数据的变更可在「写入明细」中查看。
          </p>
        </>
      ) : (
        <p>暂无录制。</p>
      )}
    </>
  );
}

const dual =
  "Hi, I'm Ivan Santos, zip code 75277. I placed two orders by mistake. Please cancel both order #W8770097 and order #W5183325, each for the reason 'ordered by mistake'.";
function Live({ store }: { store: SessionTools }) {
  const {
    live: s,
    busy,
    error,
    clearError,
    starting,
    agentMode,
    profile,
    controller,
    setProfile,
    site,
    newSession,
    scenario,
    setScenario,
    scenarios,
    pendingMessage,
    send,
    suggestions,
  } = store;
  const [draft, set] = useState(""),
    [index, seek] = useState(-1);
  const field = useRef<HTMLTextAreaElement>(null);
  const i = index < 0 || index >= s.turns.length ? s.turns.length - 1 : index,
    t = s.turns[i];
  const active = s.turns.at(-1),
    proof = active && !active.running ? evidence(s, active.n, "zh") : null;
  const locked = busy || !!s.session;
  function reset() {
    if (busy) return;
    if (s.session && (proof?.pending.length || active?.error)) {
      const warning = active?.error ? "上一轮结果尚未核实。" : "当前有待确认的操作。";
      if (!window.confirm(warning + "新建后，原会话只能回放，不能继续办理。确定新建会话吗？")) return;
    }
    newSession();
    seek(-1);
    set("");
  }
  function submit(text: string) {
    if (!busy && text.trim()) {
      set("");
      seek(-1);
      void send(text);
    }
  }
  function fill(text: string) {
    set(text);
    field.current?.focus();
  }
  const preview = proof?.pending[0];
  const prompts = suggestions.filter((message) => !/^yes/i.test(message));
  const confirmable =
    preview && proof?.pending.length === 1 && i === s.turns.length - 1 && !busy && !active?.error;
  return (
    <>
      <div className="page-title">
        <div>
          <h1>实时沙箱</h1>
          <span className="hint" aria-live="polite">
            {s.session
              ? `当前路径 ${active?.controller || controller || "站点默认"} · 新建会话后可切换`
              : profile === "v10"
                ? "历史评测中的逐笔办理流程"
                : profile === "semantic"
                  ? "模型解析请求，逐笔核对与提交"
                  : controller === "classic"
                    ? "基础服务可选择单智能体或多智能体"
                    : "使用站点配置"}
          </span>
        </div>
        <div className="actions">
          <label className="session-profile">
            处理方式
            <select
              className="record-select"
              value={profile ?? ""}
              disabled={locked}
              onChange={(event) => {
                const value = event.target.value;
                setProfile(Object.hasOwn(profiles, value) ? value as ProfileName : undefined);
              }}
            >
              {!site.default_profile && <option value="">站点默认</option>}
              {site.default_profile === "legacy" && (
                <option value="legacy">站点默认（{site.default_controller}）</option>
              )}
              {Object.entries(profiles).map(([name, label]) => (
                <option key={name} value={name}>{label}</option>
              ))}
            </select>
          </label>
          {controller === "classic" && (
            <div className="segments" role="group" aria-label="基础服务智能体模式">
              {["multi", "single"].map((m) => (
                <button
                  key={m}
                  disabled={locked}
                  aria-pressed={agentMode === m}
                  onClick={() => {
                    if (agentMode !== m) newSession(m);
                  }}
                >
                  {m === "multi" ? "多智能体" : "单智能体"}
                </button>
              ))}
            </div>
          )}
          <button className="btn white" onClick={reset} disabled={busy}>
            新建会话
          </button>
        </div>
      </div>
      <div className="sessions">
        <section className="card chat-card">
          <div className="between">
            <h2>{scenario?.title.zh || "客服对话"}</h2>
            <span className="hint">
              {busy ? "处理中…" : s.turns.length + " 轮　·　¥" + formatCost(s.cost)}
            </span>
          </div>
          {s.turns.length || pendingMessage ? (
            <Dialogue rows={s.turns} index={i} select={seek} pending={pendingMessage} />
          ) : (
            <div className="kickoff">
              <p>选择示例或输入英文请求，按 Enter 发送。</p>
              <button
                className="quick-pick"
                onClick={() => {
                  setScenario(null);
                  fill(dual);
                }}
              >
                <span>
                  <b>一次取消两笔订单</b>
                  <small>逐笔确认，第二笔可撤回</small>
                </span>
              </button>
              <div className="presets">
                {scenarios.map((r) => (
                  <button
                    key={r.id}
                    onClick={() => {
                      setScenario(r);
                      fill(r.messages[0]);
                    }}
                  >
                    <b>{r.title.zh}</b>
                    <small>
                      {r.persona.name} · {r.focus}
                    </small>
                  </button>
                ))}
              </div>
            </div>
          )}
          {error && (
            <div className="alert" role="alert">
              {error}
              <button aria-label="关闭错误信息" onClick={clearError}>
                <Icon name="close" />
              </button>
            </div>
          )}
          {busy && <div className="thinking">{starting ? "准备沙箱…" : "正在处理请求…"}</div>}
          {confirmable ? (
            <div className="suggestions">
              <span title={preview.opId}>
                待确认 · {preview.label} {preview.orderId || preview.opId}
              </span>
              <button onClick={() => fill("Yes, please proceed.")}>填入确认</button>
              <button
                onClick={() => fill(controller === "semantic" && preview.opId ? `WITHDRAW ${preview.opId}` : "No.")}
              >
                填入撤回
              </button>
            </div>
          ) : scenario &&
            s.turns.length &&
            !busy &&
            prompts.length &&
            !active?.error &&
            !proof?.writes.length ? (
            <div className="suggestions">
              {prompts.map((message) => (
                <button key={message} onClick={() => fill(message)}>
                  {message}
                </button>
              ))}
            </div>
          ) : null}
          <div className="compose">
            <textarea
              ref={field}
              aria-label="发送给客服的消息"
              placeholder="用英文输入请求…"
              rows={3}
              maxLength={4000}
              value={draft}
              onChange={(e) => set(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  submit(draft);
                }
              }}
            />
            <button
              className="play"
              aria-label="发送"
              disabled={busy || !draft.trim()}
              onClick={() => submit(draft)}
            >
              <Icon name="send" />
            </button>
          </div>
        </section>
        {t ? (
          <Ledger key={t.n} t={t} state={s} live />
        ) : (
          <aside className="card ledger standby">
            <h2>交易核对</h2>
            <ol className="audit" aria-label="沙箱操作步骤">
              {[
                ["发送请求", "按订单说明提出请求，等待客服回复。"],
                ["核对预览", "检查订单和金额，决定确认、修改还是撤回。"],
                ["查看结果", "点选对话轮次，核对当时的数据变更。"],
              ].map(([title, detail], i) => (
                <li key={title} className="audit-step">
                  <span className="step-number" aria-hidden="true">{i + 1}</span>
                  <div>
                    <b>{title}</b>
                    <p>{detail}</p>
                  </div>
                </li>
              ))}
            </ol>
          </aside>
        )}
      </div>
      <p className="hint">
        发送消息会调用已配置的模型并产生费用。录制保存在本机，请勿输入真实个人信息。
      </p>
    </>
  );
}
function LocalGuide() {
  return (
    <div className="local-guide card">
      <h1>在本机开启实时沙箱</h1>
      <p>在线版只展示脱敏记录。要发送消息，请先在本地配置模型和模拟订单，密钥保留在服务端。</p>
      <Source url={repo + "#local-console"}>查看安装和配置步骤</Source>
      <JsonBlock data={"uv run python -m api.web_console"} />
      <a
        className="btn primary"
        href="http://127.0.0.1:8010/#live"
        target="_blank"
        rel="noopener noreferrer"
      >
        已启动，打开本地沙箱 <Icon name="out" />
      </a>
    </div>
  );
}
export function Sessions({ screen }: { screen: string }) {
  const store = useSessions();
  return (
    <main className="shell session-page" hidden={screen !== "live" && screen !== "replay"}>
      <div hidden={screen !== "replay"}>
        <Replay store={store} enabled={screen === "replay"} />
      </div>
      <div hidden={screen !== "live"}>{isPages ? <LocalGuide /> : <Live store={store} />}</div>
    </main>
  );
}
