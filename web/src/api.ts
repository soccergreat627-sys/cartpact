import type { GraphSpec, LiveEvent, ProfileName, SessionInfo, Snapshot } from "./model";

export interface Scenario {
  id: string;
  kind: string;
  title: { en: string; zh: string };
  persona: { name: string; zip: string; email: string };
  focus: string;
  messages: string[];
}

export interface SiteProfiles {
  default_profile?: SessionInfo["profile"];
  default_controller?: string;
}

export interface ReplayItem {
  source: "builtin" | "recorded";
  name: string;
  turns: number;
  modified: number;
}

const replayTitles: Record<string, { zh: string; en: string }> = {
  "00-v10-cancel": { zh: "V10 · 取消订单", en: "V10 · Cancel an order" },
  "01-cancel-order": { zh: "基础版 · 取消订单", en: "Baseline · Cancel an order" },
  "02-return-item": { zh: "退货退款", en: "Return an item" },
  "03-exchange-item": { zh: "换货补差价", en: "Exchange an item" },
  "04-update-address": { zh: "更改默认地址", en: "Update an address" },
  "05-cancel-order-single-agent": { zh: "取消订单（单智能体）", en: "Cancel an order (single agent)" },
};

export function replayTitle(item: ReplayItem, lang: "zh" | "en"): string {
  return item.source === "builtin" ? replayTitles[item.name]?.[lang] ?? item.name : item.name;
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail || detail;
    } catch {
      /* 保留状态文本 */
    }
    throw new Error(`${res.status} ${detail}`);
  }
  return res.json() as Promise<T>;
}

const liveApi = {
  scenarios: () => fetch("/api/web/scenarios").then((r) => json<SiteProfiles & { greeting: string; items: Scenario[] }>(r)),
  graph: (mode: string) => fetch(`/api/web/graph?mode=${mode}`).then((r) => json<GraphSpec>(r)),
  replays: () => fetch("/api/web/replays").then((r) => json<{ items: ReplayItem[] }>(r)),
  async replay(source: string, name: string): Promise<LiveEvent[]> {
    const res = await fetch(`/api/web/replays/${source}/${encodeURIComponent(name)}`);
    if (!res.ok) throw new Error(`${res.status} replay not found`);
    const text = await res.text();
    return parseEvents(text);
  },
  createSession: (mode: string, language: string, profile?: ProfileName) =>
    fetch("/api/web/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ mode, language, profile }),
    }).then((r) => json<SessionInfo & { snapshot: Snapshot }>(r)),
  closeSession: (id: string) => fetch(`/api/web/sessions/${id}`, { method: "DELETE" }),
  search: (id: string, q: string) =>
    fetch(`/api/web/sessions/${id}/db?q=${encodeURIComponent(q)}`).then((r) => json<any>(r)),

  /** POST 后读取 SSE 流，逐条回调事件。 */
  async streamTurn(id: string, message: string, onEvent: (event: LiveEvent) => void): Promise<void> {
    const res = await fetch(`/api/web/sessions/${id}/turns`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message }),
    });
    if (!res.ok) await json(res);
    if (!res.body) throw new Error("The server returned an empty stream.");
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut: number;
      while ((cut = buffer.indexOf("\n\n")) >= 0) {
        const chunk = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (line) onEvent(JSON.parse(line.slice(6)));
      }
    }
  },
};

function parseEvents(text: string): LiveEvent[] {
  return text.trim().split(/\r?\n/).filter(Boolean).map((line) => JSON.parse(line));
}

export const isPages = import.meta.env.MODE === "pages";

// Only the published samples belong in the demo. Do not glob user recordings.
function replayOnlyApi(): typeof liveApi {
  const samples = [
    { name: "00-v10-cancel", turns: 2, load: () => import("../replays/00-v10-cancel.jsonl?raw") },
    { name: "01-cancel-order", turns: 2,
      load: () => import("../replays/01-cancel-order.jsonl?raw") },
    { name: "02-return-item", turns: 3,
      load: () => import("../replays/02-return-item.jsonl?raw") },
    { name: "03-exchange-item", turns: 3,
      load: () => import("../replays/03-exchange-item.jsonl?raw") },
    { name: "04-update-address", turns: 2,
      load: () => import("../replays/04-update-address.jsonl?raw") },
    { name: "05-cancel-order-single-agent", turns: 2,
      load: () => import("../replays/05-cancel-order-single-agent.jsonl?raw") },
  ];
  const unavailable = async (): Promise<never> => { throw new Error("Replay only"); };
  return {
    replays: async () => ({
      items: samples.map(({ name, turns }) => ({ source: "builtin" as const, name, turns, modified: 0 })),
    }),
    async replay(source: string, name: string) {
      const sample = samples.find((item) => source === "builtin" && item.name === name);
      if (!sample) throw new Error("Unknown sample");
      return parseEvents((await sample.load()).default);
    },
    scenarios: unavailable, graph: unavailable, createSession: unavailable, closeSession: unavailable,
    search: unavailable, streamTurn: unavailable,
  };
}

export const api = isPages ? replayOnlyApi() : liveApi;
