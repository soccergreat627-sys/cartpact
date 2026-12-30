import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { api, isPages, type ReplayItem, type Scenario, type SiteProfiles } from "./api";
import { emptyState, reducer, type Action, type LiveEvent, type ProfileName, type State } from "./model";

type Language = "zh" | "en";

function errorText(reason: unknown) {
  return reason instanceof Error ? reason.message : String(reason);
}

function initialMode() {
  try {
    return localStorage.getItem("cartpact.mode") === "single" ? "single" : "multi";
  } catch {
    return "multi";
  }
}

// If an SSE stream ends during a tool or model call, its nodes must not keep spinning.
function sessionReducer(state: State, action: Action): State {
  const next = reducer(state, action);
  if (action.type !== "event" || action.event.type !== "turn_error") return next;
  const turns = next.turns.map((turn) => {
    if (turn.n !== action.event.turn) return turn;
    const nodes = { ...turn.nodes };
    for (const node of Object.values(nodes)) {
      if (node.status === "running") nodes[node.id] = { ...node, status: "error" };
    }
    return { ...turn, nodes };
  });
  return { ...next, turns };
}

function aggregate(events: LiveEvent[], incomplete: string): State {
  let state = emptyState;
  for (const event of events) state = sessionReducer(state, { type: "event", event });
  // A saved recording can be read while its last response is still being written.
  for (const turn of state.turns) {
    if (turn.running) {
      state = sessionReducer(state, {
        type: "event",
        event: { type: "turn_error", turn: turn.n, error: incomplete },
      });
    }
  }
  if (!state.turns.length) throw new Error(incomplete);
  return state;
}

function keyOf(item: ReplayItem) {
  return `${item.source}/${item.name}`;
}

function useReplays(lang: Language) {
  const [replays, setReplays] = useState<ReplayItem[]>([]);
  const [replayKey, setReplayKey] = useState("");
  const [listLoading, setListLoading] = useState(true);
  const [listError, setListError] = useState("");
  const [loaded, setLoaded] = useState<{ item: ReplayItem; state: State; error: string } | null>(null);
  const listRequest = useRef(0);

  const refreshReplays = useCallback(async () => {
    const request = ++listRequest.current;
    try {
      const { items } = await api.replays();
      if (request !== listRequest.current) return;
      setListError("");
      setReplays(items);
      setReplayKey((key) => {
        if (items.some((item) => keyOf(item) === key)) return key;
        return items.length ? keyOf(items[0]) : "";
      });
    } catch (reason) {
      if (request === listRequest.current) setListError(errorText(reason));
    } finally {
      if (request === listRequest.current) setListLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshReplays();
    return () => {
      listRequest.current++;
    };
  }, [refreshReplays]);

  const selected = replays.find((item) => keyOf(item) === replayKey);
  const current = loaded && keyOf(loaded.item) === replayKey ? loaded : null;
  const unchanged =
    current &&
    !current.error &&
    selected?.modified === current.item.modified &&
    selected.turns === current.item.turns;
  const ready = unchanged || (selected && current?.item === selected);
  const incomplete =
    lang === "zh"
      ? "录制尚未完成，请稍后刷新。"
      : "This recording is incomplete. Refresh to check for updates.";

  useEffect(() => {
    if (!selected || ready) return;
    let active = true;
    api
      .replay(selected.source, selected.name)
      .then((events) => {
        if (active) setLoaded({ item: selected, state: aggregate(events, incomplete), error: "" });
      })
      .catch((reason) => {
        if (active) setLoaded({ item: selected, state: emptyState, error: errorText(reason) });
      });
    return () => {
      active = false;
    };
  }, [selected, ready, incomplete]);

  return {
    replays,
    replayKey,
    setReplayKey,
    refreshReplays,
    replay: current?.state ?? emptyState,
    replayError: listError || current?.error || "",
    replayLoading: listLoading || (!!selected && !ready),
  };
}

function closeSession(id: string | null) {
  if (id) void api.closeSession(id).catch(() => undefined);
}

export function useSessions(lang: Language = "zh") {
  const recordings = useReplays(lang);
  const [live, dispatch] = useReducer(sessionReducer, emptyState);
  const [agentMode, setAgentMode] = useState<string>(initialMode);
  const [site, setSite] = useState<SiteProfiles>({});
  const [choice, setChoice] = useState<ProfileName>();
  const profile = live.session?.profile ?? choice ?? site.default_profile;
  const controller = live.session?.controller ?? choice ?? site.default_controller;
  const [greeting, setGreeting] = useState("Hi! How can I help you today?");
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [scenario, setScenario] = useState<Scenario | null>(null);
  const [busy, setBusy] = useState(false);
  const [starting, setStarting] = useState(false);
  const [pendingMessage, setPendingMessage] = useState("");
  const [error, setError] = useState("");
  const clearError = useCallback(() => setError(""), []);
  const session = useRef<string | null>(null);
  const sending = useRef(false);
  const mounted = useRef(false);

  useEffect(() => {
    if (isPages) return;
    mounted.current = true;
    let active = true;
    api
      .scenarios()
      .then((data) => {
        if (!active) return;
        setSite({ default_profile: data.default_profile, default_controller: data.default_controller });
        setScenarios(data.items);
        setGreeting(data.greeting);
      })
      .catch((reason) => {
        if (active) setError(errorText(reason));
      });
    return () => {
      mounted.current = false;
      active = false;
      closeSession(session.current);
      session.current = null;
    };
  }, []);

  // Switching display tabs does not reset the live sandbox. Only a new session does.
  function newSession(mode: string = agentMode) {
    if (isPages || sending.current) return;
    closeSession(session.current);
    session.current = null;
    dispatch({ type: "reset" });
    setScenario(null);
    clearError();
    setAgentMode(mode);
    try {
      localStorage.setItem("cartpact.mode", mode);
    } catch {
      /* Private browsing. */
    }
  }

  function setProfile(name: ProfileName | undefined) {
    if (session.current || sending.current || isPages) return;
    setChoice(name);
    clearError();
  }

  async function send(text: string) {
    const message = text.trim();
    if (isPages || !message || sending.current) return;
    sending.current = true;
    setBusy(true);
    setPendingMessage(message);
    clearError();
    let turn: number | undefined;
    let finished = false;
    const interrupted =
      lang === "zh"
        ? "回复中断，请先检查当前订单状态。"
        : "Response interrupted. Check the order status before retrying.";
    try {
      if (!session.current) {
        setStarting(true);
        const created = await api.createSession(controller === "classic" ? agentMode : "multi", "en", choice);
        if (!mounted.current) {
          closeSession(created.id);
          return;
        }
        session.current = created.id;
        dispatch({ type: "session", session: created, snapshot: created.snapshot });
        setStarting(false);
      }
      await api.streamTurn(session.current, message, (event) => {
        if (!mounted.current) return;
        if (event.type === "turn_start") {
          turn = event.turn;
          setPendingMessage("");
        }
        if (event.type === "turn_end" || event.type === "turn_error") {
          finished = true;
          if (event.type === "turn_error") setError(event.error || interrupted);
        }
        dispatch({ type: "event", event });
      });
      if (!finished) throw new Error(interrupted);
    } catch (reason) {
      if (!mounted.current || finished) return;
      const detail = errorText(reason);
      if (turn != null) dispatch({ type: "event", event: { type: "turn_error", turn, error: detail } });
      setError(detail);
    } finally {
      sending.current = false;
      if (mounted.current) {
        setStarting(false);
        setBusy(false);
        setPendingMessage("");
        if (turn != null) void recordings.refreshReplays();
      }
    }
  }

  const sent = new Set(live.turns.filter((turn) => !turn.error).map((turn) => turn.message));
  if (pendingMessage) sent.add(pendingMessage);
  const suggestions = scenario?.messages.filter((message) => !sent.has(message)) ?? [];

  return {
    ...recordings,
    live,
    scenarios,
    greeting: live.session?.greeting ?? greeting,
    scenario,
    setScenario,
    suggestions,
    agentMode,
    profile,
    controller,
    site,
    setProfile,
    newSession,
    send,
    busy,
    starting,
    pendingMessage,
    error,
    clearError,
  };
}
