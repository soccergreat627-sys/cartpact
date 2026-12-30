import { useEffect, useRef, useState, type ReactNode } from "react";
import { Icon } from "./Art";

export const repo = "https://github.com/soccergreat627-sys/cartpact";
export const site = "https://soccergreat627-sys.github.io/cartpact/";
export const pad = (n: number) => String(n).padStart(2, "0");

export function Drawer({
  title,
  children,
  close,
}: {
  title: string;
  children: ReactNode;
  close: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const onClose = useRef(close);
  onClose.current = close;
  useEffect(() => {
    const dismiss = () => onClose.current();
    window.addEventListener("hashchange", dismiss);
    return () => window.removeEventListener("hashchange", dismiss);
  }, []);
  useEffect(() => {
    const d = ref.current!;
    d.showModal();
    document.dispatchEvent(new Event("cartpact:inspect"));
    return () => d.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={close}
      onClick={(e) => {
        if (e.target === ref.current) close();
      }}
    >
      <section className="drawer">
        <header>
          <h2>{title}</h2>
          <button className="square" aria-label="关闭详情" onClick={close}>
            <Icon name="close" size={20} />
          </button>
        </header>
        <div className="drawer-body">{children}</div>
      </section>
    </dialog>
  );
}

export function Source({ url, children }: { url: string; children: ReactNode }) {
  return (
    <a className="source" href={url} target="_blank" rel="noopener noreferrer">
      {children}
      <Icon name="out" size={15} />
    </a>
  );
}

export function JsonBlock({ data }: { data: unknown }) {
  const [copied, copy] = useState("");
  const text = typeof data === "string" ? data : JSON.stringify(data, null, 2);
  return (
    <div className="json">
      <button
        aria-label="复制内容"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(text);
            copy("已复制");
          } catch {
            copy("请手动选择文本");
          }
          setTimeout(() => copy(""), 2000);
        }}
      >
        {copied || <Icon name="copy" size={14} />}
      </button>
      <pre>{text}</pre>
    </div>
  );
}

export function Player({
  index,
  count,
  go,
  enabled = true,
  children,
}: {
  index: number;
  count: number;
  go: (n: number) => void;
  enabled?: boolean;
  children?: ReactNode;
}) {
  const [playing, play] = useState(false),
    [speed, setSpeed] = useState(1);
  const done = index >= count - 1;
  useEffect(() => {
    if (!playing || !enabled || done) {
      play(false);
      return;
    }
    const pause = () => play(false);
    const id = window.setTimeout(
      () => (document.querySelector("dialog[open]") ? pause() : go(index + 1)),
      3000 / speed,
    );
    document.addEventListener("cartpact:inspect", pause);
    return () => {
      window.clearTimeout(id);
      document.removeEventListener("cartpact:inspect", pause);
    };
  }, [index, count, playing, speed, enabled, done, go]);
  function step(to: number) {
    play(false);
    go(to);
  }
  return (
    <div className="player">
      <div className="control">
        <button
          className="square"
          title="上一轮"
          aria-label="上一轮"
          disabled={!index}
          onClick={() => step(index - 1)}
        >
          <Icon name="prev" />
        </button>
        <button
          className="play"
          aria-label={playing ? "暂停" : done ? "重新播放" : "播放"}
          title={playing ? "暂停" : done ? "重新播放" : "播放"}
          onClick={() => {
            if (done) go(0);
            play(done || !playing);
          }}
        >
          <Icon name={done ? "reset" : playing ? "pause" : "play"} />
        </button>
        <button
          className="square"
          title="下一轮"
          aria-label="下一轮"
          disabled={done}
          onClick={() => step(index + 1)}
        >
          <Icon name="next" />
        </button>
      </div>
      <span className="position">
        <b>{pad(index + 1)}</b> / {pad(count)} 轮
      </span>
      {children}
      <button
        className="speed"
        aria-label="切换播放速度"
        onClick={() => setSpeed(speed === 2 ? 0.5 : speed === 1 ? 2 : 1)}
      >
        {speed}×
      </button>
    </div>
  );
}
