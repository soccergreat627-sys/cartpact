import { useState } from "react";
import { trials, type TrialTurn } from "./consentTrials";
import { Drawer, repo } from "./Shared";
import { isPages } from "./api";
import "./consent.css";

type Branch = keyof typeof trials;
type Order = TrialTurn["orders"][number];

const products: Record<string, { name: string; price: number }> = {
  "#W5183325": { name: "机械键盘与灯泡", price: 316.6 },
  "#W8770097": { name: "红色办公椅", price: 544.29 },
};
const stages = ["提出请求", "确认第一笔", "核对结果"];
const money = (n: number) => "$" + n.toFixed(2);
const total = (turn: TrialTurn) => money(turn.orders.reduce((sum, item) => sum + item.refund, 0));

function status(order: Order) {
  if (order.status === "cancelled") return "已取消";
  if (order.actionStatus === "displayed") return "取消待确认";
  if (order.actionStatus === "cancelled") return "已撤回，待发货";
  return "待发货";
}

function Orders({ turn, previous }: { turn: TrialTurn; previous?: TrialTurn }) {
  return (
    <table className="consent-orders" aria-label={`第 ${turn.turn} 轮订单变化`}>
      <thead>
        <tr>
          <th scope="col">商品与订单号</th>
          <th scope="col">订单金额</th>
          <th scope="col">{previous ? "上轮状态" : "初始状态"}</th>
          <th scope="col">本轮状态</th>
          <th scope="col">累计退款记录</th>
        </tr>
      </thead>
      <tbody>
        {turn.orders.map((item) => {
          const product = products[item.order];
          const before = previous?.orders.find((o) => o.order === item.order);
          const submitted = item.status === "cancelled";
          const waiting = item.actionStatus === "displayed";
          return (
            <tr key={item.order}>
              <th scope="row">
                {product.name}
                <code>{item.order}</code>
              </th>
              <td className="consent-price">{money(product.price)}</td>
              <td className="consent-before">{before ? status(before) : "待发货"}</td>
              <td className="consent-now">
                <span aria-hidden="true">→</span>
                <strong className={submitted ? "consent-written" : waiting ? "consent-waiting" : ""}>
                  {status(item)}
                </strong>
              </td>
              <td className="consent-refund">
                <span>累计退款记录</span>
                {money(item.refund)}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function Transcript({ turns, close }: { turns: TrialTurn[]; close: () => void }) {
  return (
    <Drawer title="原始对话与回执" close={close}>
      {turns.map((turn) => (
        <section className="consent-log" key={turn.turn}>
          <div className="between">
            <h3>第 {turn.turn} 轮</h3>
            <span className="hint">模型调用 {turn.modelCalls} 次</span>
          </div>
          <b>客户</b>
          <p lang="en">{turn.message}</p>
          <b>客服</b>
          <p lang="en">{turn.response}</p>
          <b>本轮写入订单　{turn.writes.join("、") || "无"}</b>
          {turn.orders.map((item) => (
            <div key={item.order} className="consent-record">
              <code>{item.order}</code>　{item.status}　累计退款记录 {money(item.refund)}
              <br />
              {item.operation ? <code>{item.operation}　{item.actionStatus}</code> : "尚未生成操作编号"}
            </div>
          ))}
        </section>
      ))}
    </Drawer>
  );
}

export default function Consent({ live }: { live: () => void }) {
  const [branch, setBranch] = useState<Branch>("no");
  const [index, go] = useState(1);
  const [more, show] = useState(false);
  const turns = trials[branch];
  const turn = turns[index];
  const alternative = branch === "yes" ? "no" : "yes";
  const title = [
    "客户想取消两笔订单",
    "第一笔已取消，办公椅也要取消吗？",
    branch === "yes" ? "两笔订单都已取消" : "已撤回第二笔申请，办公椅仍待发货",
  ][index];
  const detail = [
    "先确认机械键盘与灯泡的取消申请。两笔订单目前都在等待发货。",
    "第一笔的确认只对键盘和灯泡生效。请单独决定是否取消办公椅。",
    branch === "yes" ? "本轮只取消了办公椅，第一笔没有重复提交。" : "本轮没有修改订单，第一笔仍为已取消。",
  ][index];

  function decide(next: Branch) {
    setBranch(next);
    go(2);
  }

  return (
    <main className="shell consent-page">
      <div className="page-title">
        <div>
          <h1>确认与撤回</h1>
          <p>模拟订单演示。选择只会切换沙箱回放，不会取消真实订单或触发退款。</p>
        </div>
        <button className="btn white" onClick={live}>
          {isPages ? "在本地复现" : "自己发消息"}
        </button>
      </div>

      <section className="card consent-panel" aria-label="逐笔确认">
        <div className="consent-stages" role="group" aria-label="切换轮次">
          {stages.map((stage, i) => (
            <button
              key={stage}
              aria-current={i === index ? "step" : undefined}
              disabled={i === 2 && index !== 2}
              onClick={() => go(i)}
            >
              {i + 1}. {stage}
            </button>
          ))}
        </div>
        <div className="consent-body">
          <div aria-live="polite" aria-atomic="true">
            <h2>{title}</h2>
            <p>{detail}</p>
          </div>
          <Orders turn={turn} previous={turns[index - 1]} />
          <div className="consent-decision">
            <div className="consent-totals">
              <span>本轮写入 <b>{turn.writes.length} 笔</b></span>
              <span>累计退款记录 <b>{total(turn)}</b></span>
            </div>
            <div className="consent-buttons">
              {index === 0 ? (
                <button className="btn primary" onClick={() => go(1)}>确认取消第一笔</button>
              ) : index === 1 ? (
                <>
                  <button className="btn primary" onClick={() => decide("yes")}>确认取消办公椅</button>
                  <button className="btn white" onClick={() => decide("no")}>撤回申请，保留办公椅</button>
                </>
              ) : (
                <>
                  <button className="btn primary" onClick={() => decide(alternative)}>
                    {branch === "yes" ? "查看撤回结果" : "查看确认结果"} · {total(trials[alternative][2])}
                  </button>
                  <button className="btn white" onClick={() => go(1)}>重新选择</button>
                </>
              )}
            </div>
          </div>
        </div>
      </section>

      <div className="consent-notes">
        <p className="hint">
          两次 V10 沙箱运行使用智谱 GLM。前两轮客户输入相同，第三轮的选择不同。操作编号随运行变化，退款记录不代表到账。
        </p>
        <div>
          <button className="textlink" onClick={() => show(true)}>查看原始对话与回执</button>
          <a href={repo + "/blob/main/agents/v10_consent.py"} target="_blank" rel="noreferrer">授权校验源码</a>
        </div>
      </div>
      {more && <Transcript turns={turns.slice(0, index + 1)} close={() => show(false)} />}
    </main>
  );
}
