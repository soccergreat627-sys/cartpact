import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { api, isPages, replayTitle, type ReplayItem, type Scenario } from "./api";
import { LangContext, type Lang, useT } from "./i18n";
import { countKinds, emptyState, formatCost, pendingActions, reducer, type GraphSpec, type LiveEvent } from "./model";
import { ChatPanel } from "./components/ChatPanel";
import { DbPanel } from "./components/DbPanel";
import { GraphView } from "./components/GraphView";
import { TraceTree } from "./components/TraceTree";

type Source = "live" | "replay";

function readPref<T extends string>(key: string, fallback: T): T {
  try { return (localStorage.getItem(key) as T) || fallback; } catch { return fallback; }
}
function writePref(key: string, value: string) {
  try { localStorage.setItem(key, value); } catch { /* 隐私模式下忽略 */ }
}

/** 回放：按录制时间间隔重放事件，间隔压缩到可观看的范围。 */
function useReplay(dispatch: (e: LiveEvent) => void, reset: () => void) {
  const [events, setEvents] = useState<LiveEvent[]>([]);
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  useEffect(() => {
    if (!playing || index >= events.length) { if (index >= events.length) setPlaying(false); return; }
    const ev = events[index];
    const prev = events[index - 1];
    let delay = prev?.ts && ev.ts ? Math.min(1400, Math.max(40, (ev.ts - prev.ts) * 1000)) : 0;
    if (ev.type === "turn_start") delay = Math.max(delay, 1100);
    if (prev?.type === "turn_end") delay = Math.max(delay, 1600);
    const timer = setTimeout(() => { dispatch(ev); setIndex((i) => i + 1); }, delay / speed);
    return () => clearTimeout(timer);
  }, [playing, index, events, speed, dispatch]);
  // Show the first completed turn immediately in the static demo.
  const advance = useCallback((list: LiveEvent[], from: number) => {
    setPlaying(false);
    let cursor = from;
    while (cursor < list.length) {
      const event = list[cursor++];
      dispatch(event);
      if (event.type === "turn_end" || event.type === "turn_error") break;
    }
    setIndex(cursor);
  }, [dispatch]);
  const load = useCallback((list: LiveEvent[]) => {
    reset();
    setEvents(list);
    if (isPages) advance(list, 0);
    else { setIndex(0); setPlaying(list.length > 0); }
  }, [reset, advance]);
  const restart = () => { reset(); setIndex(0); setPlaying(true); };
  const next = () => advance(events, index);
  return { events, index, playing, setPlaying, speed, setSpeed, load, restart, next };
}

export default function App() {
  const [lang, setLang] = useState<Lang>(() => readPref("cartpact.lang", "zh"));
  useEffect(() => { document.documentElement.lang = lang === "zh" ? "zh-CN" : "en"; }, [lang]);
  return (
    <LangContext.Provider value={lang}>
      <Console lang={lang} setLang={(l) => { setLang(l); writePref("cartpact.lang", l); }} />
    </LangContext.Provider>
  );
}

function Console({ lang, setLang }: { lang: Lang; setLang: (l: Lang) => void }) {
  const t = useT();
  const [state, rawDispatch] = useReducer(reducer, emptyState);
  const dispatch = useCallback((event: LiveEvent) => rawDispatch({ type: "event", event }), []);
  const reset = useCallback(() => rawDispatch({ type: "reset" }), []);
  const [source, setSource] = useState<Source>(() => isPages ? "replay" : readPref("cartpact.source", "replay"));
  const [agentMode, setAgentMode] = useState<string>(() => readPref<string>("cartpact.mode", "multi"));
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [greeting, setGreeting] = useState("Hi! How can I help you today?");
  const [scenario, setScenario] = useState<Scenario | null>(null);
  const [replays, setReplays] = useState<ReplayItem[]>([]);
  const [replayKey, setReplayKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [starting, setStarting] = useState(false);
  const [toast, setToast] = useState("");
  const [pinnedTurn, setPinnedTurn] = useState<number | null>(null);
  const [pinnedSnap, setPinnedSnap] = useState<number | null>(null);
  const [flashSeq, setFlashSeq] = useState(0);
  const [pendingMessage, setPendingMessage] = useState("");
  const [idleGraph, setIdleGraph] = useState<GraphSpec | null>(null);
  const sessionRef = useRef<string | null>(null);
  const replay = useReplay(dispatch, reset);

  useEffect(() => {
    if (!isPages) api.scenarios().then((r) => { setScenarios(r.items); setGreeting(r.greeting); }).catch((e) => setToast(String(e)));
    api.replays().then((r) => setReplays(r.items)).catch(() => undefined);
  }, []);

  useEffect(() => { setFlashSeq((n) => n + 1); }, [state.snapshot]);
  // 会话创建前也显示所选模式的骨架图。
  useEffect(() => { if (!isPages) api.graph(agentMode).then(setIdleGraph).catch(() => undefined); }, [agentMode]);
  useEffect(() => { if (toast) { const id = setTimeout(() => setToast(""), 6000); return () => clearTimeout(id); } }, [toast]);

  // 切到回放时自动载入第一份录制。
  useEffect(() => {
    if (source !== "replay" || !replays.length || replayKey) return;
    const first = replays[0];
    setReplayKey(`${first.source}/${first.name}`);
  }, [source, replays, replayKey]);
  useEffect(() => {
    if (source !== "replay" || !replayKey) return;
    const [src, name] = replayKey.split("/");
    let active = true;
    replay.load([]);
    api.replay(src, name).then((events) => {
      if (active) replay.load(events);
    }).catch((e) => { if (active) setToast(String(e)); });
    setPinnedTurn(null); setPinnedSnap(null);
    return () => { active = false; };
  }, [source, replayKey, replay.load]);

  async function closeLive() {
    const id = sessionRef.current;
    sessionRef.current = null;
    if (id) api.closeSession(id).catch(() => undefined);
  }

  async function ensureSession(): Promise<string> {
    if (sessionRef.current) return sessionRef.current;
    setStarting(true);
    try {
      const s = await api.createSession(agentMode, "en");
      sessionRef.current = s.id;
      rawDispatch({ type: "session", session: s, snapshot: s.snapshot });
      return s.id;
    } finally {
      setStarting(false);
    }
  }

  async function send(text: string) {
    setBusy(true);
    setPinnedTurn(null); setPinnedSnap(null);
    // 会话启动需要几秒，先把用户消息显示出来。
    setPendingMessage(text);
    let activeTurn: number | undefined;
    try {
      const id = await ensureSession();
      await api.streamTurn(id, text, (event) => {
        if (event.type === "turn_start") { activeTurn = event.turn; setPendingMessage(""); }
        if (event.type === "turn_end" || event.type === "turn_error") activeTurn = undefined;
        dispatch(event);
      });
      if (activeTurn != null) throw new Error(t("streamLost"));
    } catch (e) {
      if (activeTurn != null) dispatch({ type: "turn_error", turn: activeTurn, error: String(e) });
      setToast(String(e));
    } finally {
      setPendingMessage("");
      setBusy(false);
    }
  }

  function switchSource(next: Source) {
    if (isPages || busy || next === source) return;
    replay.setPlaying(false);
    reset(); setScenario(null); setPinnedTurn(null); setPinnedSnap(null);
    if (next === "replay") { closeLive(); setReplayKey(""); api.replays().then((r) => setReplays(r.items)).catch(() => undefined); }
    setSource(next); writePref("cartpact.source", next);
  }

  function newSession(mode: string = agentMode) {
    closeLive(); reset(); setScenario(null); setPinnedTurn(null); setPinnedSnap(null);
    setAgentMode(mode); writePref("cartpact.mode", mode);
  }

  const turns = state.turns;
  const last = turns[turns.length - 1];
  const traceTurn = turns.find((x) => x.n === pinnedTurn) || last;
  const liveTurn = last?.n ?? 0;
  const snapTurns = [0, ...turns.filter((x) => !x.running || state.snapshots[x.n]).map((x) => x.n)];
  const viewSnap = pinnedSnap ?? liveTurn;
  const viewSnapshot = viewSnap === liveTurn ? state.snapshot : state.snapshots[viewSnap] || state.snapshot;
  const viewChanges = turns.find((x) => x.n === viewSnap)?.changes || [];
  const modelCalls = useMemo(() => turns.reduce((s, x) => s + (countKinds(x).model || 0), 0), [turns]);
  const graph = state.session?.graph || idleGraph || { mode: agentMode, nodes: [], edges: [] };
  const running = !!last?.running;
  const mode = state.session?.mode || agentMode;

  function restartReplay() {
    setPinnedTurn(null);
    setPinnedSnap(null);
    replay.restart();
  }

  const complete = replay.events.length > 0 && replay.index === replay.events.length;
  const selected = replays.find((r) => replayKey === `${r.source}/${r.name}`);
  function nextTurn() {
    setPinnedTurn(null); setPinnedSnap(null);
    replay.next();
  }

  const replayBar = (
    <>
      {isPages && (
        <div className="turn-controls">
          <span aria-live="polite">{complete ? t("completed") : t("turns")} · {turns.length} / {selected?.turns ?? 0}</span>
          <button className="btn primary" disabled={!replay.events.length} onClick={complete ? restartReplay : nextTurn}>
            {complete ? t("again") : t("next")} {complete ? "↺" : "→"}
          </button>
        </div>
      )}
    <div className="replay-bar">
      <button className="btn" disabled={!replay.events.length}
        onClick={() => replay.index === replay.events.length ? restartReplay() : replay.setPlaying(!replay.playing)}>
        <svg aria-hidden="true" viewBox="0 0 20 20"><path d={replay.playing ? "M4 3h4v14H4zm8 0h4v14h-4z" : "M5 3v14l12-7z"} /></svg>
        {replay.playing ? t("pause") : t("play")}
      </button>
      <button className="btn" disabled={!replay.events.length} onClick={restartReplay} aria-label={t("restart")} title={t("restart")}>
        <svg aria-hidden="true" viewBox="0 0 20 20">
          <path d="M3 3v5h5M3 8A7 7 0 1 1 4 14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      <div className="progress"><i style={{ width: `${replay.events.length ? (replay.index / replay.events.length) * 100 : 0}%` }} /></div>
      <div className="seg">
        {[1, 2, 4].map((s) => <button key={s} className={replay.speed === s ? "on" : ""} onClick={() => replay.setSpeed(s)}>{s}×</button>)}
      </div>
    </div>
    </>
  );

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand"><img src={import.meta.env.BASE_URL + "logo.svg"} alt="" /><b>CartPact</b><span>{t("console")}</span></div>
        {isPages ? <span className="demo-label">{t("demo")}</span> : (
          <div className="seg">
            <button className={source === "live" ? "on" : ""} disabled={busy} onClick={() => switchSource("live")}>{t("live")}</button>
            <button className={source === "replay" ? "on" : ""} disabled={busy} onClick={() => switchSource("replay")}>{t("replay")}</button>
          </div>
        )}
        {source === "live" ? (
          <div className="seg">
            <button className={mode === "single" ? "on" : ""} disabled={busy} onClick={() => newSession("single")}>{t("single")}</button>
            <button className={mode === "multi" ? "on" : ""} disabled={busy} onClick={() => newSession("multi")}>{t("multi")}</button>
          </div>
        ) : (
          <select className="select" aria-label={t("replayPick")} value={replayKey} onChange={(e) => setReplayKey(e.target.value)} title={t("replayHint")}>
            {!replays.length && <option value="">{t("replayPick")}</option>}
            {replays.map((r) => (
              <option key={`${r.source}/${r.name}`} value={`${r.source}/${r.name}`}>
                {replayTitle(r, lang)} · {r.turns}{lang === "zh" ? " 轮" : "T"}
              </option>
            ))}
          </select>
        )}
        <div className="spacer" />
        <div className={"status-dot" + (running ? "" : " idle")}><i />{running ? `${t("turn") === "第" ? `第 ${last.n} 轮` : `Turn ${last.n}`} · ${source === "replay" && !replay.playing ? t("paused") : t("running")}` : mode === "single" ? t("single") : t("multi")}</div>
        <div className="meter" title={source === "replay" ? t("replayHint") : undefined}>
          <span>{t("turns")} <b>{turns.length}</b></span>
          <span>{t("modelCalls")} <b>{modelCalls}</b></span>
          <span>{source === "replay" ? t("recordedCost") : t("cost")} <b className="mono">¥{formatCost(state.cost)}</b></span>
        </div>
        <div className="seg">
          <button className={lang === "en" ? "on" : ""} onClick={() => setLang("en")}>EN</button>
          <button className={lang === "zh" ? "on" : ""} onClick={() => setLang("zh")}>中</button>
        </div>
        {source === "live" && <button className="btn" disabled={busy} onClick={() => newSession()}>↺ {t("newSession")}</button>}
      </header>

      {isPages && (
        <aside className="demo-guide">
          <div><strong>{t("guide")}</strong><span>{t("sampleInfo")}</span></div>
          <a href="../">{t("report")}</a>
          <a className="install" href="https://github.com/soccergreat627-sys/cartpact#local-console" target="_blank" rel="noreferrer">{t("install")} ↗</a>
        </aside>
      )}
      <main className="columns">
        <ChatPanel greeting={state.session?.greeting || greeting} turns={turns} live={source === "live"} busy={busy || running}
          starting={starting} scenarios={scenarios} scenario={scenario} onScenario={setScenario} onSend={send}
          selected={traceTurn?.n ?? 0} onSelect={(n) => { setPinnedTurn(n); setPinnedSnap(n); }}
          pending={pendingActions(state.snapshot)} replayBar={replayBar} pendingMessage={pendingMessage} />

        <DbPanel key={source === "replay" ? replayKey : "live"} snapshot={viewSnapshot} changes={viewChanges} turns={snapTurns} viewTurn={viewSnap}
          onViewTurn={(n) => setPinnedSnap(n === liveTurn ? null : n)} liveTurn={liveTurn}
          sessionId={source === "live" ? state.session?.id : undefined} flashSeq={flashSeq} />

        <section className="col">
          <div className="col-h"><h2><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M6 8v8m0-4h9q3 0 3-3V8"/><circle cx="6" cy="5" r="3"/><circle cx="18" cy="5" r="3"/><circle cx="6" cy="19" r="3"/></svg>{t("trace")}</h2><small>LangGraph · {mode === "single" ? t("single") : t("multi")}</small></div>
          <GraphView graph={graph} turn={traceTurn} />
          {turns.length > 0 && (
            <div className="turn-tabs">
              {turns.map((x) => (
                <button key={x.n} className={x.n === traceTurn?.n ? "on" : ""} onClick={() => setPinnedTurn(x.n === liveTurn ? null : x.n)}>
                  {x.running && <span className="spin" />}{lang === "zh" ? `第 ${x.n} 轮` : `Turn ${x.n}`}
                </button>
              ))}
            </div>
          )}
          <div className="col-b">
            {traceTurn ? <TraceTree key={traceTurn.n} turn={traceTurn} onJump={() => setPinnedSnap(traceTurn.n === liveTurn ? null : traceTurn.n)} />
              : <div className="empty">{t("noTurn")}</div>}
          </div>
        </section>
      </main>
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}
