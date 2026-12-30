import type { State } from "./model";

export interface EvidenceTask {
  id: string;
  kind: string;
  label: string;
  orderId: string;
  opId: string;
  status: string;
  statusLabel: string;
  detail: string;
}

export interface AuditStep {
  id: string;
  label: string;
  detail: string;
  tone: "neutral" | "ok" | "pending" | "error";
}

export interface Evidence {
  phase: "idle" | "running" | "pending" | "written" | "cancelled" | "review" | "error";
  title: string;
  detail: string;
  customer: string;
  orderId: string;
  opId: string;
  approval: string;
  approved: boolean | null;
  tasks: EvidenceTask[];
  pending: EvidenceTask[];
  writes: EvidenceTask[];
  audit: AuditStep[];
}

type Lang = "zh" | "en";
type Pair = [zh: string, en: string];
type Row = Record<string, unknown>;
const actions: Record<string, Pair> = {
  cancel: ["取消订单", "Cancel order"],
  return: ["申请退货", "Request a return"],
  exchange: ["申请换货", "Request an exchange"],
  modify_user_address: ["修改默认地址", "Update default address"],
  modify_address: ["修改收货地址", "Change shipping address"],
  modify_payment: ["更换支付方式", "Change payment method"],
  modify_items: ["修改订单商品", "Change order items"],
};
const results: Record<string, Pair> = {
  cancel: ["订单已取消", "Order cancelled"],
  return: ["退货申请已提交", "Return requested"],
  exchange: ["换货申请已提交", "Exchange requested"],
  modify_user_address: ["默认地址已更新", "Default address updated"],
  modify_address: ["收货地址已更新", "Shipping address updated"],
  modify_payment: ["支付方式已更换", "Payment method changed"],
  modify_items: ["订单商品已修改", "Order items changed"],
};
const statuses: Record<string, Pair> = {
  open: ["待处理", "Open"],
  waiting: ["待确认", "Awaiting confirmation"],
  prepared: ["已生成预览", "Prepared"],
  done: ["已处理", "Handled"],
  blocked: ["暂无法办理", "Blocked"],
  revised: ["已修订", "Revised"],
  withdrawn: ["已撤回", "Withdrawn"],
  stale: ["已失效", "Expired"],
  stopped: ["已停止", "Stopped"],
  dropped: ["已移除", "Dropped"],
};
const orderStatuses: Record<string, Pair> = {
  pending: ["待发货", "Pending"],
  delivered: ["已送达", "Delivered"],
  cancelled: ["已取消", "Cancelled"],
  "return requested": ["已申请退货", "Return requested"],
  "exchange requested": ["已申请换货", "Exchange requested"],
};

const row = (v: unknown): Row => (v && typeof v === "object" && !Array.isArray(v) ? (v as Row) : {});
const text = (v: unknown) => (typeof v === "string" ? v.trim() : "");
const list = (v: unknown): Row[] => (Array.isArray(v) ? v.map(row) : []);
const join = (...parts: string[]) => parts.filter(Boolean).join(" · ");
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
// Match evaluation.harness.session.is_write_event. Approvals and tool calls alone are not writes.
const isWrite = (event: Row) =>
  event.event_type === "return_requested" || text(event.event_type).endsWith("_executed");

/** Reconstruct the selected turn only. Both the plan and the event tables are cumulative. */
export function evidence(state: State, n: number, lang: Lang): Evidence {
  const t = (zh: string, en: string) => (lang === "zh" ? zh : en);
  const lookup = (labels: Record<string, Pair>, key: string) =>
    Object.hasOwn(labels, key) ? t(...labels[key]) : key;
  const turn = state.turns.find((item) => item.n === n);
  const previous = state.snapshots[n - 1];
  const snap = state.snapshots[n] ?? (turn && state.turns.at(-1)?.n === n ? state.snapshot : null);
  const tables = snap?.state ?? {};
  const owner = snap?.bound_user ?? "";
  const name = row(snap?.business?.users?.[owner]?.name);
  const customer = [text(name.first_name), text(name.last_name)].filter(Boolean).join(" ") || owner;
  const plan = row(tables.request_plan?.plan?.payload);
  const agenda = plan.v10 ?? plan.v9 ?? plan.v8 ?? plan.v7;
  const goals = list(row(agenda).tasks ?? plan.goals);
  const operations = Object.values(tables.pending_actions ?? {}).map(row);
  const displayed = operations.filter((op) => op.status === "displayed");
  const decisions = Object.values(tables.confirmation_decisions ?? {})
    .map(row)
    .filter((d) => Number(d.turn) === n);
  const added = new Set(
    turn?.changes
      .filter((c) => c.group === "state" && c.table === "retail_events" && c.op === "added")
      .map((c) => c.key),
  );
  const history = Object.entries(tables.retail_events ?? {});
  const writtenIds = new Set(
    history.filter(([, event]) => isWrite(event)).map(([, event]) => text(event.op_id)),
  );
  const events = history
    .filter(([key]) => added.has(key) || (previous && !previous.state.retail_events?.[key]))
    .map(([, event]) => row(event))
    .sort((a, b) => Number(a.event_id) - Number(b.event_id));

  function describe(kind: string, orderId: string, op: Row): string {
    const args = row(op.args);
    const preview = row(op.preview);
    if (kind === "modify_address" || kind === "modify_user_address") {
      return [args.address1, args.address2, args.city, args.state, args.zip]
        .map(text)
        .filter(Boolean)
        .join(", ");
    }
    const items = list(snap?.business?.orders?.[orderId]?.items);
    const ids = Array.isArray(args.item_ids) ? args.item_ids : [];
    const products = Array.isArray(preview.product_names)
      ? preview.product_names.map(text)
      : items
          .filter((item) => kind === "cancel" || ids.includes(item.item_id))
          .map((item) => text(item.name));
    const refund = typeof op.amount_cents === "number" ? op.amount_cents / 100 : preview.refund_amount;
    let amount = "";
    if (typeof refund === "number" && (kind === "cancel" || kind === "return")) {
      amount = t("预计退款 ", "Estimated refund ") + usd.format(refund);
    } else if (typeof preview.price_difference === "number") {
      const diff = preview.price_difference;
      amount =
        diff === 0
          ? t("无差价", "No price difference")
          : (diff > 0 ? t("需补 ", "Additional ") : t("预计退差价 ", "Estimated credit ")) +
            usd.format(Math.abs(diff));
    }
    return join(products.filter(Boolean).join(t("、", ", ")), amount);
  }

  function task(item: Row, index: number): EvidenceTask {
    const kind = text(item.action || item.kind);
    const orderId = text(item.order || item.order_id);
    const rawStatus = text(item.state || item.status) || "open";
    const status =
      rawStatus === "awaiting_confirmation" || rawStatus === "displayed" ? "waiting" : rawStatus;
    let opId = text(item.operation || item.op_id || item.done_op_id || item.pending_op_id);
    // Earlier recordings omit the operation reference on goals. Never guess between multiple previews.
    if (!opId && status === "waiting") {
      const matches = displayed.filter((op) => op.kind === kind && text(op.order_id) === orderId);
      if (matches.length === 1) opId = text(matches[0].op_id);
    }
    const op = row(tables.pending_actions?.[opId]);
    const id = text(item.key || item.id) || opId || String(index);
    const detail = describe(kind, orderId, op) || (lang === "en" ? text(item.summary) : "");
    return {
      id,
      kind,
      orderId,
      opId,
      status,
      detail,
      label: lookup(actions, kind),
      statusLabel:
        status === "done" && opId && writtenIds.has(opId)
          ? lookup(results, kind)
          : lookup(statuses, status),
    };
  }

  const tasks = goals.map(task);
  const pending = displayed.map(task);
  const writes = events.filter(isWrite).map((event, i) => {
    const kind =
      text(row(event.payload).kind) || text(event.event_type).replace(/_(executed|requested)$/, "");
    return task({ ...event, kind, status: "done" }, i);
  });

  const cancelled = events.filter((event) => text(event.event_type).endsWith("_cancelled"));
  const audit: AuditStep[] = [];
  function step(label: string, detail: string, tone: AuditStep["tone"]) {
    audit.push({ id: `${n}-${audit.length}`, label, detail, tone });
  }
  if (events.some((e) => e.event_type === "identity_bound")) {
    step(t("已核验客户身份", "Customer identified"), customer, "ok");
  }
  const readOrders = new Map<string, string>();
  for (const node of Object.values(turn?.nodes ?? {})) {
    if (node.kind !== "guard") continue;
    for (const fact of list(node.start?.record?.facts)) {
      if (fact.kind === "order_read" && text(fact.order_id)) {
        readOrders.set(text(fact.order_id), lookup(orderStatuses, text(fact.status)));
      }
    }
  }
  for (const [order, status] of readOrders) {
    if (writes.some((item) => item.orderId === order)) continue; // Guard facts can reflect the post-write state.
    step(t("已查询订单", "Order checked"), join(order, status), "neutral");
  }
  const isApproved = (d: Row) => d.approved === true || d.approved === 1;
  const decisionLabel = (d: Row) =>
    isApproved(d)
      ? t("客户已确认", "Customer confirmed")
      : d.category === "explicit_reject"
        ? t("客户已拒绝", "Customer declined")
        : d.category === "param_change"
          ? t("客户要求修改", "Change requested")
          : t("未获确认", "Not confirmed");
  for (const d of decisions) {
    step(decisionLabel(d), text(d.op_id), isApproved(d) ? "ok" : "pending");
  }
  for (const event of events) {
    const type = text(event.event_type);
    const opId = text(event.op_id);
    const op = row(tables.pending_actions?.[opId]);
    const label = lookup(actions, text(op.kind));
    const write = writes.find((item) => item.opId === opId);
    if (type.endsWith("_prepared")) {
      step(t("已生成操作预览", "Preview prepared"), join(label, text(event.order_id)), "neutral");
    } else if (type.endsWith("_displayed")) {
      step(t("已向客户展示预览", "Preview shown to customer"), opId, "pending");
    } else if (type.endsWith("_cancelled")) {
      step(t("原预览已作废", "Preview withdrawn"), join(label, opId), "neutral");
    } else if (type === "handoff_requested") {
      step(t("已申请转人工", "Handoff requested"), "", "neutral");
    } else if (write && isWrite(event)) {
      step(write.statusLabel, join(write.orderId, write.opId), "ok");
    }
  }
  for (const change of turn?.changes ?? []) {
    if (change.group !== "business" || change.table !== "orders") continue;
    const status = change.fields?.find((field) => field.path === "status");
    if (status && text(status.before) && text(status.after) && status.before !== status.after) {
      step(
        t("订单状态变更", "Order status updated"),
        join(
          change.key,
          lookup(orderStatuses, status.before) + " → " + lookup(orderStatuses, status.after),
        ),
        "ok",
      );
    }
  }
  if (turn?.error) step(t("本轮出错", "Turn failed"), turn.error, "error");

  const active = tasks.filter((item) => ["open", "waiting", "blocked", "prepared"].includes(item.status));
  const primary = writes[0] ?? pending[0] ?? (cancelled.length ? task(cancelled[0], 0) : active[0]);
  const opId = primary?.opId || text(decisions[0]?.op_id);
  const orderId = primary?.orderId ?? [...readOrders.keys()][0] ?? "";
  const decision = decisions.find((d) => d.op_id === opId);
  const approved = decision ? isApproved(decision) : null;
  const approval = decision
    ? decisionLabel(decision)
    : pending.some((item) => item.opId === opId)
      ? t("等待客户确认", "Awaiting confirmation")
      : "";
  let phase: Evidence["phase"] = "review";
  let title = t("本轮无交易写入", "No transaction recorded");
  let detail = active.map((item) => join(item.label, item.orderId)).join(t("、", ", "));
  if (!turn) {
    phase = "idle";
    title = t("等待消息", "Waiting for a message");
  } else if (turn.error) {
    phase = "error";
    title = t("本轮出错", "Turn failed");
    detail = turn.error;
  } else if (turn.running) {
    phase = "running";
    title = t("正在处理", "Processing");
  } else if (writes.length) {
    phase = "written";
    title =
      writes.length === 1
        ? writes[0].statusLabel
        : t(`已记录 ${writes.length} 项操作`, `${writes.length} actions recorded`);
    detail = pending.length
      ? t(`另有 ${pending.length} 项待确认`, `${pending.length} still awaiting confirmation`)
      : join(writes[0].orderId, writes[0].detail);
  } else if (pending.length) {
    phase = "pending";
    title = t("等待客户确认", "Awaiting confirmation");
    detail = join(pending[0].label, pending[0].orderId, pending[0].detail);
  } else if (cancelled.length) {
    phase = "cancelled";
    title = t("原预览已作废", "Preview withdrawn");
    detail = t("本轮未执行该操作", "This action was not executed");
  }
  return {
    phase,
    title,
    detail,
    customer,
    orderId,
    opId,
    approval,
    approved,
    tasks,
    pending,
    writes,
    audit,
  };
}
