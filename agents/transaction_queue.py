"""Language-independent dependencies and durable receipt reconciliation."""


class TransactionQueue:
    def active(self):
        return [x for x in self.tasks if x.state in ("open", "waiting", "blocked")]

    def reconcile(self, events, pending, invalidated):
        live = {p["op_id"] for p in pending}
        from mcp_tools.retail_store import RetailStore
        receipts = {(e["op_id"], e["event_type"]) for e in events if e.get("op_id")}
        retired = {i["op_id"]:i["category"] for i in invalidated}
        for task in self.tasks:
            if task.state != "waiting":
                continue
            if (task.operation, RetailStore.executed_event(task.action)) in receipts:
                task.state = "done"
            elif task.operation in retired:
                task.state = "withdrawn" if retired[task.operation] == "explicit_reject" else "revised"
            elif task.operation not in live:
                task.state = "stale"


def schedule(plan):
    """One active confirmation per session. Re-evaluate dependencies after every receipt."""
    candidates = [x for x in plan.active() if x.state != "waiting"]
    for task in candidates:
        task.state = "open"
    for task in candidates:
        siblings = {x.action for x in candidates if x.order == task.order and x is not task}
        if ("cancel" in siblings or (task.action == "cancel" and siblings)
                or (task.action in {"return","exchange"} and siblings & {"return","exchange"})):
            task.state = "blocked"
        if task.action == "modify_items" and siblings & {"modify_payment","modify_address"}:
            task.state = "blocked"
    rank = {"modify_address":0, "modify_payment":1, "modify_user_address":2, "modify_items":4}
    return sorted((x for x in candidates if x.state == "open"), key=lambda x:(rank.get(x.action,3), x.source))
