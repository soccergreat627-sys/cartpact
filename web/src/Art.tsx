const glyphs = {
  next: "m9 5 7 7-7 7",
  prev: "m15 5-7 7 7 7",
  out: "M6 18 18 6M7 6h11v11",
  close: "m6 6 12 12M6 18 18 6",
  copy: "M8 8h12v13H8zm8-4V3H4v13h1",
  play: "M6 4v16l14-8Z",
  pause: "M6 5h3v14H6zm9 0h3v14h-3z",
  reset: "M3 5v6h6M3 11a9 9 0 1 1 2 7",
  send: "M12 20V4m-7 7 7-7 7 7",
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
      strokeWidth={1.85}
      aria-hidden
    >
      <path d={glyphs[name]} />
    </svg>
  );
}
