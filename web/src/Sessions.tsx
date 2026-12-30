import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, isPages, replayTitle } from "./api";
import { Icon, type IconName } from "./Art";
import { Player, Source, JsonBlock, Drawer, repo, pad } from "./Shared";
import { evidence } from "./evidence";
import { countKinds, formatCost, type Turn, type State } from "./model";
import { useSessions } from "./useSessions";

type SessionTools = ReturnType<typeof useSessions>;
type InspectorTab = "changes" | "snapshot" | "trace" | "search";
const titles: Record<InspectorTab, string> = {
  changes: "写入明细",
  snapshot: "数据快照",
  trace: "模型与工具",
  search: "搜索沙箱",
};
const icons: Record<InspectorTab, IconName> = {
  changes: "list",
  snapshot: "db",
  trace: "code",
  search: "search",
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
  const proof = evidence(state, t.n, "zh"),
    counts = countKinds(t);
  return (
    <aside className="card ledger">
      <div className="between">
        <h2>交易核对</h2>
        <span className="round">第 {pad(t.n)} 轮</span>
      </div>
      <div className={"outcome " + proof.phase}>
        <Icon
          name={
            proof.phase === "written"
              ? "done"
              : proof.phase === "pending"
                ? "clock"
                : proof.phase === "error"
                  ? "warn"
                  : "layers"
          }
          size={21}
        />
        <div>
          <h3>{proof.title}</h3>
          <p>{proof.detail}</p>
          {proof.opId && <code>{proof.opId}</code>}
        </div>
      </div>
      <div className="audit">
        {proof.audit.map((a) => (
          <div key={a.id} className={"audit-step " + a.tone}>
            <i>
              <Icon
                name={
                  a.tone === "ok"
                    ? "check"
                    : a.tone === "pending"
                      ? "clock"
                      : a.tone === "error"
                        ? "warn"
                        : "layers"
                }
                size={13}
              />
            </i>
            <div>
              <b>{a.label}</b>
              <p>{a.detail}</p>
            </div>
          </div>
        ))}
      </div>
      {proof.tasks.length > 1 && (
        <details className="fold">
          <summary>关联任务 · {proof.tasks.length}</summary>
          {proof.tasks.map((r, i) => (
            <p key={i}>
              {r.orderId} · {r.label} · {r.statusLabel}
            </p>
          ))}
        </details>
      )}
      <div className="turn-meter">
        <span>
          模型 <b>{counts.model || 0}</b>
        </span>
        <span>
          工具 <b>{counts.tool || 0}</b>
        </span>
        {t.latency != null && <span>{(t.latency / 1000).toFixed(1)} s</span>}
        {t.cost != null && <span title="原始运行估算费用">¥{formatCost(t.cost)}</span>}
      </div>
      <div className="inspect-links">
        {(Object.keys(titles) as InspectorTab[])
          .filter((k) => live || k !== "search")
          .map((k) => (
            <button key={k} onClick={() => open(k)}>
              <Icon name={icons[k]} size={16} />
              {titles[k]}
              <Icon name="next" size={14} />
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
          <div className="agent-title">
            <img src={import.meta.env.BASE_URL + "logo.svg"} alt="" width="21" /> CartPact
          </div>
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
          <div className="eyebrow">运行记录 · 只读</div>
          <h1>对话回放</h1>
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
                <span className="hint">回放不调用模型</span>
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
            费用和耗时来自对应录制。模型、工具按已记录的调用计数，程序内的业务读写会单独显示在写入明细中。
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
  function reset(mode = agentMode) {
    if (!busy) {
      newSession(mode);
      seek(-1);
      set("");
    }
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
  const confirmable =
    preview && proof?.pending.length === 1 && i === s.turns.length - 1 && !busy && !active?.error;
  return (
    <>
      <div className="page-title">
        <div>
          <div className="eyebrow">本地 · 独立订单库</div>
          <h1>实时沙箱</h1>
        </div>
        <div className="actions">
          <div className="segments">
            {["multi", "single"].map((m) => (
              <button
                key={m}
                disabled={busy}
                aria-pressed={agentMode === m}
                onClick={() => {
                  if (agentMode !== m) reset(m);
                }}
              >
                {m === "multi" ? "多智能体" : "单智能体"}
              </button>
            ))}
          </div>
          <button className="btn white" onClick={() => reset()} disabled={busy}>
            <Icon name="plus" />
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
              <h3>从哪笔请求开始？</h3>
              <p>选一个示例填入输入框。你可以直接编辑，按 Enter 发送。</p>
              <button
                className="quick-pick"
                onClick={() => {
                  setScenario(null);
                  fill(dual);
                }}
              >
                <Icon name="fork" />
                <span>
                  <b>一次取消两笔订单</b>
                  <small>分别确认，试着在第二笔改口</small>
                </span>
                <Icon name="arrow" />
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
                onClick={() => fill("No. Withdraw the current proposal. Please leave everything as it is.")}
              >
                填入撤回
              </button>
            </div>
          ) : scenario &&
            s.turns.length &&
            !busy &&
            suggestions.length &&
            !active?.error &&
            !proof?.writes.length ? (
            <div className="suggestions">
              {suggestions
                .filter((m) => !/^yes/i.test(m))
                .map((m) => (
                  <button key={m} onClick={() => fill(m)}>
                    {m}
                  </button>
                ))}
            </div>
          ) : null}
          <div className="compose">
            <textarea
              ref={field}
              placeholder="用英文输入请求，可随时补充或改口…"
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
          <aside className="card standby">
            <div className="symbol">
              <Icon name="done" size={32} />
            </div>
            <h2>逐笔核对交易</h2>
            <p>
              请求发出后，查看订单预览、用户授权和沙箱写入的先后顺序。点选任意一轮，检查当时的数据和模型输入输出。
            </p>
            <div className="guide-steps">
              {["发送请求，检查预览", "确认或改口，观察状态", "对比快照，核对写入"].map((x, n) => (
                <span key={x}>
                  <b>{pad(n + 1)}</b>
                  {x}
                </span>
              ))}
            </div>
          </aside>
        )}
      </div>
      <p className="hint">
        使用英文沙箱场景。消息会发送给配置的模型并产生费用，录制保存在本机。切换智能体将新建会话。请勿填写真实个人信息。
      </p>
    </>
  );
}
function LocalGuide() {
  return (
    <div className="local-guide card">
      <div className="symbol">
        <Icon name="live" size={28} />
      </div>
      <h1>在本机开启实时沙箱</h1>
      <p>在线演示只读取脱敏记录。要自己发消息，请在本地配置模型和模拟订单，密钥仅保存在你的服务端。</p>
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
    <main className="shell" hidden={screen !== "live" && screen !== "replay"}>
      <div hidden={screen !== "replay"}>
        <Replay store={store} enabled={screen === "replay"} />
      </div>
      <div hidden={screen !== "live"}>{isPages ? <LocalGuide /> : <Live store={store} />}</div>
    </main>
  );
}
