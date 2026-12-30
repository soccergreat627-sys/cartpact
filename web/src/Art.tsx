import { useId } from "react";

const glyphs = {
  lab: "M3 5h5M3 12h11M3 19h6M14 5h7m-1 7h1m-6 7h6 M14 5a3 3 0 1 1-6 0a3 3 0 1 1 6 0 M20 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0 M15 19a3 3 0 1 1-6 0a3 3 0 1 1 6 0",
  logs: "M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2h-9l-5 4v-4a2 2 0 0 1-2-2Z M7 8h10M7 13h6",
  live: "m4 4 16 8-16 8 3-8Zm3 8h13",
  report: "M4 20V10m8 10V4m8 16v-7",
  next: "m9 5 7 7-7 7",
  prev: "m15 5-7 7 7 7",
  down: "m6 9 6 6 6-6",
  out: "M6 18 18 6M7 6h11v11",
  arrow: "M4 12h16m-6-6 6 6-6 6",
  close: "m6 6 12 12M6 18 18 6",
  copy: "M8 8h12v13H8zm8-4V3H4v13h1",
  check: "m4 12 5 5L20 6",
  eye: "M2 12C7 2 17 2 22 12 17 22 7 22 2 12Zm13 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  fork: "M5 4v11a5 5 0 0 0 5 5h9m-4-4 4 4-4 3M5 12c1-6 7-5 14-5m-4-4 4 4-4 4",
  play: "M6 4v16l14-8Z",
  pause: "M6 5h3v14H6zm9 0h3v14h-3z",
  reset: "M3 5v6h6M3 11a9 9 0 1 1 2 7",
  pin: "M20 10c0 6-8 12-8 12S4 16 4 10a8 8 0 0 1 16 0Zm-5 0a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  swap: "M3 7h17l-4-4m5 14H4l4 4",
  refund: "M4 6h16v13H4zm0 5h16M8 15h3",
  plus: "M5 12h14M12 5v14",
  code: "m7 6-6 6 6 6m10-12 6 6-6 6M14 3l-4 18",
  clock: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2",
  dots: "M4 12h.1M12 12h.1M20 12h.1",
  list: "M4 5h.1M4 12h.1M4 19h.1M9 5h11M9 12h11M9 19h11",
  compare: "M10 3H4v18h6 M14 3h6v18h-6 M12 2v20",
  warn: "M12 3 2 20h20ZM12 10v4m0 3h.01",
  db: "M3 6c0-5 18-5 18 0s-18 5-18 0v12c0 5 18 5 18 0V6M3 12c0 5 18 5 18 0",
  gear: "M12 3 3 8v9l9 5 9-5V8Zm0 0v9m-9-4 9 5 9-5m-9 5v9",
  send: "M12 20V4m-7 7 7-7 7 7",
  layers: "m2 7 10-5 10 5-10 5Zm0 5 10 5 10-5M2 17l10 5 10-5",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-2 5 6 6",
  done: "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M8 12l3 3 6-6",
  book: "M12 6C9 4 6 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-4-1-7-1-10 1v14",
};
export type IconName = keyof typeof glyphs;
export function Icon({ name, size = 17 }: { name: IconName; size?: number }) {
  return (
    <svg
      width={size}
      height={size}
      className="icon"
      viewBox="0 0 24 24"
      fill={name === "play" || name === "pause" ? "currentColor" : "none"}
      stroke="currentColor"
      strokeLinecap="round"
      strokeLinejoin="round"
      strokeWidth={name === "check" ? 2.6 : 1.85}
      aria-hidden
    >
      <path d={glyphs[name]} />
    </svg>
  );
}

// Independently drawn goods, reused in the timeline and in the scene.
function Merchandise({ kind }: { kind: string }) {
  const u = "paint" + useId().replace(/:/g, "");
  const paint = (n: number) => "url(#" + u + n + ")";
  const colors = [
    ["#fff0b5", "#ffb053"],
    ["#ffb75f", "#cb6334"],
    ["#f5fbff", "#adc9f9"],
    ["#6886cc", "#2c4987"],
    ["#ff6b42", "#b52028"],
    ["#ffffff", "#c1d1f9"],
    ["#86fefa", "#3787f7", "#4542c2"],
    ["#bbccff", "#eefcff"],
    ["#fff", "#c5e2ff"],
    ["#f6a757", "#eb864e"],
    ["#86efd8", "#2ba784"],
    ["#a3caff", "#556aca"],
  ];
  return (
    <g>
      <defs>
        {colors.map((c, i) => (
          <linearGradient key={i} id={u + i} x2=".75" y2="1">
            {c.map((s, j) => (
              <stop key={s} offset={j / (c.length - 1)} stopColor={s} />
            ))}
          </linearGradient>
        ))}
      </defs>
      {kind === "parcel" ? (
        <g strokeLinejoin="round">
          <path fill={paint(9)} d="m14 33 43 19v51L14 82z" />
          <path fill={paint(1)} d="M57 103V51l49-21v50z" />
          <path fill={paint(0)} d="M14 33 62 13l44 17-49 23Z" />
          <path fill="#ffe7ab" d="M31 26 43 21l45 18v16l-6 1-5 6V44Z" />
          <path fill="#f6be7f" d="m77 44 11-5v16l-6 1-5 6Z" />
          <path
            fill="none"
            stroke="#fff"
            strokeOpacity=".6"
            strokeWidth="1.2"
            d="m15 33 42 20 48-23M57 53v48"
          />
          <path fill="#fff3d7" d="m21 50 24 10v20L21 69Z" />
          <path d="m25 55 16 7M25 59l11 5m-11-1 16 7" fill="none" stroke="#995730" strokeWidth="1.6" />
          <path
            fill="none"
            stroke="#7d442f"
            strokeWidth="1.8"
            d="m89 76 11-5m-9 0v-8m-2 4 2-4 2 2m5 2v-8m-2 4 2-4 2 2"
          />
        </g>
      ) : kind === "shoe" ? (
        <g transform="translate(-3 3) rotate(-9 60 60)" strokeLinejoin="round">
          <path d="M8 64 21 61l75-9 17 8 1 13-9 6-26 2-10-3-12 4-29 1C8 83 5 72 8 64" fill="#183471" />
          <path fill={paint(2)} d="m8 60 6-5 92-5 9 10v9l-10 6-28 1-12-2-15 4H21L8 71Z" />
          <path
            fill={paint(8)}
            d="M9 60q3-8 23-10l25-15 7-10 9 2 6 11c14 4 22-11 26-5l8 26-9 6H76l-20 5H29L9 65Z"
          />
          <path
            fill={paint(4)}
            d="M9 59q6-8 17-8l12 1L54 66l-21 3L9 65Z M79 39q11 4 24-6l8 16-16 1-13 9-10-3Z"
          />
          <path d="m99 42 6 15 9 3-1-14-5-12Z" fill="#ff9568" />
          <path d="M56 36 65 19l7 2 5 17-10-1-17 15-10-5Z" fill="#ff6044" />
          <path
            d="M45 44 55 50M53 39l10 6m-3-12 10 6"
            stroke="#fff"
            strokeWidth="3"
            strokeLinecap="round"
          />
          <path fill="#284FC4" d="M52 54 66 45l12 9 14-6-18 16-11-9-6 4Z" />
          <path d="m9 62 22 6h21l21-5h32l8-4" stroke="#fff" fill="none" strokeWidth="3.5" />
          <path d="M84 69h19" stroke="#254691" strokeLinecap="round" strokeWidth="3" />
          <path fill="none" stroke="#ff7357" strokeWidth="2.4" d="m102 36 3-9h5v18" />
        </g>
      ) : kind === "tablet" ? (
        <g transform="translate(12 8) skewY(-12) rotate(10 50 50)">
          <rect x="14" y="8" width="76" height="99" rx="8" fill={paint(3)} />
          <rect
            x="10"
            y="5"
            width="76"
            height="99"
            rx="8"
            fill="#17264e"
            stroke={paint(7)}
            strokeWidth="2"
          />
          <rect x="15" y="11" width="66" height="87" rx="4" fill={paint(6)} />
          <path d="M15 90V63C40 35 53 67 81 23v39C62 52 40 82 15 90" fill="#aeffef" opacity=".85" />
          <path fill="#6d4cf0" d="M15 93Q34 56 49 74T81 52v41q0 5-5 5H19q-4 0-4-5" />
          <path fill="#93b4ff" d="M15 80Q41 39 67 78L52 98H19q-4 0-4-5Z" />
          <path fill="#466ff6" d="M15 91q17-41 42 7H19q-4 0-4-5" />
          <path d="M39 95h17" fill="none" stroke="white" strokeWidth="1.8" strokeLinecap="round" />
        </g>
      ) : kind === "pin" ? (
        <g>
          <path d="M10 59 40 45l36 8 31-15v46L76 98l-36-8-30 14Z" fill={paint(2)} />
          <path d="M40 45v45l36 8V53Z" fill={paint(11)} />
          <path d="M12 84 42 66l34 10 27-24" fill="none" stroke="white" strokeWidth="5" />
          <path d="M32 34a26 26 0 1 1 52 0q0 15-26 43Q32 50 32 34" fill={paint(4)} />
          <circle cx="58" cy="34" r="10" fill="#ffefd7" />
        </g>
      ) : (
        <g transform="rotate(-10 60 60)">
          <rect x="9" y="25" width="102" height="71" rx="12" fill={paint(kind === "refund" ? 10 : 11)} />
          <path d="M9 42h102v12H9Z" fill="#25367a" />
          <path d="M22 72h29m7 0h12M22 81h17" stroke="white" strokeWidth="4" />
          <circle cx="88" cy="80" r="24" fill={paint(0)} />
          <path d="M75 76h23l-6-6m8 15H77l6 6" fill="none" stroke="#804429" strokeWidth="3.5" />
        </g>
      )}
    </g>
  );
}
export function Product({ kind }: { kind: string }) {
  return (
    <svg aria-hidden className="product" viewBox="1 1 117 117">
      <Merchandise kind={kind} />
    </svg>
  );
}

export function Orbit({ items }: { items: string[] }) {
  return (
    <svg className="orbit" viewBox="0 0 410 212" aria-hidden>
      <defs>
        <linearGradient id="plinth">
          <stop stopColor="#3459cd" />
          <stop offset=".5" stopColor="#8db4ff" />
          <stop offset="1" stopColor="#3e61e2" />
        </linearGradient>
        <linearGradient id="top" x2=".9" y2="1">
          <stop stopColor="#374eac" />
          <stop offset="1" stopColor="#7194ff" />
        </linearGradient>
        <radialGradient id="shade">
          <stop stopColor="#172976" />
          <stop offset="1" stopColor="#182369" stopOpacity="0" />
        </radialGradient>
      </defs>
      <g fill="none" stroke="#8eafff" strokeWidth="1.2" strokeDasharray="4 5">
        <path d="m8 114 76-36 124 60L357 66h49M55 185l62-30 78 38L402 92M85 60l94-48 136 68" />
      </g>
      {[
        [39, 99],
        [117, 155],
        [330, 126],
        [351, 69],
        [121, 42],
        [273, 32],
        [377, 142],
        [54, 171],
      ].map(([x, y], i) => (
        <g key={x}>
          <circle cx={x} cy={y} r="6.5" fill="#80b1ff" opacity=".2" />
          <circle cx={x} cy={y} r="2.5" fill={i % 2 ? "#a4c6ff" : "#7cf6d0"} />
        </g>
      ))}
      {[
        [91, 94, 0.89, 0],
        [289, 92, 0.94, 2],
        [192, 153, 1.17, 1],
      ].map(([x, y, z, n]) => (
        <g key={x} transform={`translate(${x} ${y}) scale(${z})`}>
          <path fill="url(#plinth)" d="M-69 0 0 22 69 0v9q0 3-4 5L5 43q-5 2-10 0l-60-29q-4-2-4-5Z" />
          <path
            d="M-65-5-6-33q6-3 12 0L65-5q9 5 0 10L6 34q-6 3-12 0L-65 5q-9-5 0-10Z"
            fill="url(#top)"
            stroke="#9abfff"
            strokeWidth="1.25"
          />
          <ellipse rx="48" ry="16" fill="url(#shade)" />
          <g transform={n === 1 ? "translate(-63 -77) scale(1.05)" : "translate(-48 -80) scale(.84)"}>
            <Merchandise kind={items[n] || "parcel"} />
          </g>
          <path d="m26 28 17-8" stroke="#95ffe7" strokeWidth="2.6" strokeLinecap="round" />
        </g>
      ))}
    </svg>
  );
}
