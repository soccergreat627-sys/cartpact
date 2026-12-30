import { useState } from "react";
import { Icon } from "./Art";
import { trials, type TrialTurn } from "./consentTrials";
import { Drawer, Source, repo } from "./Shared";
import { isPages } from "./api";

export function DeskItem({ chair }: { chair: boolean }) {
  return (
    <svg aria-hidden className="desk" viewBox="0 0 120 120">
      {chair ? (
        <g strokeLinecap="round" strokeLinejoin="round">
          <path fill="none" d="M56 67v26M29 99l27-6 29 8M54 93l-6 13" stroke="#202e57" strokeWidth="5" />
          {[29, 48, 85].map((x, i) => (
            <circle key={x} cx={x} cy={[103, 109, 105][i]} r="4" fill="#263453" />
          ))}
          <path d="m25 23 9 39 40 8-7-44q0-6-11-8l-23-5q-11-2-8 10" fill="#a32738" />
          <path d="m32 24 9 34 37 8-7-42q0-6-11-8l-20-5q-11-2-8 13" fill="#f45650" />
          <path d="m38 22 7 29 28 7-6-34Z" fill="#ff8580" />
          <path d="m29 59 33-5 33 13v8l-34 9-32-14Z" fill="#9d263c" />
          <path d="m29 59 33-8 33 13-34 9Z" fill="#ff6455" />
          <path fill="none" stroke="#303756" strokeWidth="4" d="M40 66 29 47l20 6M81 65l-4-20 15 5" />
        </g>
      ) : (
        <g transform="rotate(-12 60 70)">
          <path d="M84 62v9h11v-9c0-7 11-10 11-23a17 17 0 0 0-34 0c0 14 12 17 12 23" fill="#f3af20" />
          <ellipse cx="89" cy="38" rx="11" ry="12" fill="#ffe782" />
          <path d="M82 65h15m-14 5h13" stroke="#596485" strokeWidth="4" />
          <rect x="9" y="54" width="96" height="49" rx="6" fill="#263457" />
          <rect x="9" y="49" width="96" height="49" rx="6" fill="#6171a0" />
          {[0, 1, 2, 3].map((r) =>
            Array.from({ length: r === 3 ? 5 : 9 }, (_, n) => (
              <rect
                key={n}
                x={15 + n * 9.5 + (r === 3 && n >= 3 ? 38 : 0)}
                y={55 + r * 10}
                width={r === 3 && n === 2 ? 45 : 7.6}
                height="7.7"
                rx="1.6"
                fill={n === 0 && r === 0 ? "#fea976" : n % 8 === 0 ? "#90cfff" : "#ecf4ff"}
              />
            )),
          )}
        </g>
      )}
    </svg>
  );
}

const heading = ["一条消息，两笔取消请求", "第一笔已取消，第二笔还要确认", "第二笔的决定已记录"];
const money = (n: number) => "$" + n.toFixed(2);
const chairId = "#W8770097";
function line(turn: TrialTurn, n: number) {
  const item = turn.orders.find((o) => o.order === chairId);
  return n === 0
    ? "客户误下了两笔订单。系统只展示第一笔操作，数据库中的订单均未改动。"
    : n === 1
      ? "客户同意取消键盘和灯泡。办公椅有独立的操作编号。请替客户决定，要不要取消办公椅？"
      : item?.status === "cancelled"
        ? "客户单独同意取消办公椅。第二笔写入成功，第一笔没有重复执行。"
        : "客户临时改口，撤回办公椅的取消申请。第一笔保持已取消，办公椅仍待发货。";
}
export default function Consent({ live }: { live: () => void }) {
  const [branch, choose] = useState<"yes" | "no">("no"),
    [n, go] = useState(1),
    [more, show] = useState(false);
  const t = trials[branch][n],
    orderIds = ["#W5183325", chairId];
  const sum = (i: "yes" | "no") => trials[i][2].orders.reduce((a, b) => a + b.refund, 0);
  const decide = (d: "yes" | "no") => {
    choose(d);
    go(2);
  };
  return (
    <main className="shell">
      <div className="page-title">
        <div>
          <div className="eyebrow">V10 · 逐笔授权</div>
          <h1>确认一笔，会连带取消另一笔吗？</h1>
        </div>
        <button className="btn white" onClick={live}>
          <Icon name="live" />
          {isPages ? "在本地复现" : "自己发消息"}
        </button>
      </div>
      <div className="trial-layout">
        <section className="card scenario-board">
          <div className="between">
            <h2>两笔订单</h2>
            <span className="pill fresh">沙箱快照 · 第 {n + 1} 轮</span>
          </div>
          <div className="goods-grid">
            {orderIds.map((id, i) => {
              const o = t.orders.find((s) => s.order === id)!;
              const pending = o.status !== "cancelled";
              return (
                <article
                  key={id}
                  className={(n === 1 && i === 1 ? "accent " : "") + (pending ? "" : "complete")}
                >
                  <div className="item-visual">
                    <DeskItem chair={!!i} />
                    <span className={"pill " + (pending ? "hold" : "done")}>
                      {pending ? "待发货" : "已取消"}
                    </span>
                  </div>
                  <h3>{i ? "红色办公椅" : "机械键盘与灯泡"}</h3>
                  <code>{o.order}</code>
                  <div className="sum">
                    <small>订单金额</small>
                    <b>{i ? "$544.29" : "$316.60"}</b>
                  </div>
                  <div className="sum">
                    <small>退款记录</small>
                    <b>{money(o.refund)}</b>
                  </div>
                  <div className="op-code">{o.operation || "尚无操作编号"}</div>
                </article>
              );
            })}
          </div>
          <div className="between transaction">
            <span>
              本轮写入订单 <b>{t.writes.length}</b> 笔
            </span>
            <button className="textlink" onClick={() => show(true)}>
              查看原始对话与回执 <Icon name="arrow" />
            </button>
          </div>
        </section>
        <aside className="card branch">
          <div className="steps">
            {["提出请求", "逐笔确认", "核对结果"].map((s, i) => (
              <button
                className={i === n ? "on" : ""}
                disabled={i === 2 && n !== 2}
                key={s}
                onClick={() => go(i)}
              >
                <b>{i + 1}</b>
                {s}
              </button>
            ))}
          </div>
          <div aria-live="polite">
            <h2>{heading[n]}</h2>
            <p>{line(t, n)}</p>
          </div>
          {n === 0 ? (
            <button className="btn primary" onClick={() => go(1)}>
              确认取消第一笔
              <Icon name="arrow" />
            </button>
          ) : n === 1 ? (
            <div className="choices">
              <button className="btn primary" onClick={() => decide("no")}>
                改口，保留办公椅 <Icon name="fork" />
              </button>
              <button className="btn white" onClick={() => decide("yes")}>
                确认，也取消办公椅 <Icon name="check" />
              </button>
            </div>
          ) : (
            <>
              <div className="branch-totals">
                {(["no", "yes"] as const).map((v) => (
                  <button key={v} aria-pressed={branch === v} onClick={() => decide(v)}>
                    <small>{v === "no" ? "仅取消第一笔" : "两笔都取消"}</small>
                    <b>{money(sum(v))}</b>
                  </button>
                ))}
              </div>
              <button className="btn white" onClick={() => go(1)}>
                <Icon name="reset" />
                重新选择
              </button>
            </>
          )}
        </aside>
      </div>
      <div className="prose">
        <h3>为什么两笔交易不会一起提交？</h3>
        <p>
          第一轮只生成第一笔预览。第二轮的确认只授权这笔预览，随后生成的新预览有独立的操作编号。对比两条分支，差额恰好是一把椅子的价格。
        </p>
        <p>
          这里回放两次智谱 GLM
          的真实沙箱运行。前两轮客户输入一致，第三轮选择不同。切换分支会加载对应运行的记录，编号可能不同。页面只读，金额来自模拟交易记录。
        </p>
        <Source url={repo + "/blob/main/agents/v10_consent.py"}>查看授权校验</Source>
      </div>
      {more && (
        <Drawer title="会话记录与订单状态" close={() => show(false)}>
          {trials[branch].slice(0, n + 1).map((row) => (
            <section key={row.turn} className="trial-log">
              <div className="between">
                <h3>第 {row.turn} 轮</h3>
                <span className="pill">{row.modelCalls} 次模型调用</span>
              </div>
              <p className="quoted">{row.message}</p>
              <p className="conversation">{row.response}</p>
              {row.orders.map((o) => (
                <div key={o.order} className="op-code">
                  {o.order} · {o.status} · {money(o.refund)}
                  <br />
                  {o.operation} {o.actionStatus}
                </div>
              ))}
              <b>本轮写入　{row.writes.join("、") || "无"}</b>
            </section>
          ))}
        </Drawer>
      )}
    </main>
  );
}
