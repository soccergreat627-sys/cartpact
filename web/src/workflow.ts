import type { Story, StoryRun, StoryTurn } from "./stories";

// The group number is a 1-based starting turn in that run. No synthetic events
// are inserted when a single reply contains a commit and another preview.
type Group = readonly [number, string, string?];
interface Example {
  name: string;
  topic: string;
  request: string;
  current: Group[];
  baseline: Group[];
  start: number;
}
export const examples: Record<number, Example> = {
  30: {
    topic: "取消与退换",
    name: "三笔订单的售后处理",
    request: "顾客想取消充电宝订单、退回运动鞋，并把平板换成同款同规格的新机。",
    start: 6,
    current: [
      [1, "核对账户和订单", "核对订单"],
      [3, "取消充电宝订单", "取消订单"],
      [6, "调整平板方案", "改为退货"],
      [7, "办理运动鞋退货", "退运动鞋"],
      [10, "办理平板退货", "退平板"],
    ],
    baseline: [
      [1, "核对账户和需求", "核对需求"],
      [3, "询问平板替代方案", "询问方案"],
      [4, "反复确认退换要求", "确认退换"],
      [7, "转交人工处理", "转交人工"],
    ],
  },
  87: {
    topic: "地址修改",
    name: "同时修改多处地址",
    request: "顾客想修改三笔订单的收货地址，同时更新账户中的默认地址。",
    start: 5,
    current: [
      [1, "核对账户和范围", "核对范围"],
      [3, "收集地址信息", "询问地址"],
      [4, "逐笔修改订单地址", "修改订单"],
      [7, "更新默认地址", "默认地址"],
      [9, "结束对话"],
    ],
    baseline: [
      [1, "核对账户和范围", "核对范围"],
      [4, "展示订单 A 的新地址", "预览地址"],
      [5, "撤回修改"],
      [6, "反复核对地址", "核对地址"],
      [24, "达到轮次上限", "达到上限"],
    ],
  },
  86: {
    topic: "商品改款",
    name: "更换款式并更新地址",
    request: "顾客想更换订单中的商品款式，并更新账户的默认地址。",
    start: 7,
    current: [
      [1, "核对账户"],
      [2, "核对商品款式", "核对款式"],
      [5, "询问支付方式", "支付方式"],
      [6, "修改订单商品", "修改商品"],
      [8, "更新默认地址", "默认地址"],
    ],
    baseline: [
      [1, "核对账户"],
      [2, "核对款式与支付方式", "核对商品"],
      [4, "修改订单商品", "修改商品"],
      [6, "更新默认地址", "默认地址"],
      [8, "结束对话"],
    ],
  },
  95: {
    topic: "换货费用",
    name: "两笔换货与费用核对",
    request: "顾客需要办理两笔换货。除了核对订单变更，还要检查客服是否说明了当天应付的金额。",
    start: 6,
    current: [
      [1, "核对账户和范围", "核对范围"],
      [3, "核对支付方式", "核对支付"],
      [4, "处理订单 A", "订单 A"],
      [7, "处理订单 B", "订单 B"],
      [9, "结束对话"],
    ],
    baseline: [
      [1, "核对账户和范围", "核对范围"],
      [3, "核对支付方式", "核对支付"],
      [4, "处理订单 A", "订单 A"],
      [6, "处理订单 B", "订单 B"],
    ],
  },
};

export function steps(story: Story, run: StoryRun) {
  const example = examples[story.id];
  const groups = run === story.current ? example.current : example.baseline;
  return groups.map(([from, name, brief], i) => ({
    from,
    name,
    brief: brief ?? name,
    to: (groups[i + 1]?.[0] ?? run.turns.length + 1) - 1,
  }));
}

interface Status {
  label: string;
  note: string;
  tone?: "complete" | "active";
}
const labels: Record<string, Status> = {
  待核实: { label: "待核实", note: "先核对顾客身份" },
  待说明: { label: "待说明", note: "等待顾客说明要办理的事项" },
  待澄清: { label: "待澄清", note: "需要确认涉及哪些订单" },
  待处理: { label: "待处理", note: "等待处理前一笔请求" },
  未预览: { label: "未开始", note: "尚未向顾客展示操作方案" },
  待改选: { label: "待改选", note: "无法更换成同一规格，需另选方案", tone: "active" },
  改为退货: { label: "已改为退货", note: "需要单独询问平板的退款方式", tone: "active" },
  待退款方式: { label: "待选退款方式", note: "等待顾客选择退款账户", tone: "active" },
  待选款: { label: "待选款", note: "等待顾客选择新款式", tone: "active" },
  待核对: { label: "待核对", note: "需要核对商品和款式", tone: "active" },
  待支付方式: { label: "待选支付方式", note: "等待顾客补充支付信息", tone: "active" },
  已预览: { label: "待确认", note: "已展示方案，等待顾客确认这一笔", tone: "active" },
  待确认: { label: "待确认", note: "等待本笔操作的明确确认", tone: "active" },
  已撤回: { label: "已撤回", note: "已停止修改，保留原地址" },
  未提交: { label: "未提交", note: "未写入变更" },
};
export function rows(story: Story, run: StoryRun, t: StoryTurn) {
  const isNew = run === story.current;
  return story.goals.map((goal, i) => {
    const product =
      story.id === 30
        ? ["充电宝", "运动鞋", "平板"][i]
        : goal.key === "ACCOUNT"
          ? "账户"
          : "订单 " + goal.order;
    const revised = story.id === 30 && isNew && goal.key === "A" && t.turn >= 6;
    const request = story.id === 30 ? ["取消订单", "退货", revised ? "退货" : "换新"][i] : goal.title;
    const raw = t.states[i];
    const commit = run.turns.find((row) => row.turn <= t.turn && row.commits.includes(goal.key));
    function state(): Status {
      if (commit) {
        const at = "第 " + commit.turn + " 轮";
        if (story.id === 30) {
          if (goal.key === "C") return { label: "已取消", note: at + "经顾客确认后取消", tone: "complete" };
          return {
            label: "已申请退货",
            note: at + "提交申请，" + (goal.key === "B" ? "按原支付方式退款" : "退款方式为礼品卡"),
            tone: "complete",
          };
        }
        const note =
          story.id === 95
            ? "提交换货申请"
            : goal.key === "ACCOUNT"
              ? "更新账户默认地址"
              : story.id === 86
                ? "提交款式变更"
                : "更新订单收货地址";
        return { label: "已提交", note: at + note, tone: "complete" };
      }
      if (story.id === 30) {
        if (!isNew && t.route === "handoff") return { label: "已转交", note: "转交人工时尚未提交" };
        if (!isNew && t.route === "conflict" && goal.key === "A")
          return { label: "退换冲突", note: "退货和换货要求尚未解决", tone: "active" };
        if (isNew && raw === "待确认")
          return { label: "待再次确认", note: "系统要求再次确认，尚未写入", tone: "active" };
        if (isNew && goal.key === "A" && t.turn === 6)
          return { label: "已改为退货", note: "稍后单独确认平板的退款方式", tone: "active" };
        if (revised && (t.turn === 7 || t.turn === 8))
          return { label: "待处理", note: "等运动鞋办理完，再单独核对退款方式" };
        if (isNew && goal.key === "B" && t.turn === 5)
          return { label: "待处理", note: "退货请求已保留，尚未提交" };
      }
      if (story.id === 87 && !isNew && raw === "未提交")
        return { label: "未修改", note: t.turn === 24 ? "已到轮次上限，地址未变" : "没有写入新的地址" };
      return labels[raw] ?? { label: raw, note: "本轮未提交" };
    }
    return { product, request, key: goal.key, ...state() };
  });
}
