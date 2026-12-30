"""Read-only answers for specific questions displaced by a controlled write receipt.

Recognize explicit current questions and tightly scoped identity/confirmation follow-ups. Never use the draft as
evidence, infer consent, re-run a write, or send an account dump to a model.
"""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import re
import sqlite3
import time

from mcp_tools.retail_store import RetailStoreError
from agents.retail_response_guard import cancellation_policy

_FIELDS = {
    "pending": "user.orders + order.status",
    "tracking": "order.status + order.fulfillments.tracking_id",
    "product_total": "user.orders + order.items + order.payment_history",
    "refund_total": "session.events + order.payment_history + order.return_items + order.items",
    "refund_timing": "cancellation policy + confirmed or proposed cancellation",
    "alternative": "order.items + product.variants",
}
_ORDER_STATES = {"pending", "pending (item modified)", "delivered", "processed",
                 "cancelled", "return requested", "exchange requested"}


def _require(ok):
    if not ok:
        raise ValueError("incomplete or ambiguous evidence")


def _cents(price):
    value = Decimal(str(price)) * 100
    _require(value.is_finite() and 0 <= value <= 10**12 and value == int(value))
    return int(value)


def _usd(cents):
    return "$" + format(Decimal(cents) / 100, ",.2f")


def _questions(message):
    """A match only selects a read operation. Its parameters are checked against the account."""
    for clause in re.split(r"[.!?。！？\n]", message.casefold().replace("’", "'")):
        if re.search(r"\b(?:don't|not|ignore|except|instead|never|exclude)\b|不要|不用|除了", clause):
            continue
        if re.search(r"\btracking (?:numbers?|ids?|codes?)\b|快递单号|物流单号|运单号", clause):
            ids = re.findall(r"\bw\d+\b", clause)
            cancelled = bool(re.search(r"\bcancell?ed\b|已取消", clause))
            if len(ids) == 1 or (not ids and cancelled):
                yield "tracking", ("#" + ids[0].upper() if ids else "", cancelled)
        if re.search(r"\b(?:any |are there |how many )(?:others? |more )?(?:orders? )?"
                     r"(?:still )?pending(?: orders?)?(?: left(?: to cancel)?)?\s*$"
                     r"|还有(?:其他|别的)?待处理(?:的)?订单", clause):
            yield "pending", None
        total = re.search(
            r"\b(?:spend|spent|paid) (?:in total )?on ([\w -]{2,60}?) (?:across|in|over) "
            r"all (?:of )?(?:my )?(?:past |previous )?orders\s*$"
            r"|\btotal (?:cost|price) of all (?:the )?([\w -]{2,60}?) (?:i bought|i purchased)"
            r"(?: in (?:my )?(?:previous|past) orders)?(?:,? please)?\s*$"
            r"|(?:所有|全部)(?:历史)?订单(?:里|中)的?([\w -]{2,60}?)(?:一共多少钱|总价是多少)\s*$", clause)
        if total:
            yield "product_total", next(v for v in total.groups() if v).strip()
        if re.search(r"\bhow much (?:am i getting|i'll get|will i get) back (?:in total|altogether)\s*$"
                     r"|\b(?:total|combined) refund (?:for |from )?(?:all )?(?:the )?cancellations and returns\s*$"
                     r"|(?:取消和退货|本次|这些订单)(?:总共|一共)(?:能|会)?退多少钱", clause):
            yield "refund_total", None
        if (re.search(r"\b(?:when (?:will|would|can)|how long (?:will|would|does))\b.{0,55}\brefund\b"
                      r"|\brefund (?:timing|timeframe)\b|退款(?:需要多久|什么时候|何时|多久)", clause)
                and not re.search(r"\b(?:return|exchange)s?\b|退货|换货", clause)):
            yield "refund_timing", None
        alternative = re.search(
            r"\b(?:swap|exchange) my ([\w -]{2,60}?) for the cheapest (?:pair|one|variant) "
            r"(?:in|with|of) the (?:exact )?same size and material"
            r"(?:,? (?:but )?only if i(?:'d| would) get money back)?\s*$", clause)
        if alternative:
            yield "alternative", alternative[1]


def _forms(name):
    return {name, name + ("es" if name.endswith(("s", "x", "sh", "ch")) else "s")}


class _Account:
    """One bounded, owner-checked read set. Discard it if another write intervenes."""
    def __init__(self, store, session, owner, audit):
        self.store, self.session, self.owner, self.audit = store, session, owner, audit
        self.orders = {}
        self.revision = self.version()
        audit["profile_reads"] += 1
        profile = store.get_user_details(*session)
        _require(profile["success"] is True and profile["user"]["user_id"] == owner)
        ids = profile["user"]["orders"]
        _require(isinstance(ids, list) and all(re.fullmatch(r"#W\d+", oid) for oid in ids))
        _require(0 < len(ids) == len(set(ids)))
        self.ids = ids

    def version(self):
        self.audit["revision_reads"] += 1
        scope, revision = self.store.read_scope(*self.session, "get_user_details", {})
        _require(scope == (*self.session, self.owner))
        return revision["user"]

    def order(self, oid):
        _require(oid in self.ids)
        if oid not in self.orders:
            self.audit["order_reads"] += 1
            result = self.store.get_order_details(*self.session, oid)
            _require(result["success"] is True)
            order = result["order"]
            _require(order["user_id"] == self.owner and order["order_id"] == oid)
            _require(order["status"] in _ORDER_STATES)
            self.orders[oid] = order
        return self.orders[oid]

    def all(self):
        _require(len(self.ids) <= 24)
        return [self.order(i) for i in self.ids]


def _tracking(account, target, en):
    oid, cancelled = target
    rows = [account.order(oid)] if oid else account.all()
    if cancelled:
        rows = [o for o in rows if o["status"] == "cancelled"]
    _require(len(rows) == 1)
    row = rows[0]
    numbers = []
    for shipment in row["fulfillments"]:
        values = shipment["tracking_id"]
        _require(isinstance(values, list) and values)
        for value in values:
            _require(re.fullmatch(r"[A-Za-z0-9-]{3,64}", value))
            if value not in numbers:
                numbers.append(value)
    _require(0 < len(numbers) <= 10)
    label = ", ".join(numbers)
    oid = row["order_id"]
    return (f"Tracking number(s) recorded for {oid}: {label}. This does not confirm the order is in transit."
            if en else f"{oid} 的历史运单号为 {label}。该记录不能证明订单正在配送。")


def _product_total(account, product, en):
    # The retail schema represents quantity as repeated order lines, including identical item IDs.
    rows = [(o, i) for o in account.all() for i in o["items"]]
    _require(all(i["name"] and i["product_id"] and i["item_id"] for _, i in rows))
    matches = [(o, i) for o, i in rows if product in _forms(i["name"].casefold())]
    _require(len({i["product_id"] for _, i in matches}) == 1)
    name = matches[0][1]["name"]
    _require(re.fullmatch(r"[\w -]{1,64}", name))
    # A cancellation, return, exchange or changed item prevents a confident spend claim.
    _require(all(o["status"] in ("delivered", "pending", "processed") and i.get("quantity", 1) == 1
                 and o["payment_history"] and all(p["transaction_type"] == "payment"
                                                   for p in o["payment_history"]) for o, i in matches))
    amount = _usd(sum(_cents(i["price"]) for _, i in matches))
    return (f"Across all your orders, {name} × {len(matches)} totaled {amount} at the recorded order prices."
            if en else f"按全部订单的成交价计算，{name} 共 {len(matches)} 件，合计 {amount}。")


def _refund_total(account, events, en):
    amounts = {}
    seen = set()
    for event in events:
        kind = event["event_type"]
        if kind not in {"cancel_executed", "return_requested"}:
            continue
        oid = event["order_id"]
        _require(oid not in amounts and len(amounts) < 24 and event["op_id"] and event["op_id"] not in seen)
        seen.add(event["op_id"])
        row = account.order(oid)
        if kind == "cancel_executed":
            _require(row["status"] == "cancelled")
            payments = row["payment_history"]
            _require(Counter(p["transaction_type"] for p in payments) == {"payment": 1, "refund": 1})
            amount = sum(_cents(i["price"]) for i in row["items"])
            _require(all(_cents(p["amount"]) == amount for p in payments))
        else:
            details = event["payload"]
            items = Counter(details["item_ids"])
            _require(row["status"] == "return requested" and items == Counter(row["return_items"]))
            _require(row["return_payment_method_id"] == details["payment_method_id"])
            _require(not (items - Counter(i["item_id"] for i in row["items"])))
            prices = {i["item_id"]: _cents(i["price"]) for i in row["items"]}
            _require(all(_cents(i["price"]) == prices[i["item_id"]] for i in row["items"]))
            amount = sum(prices[i] * n for i, n in items.items())
            _require(amount == details["amount_cents"])
        amounts[oid] = amount
    _require(amounts)
    total = _usd(sum(amounts.values()))
    return (f"Estimated refund for the {len(amounts)} cancellations and return requests submitted in this chat: "
            f"{total} at order prices. Receipt is unverified." if en else
            f"本次会话已提交的取消订单和退货申请共 {len(amounts)} 笔，按订单成交价预计合计退款 {total}，到账尚未核实。")


def _alternative(account, product, en):
    matches = [(o, i) for o in account.all() for i in o["items"]
               if product in _forms(i["name"].casefold()) or i["name"].casefold().endswith(" " + product)]
    _require(len(matches) == 1 and matches[0][0]["status"] == "delivered")
    item = matches[0][1]
    account.audit["catalog_reads"] += 1
    result = account.store.get_product_details(*account.session, item["product_id"])
    _require(result["success"] is True)
    detail = result["product"]
    _require(detail["product_id"] == item["product_id"] and detail["name"] == item["name"])
    _require(re.fullmatch(r"[\w -]{1,64}", item["name"]))
    variants = detail["variants"]
    _require(variants[item["item_id"]]["options"] == item["options"])
    keys = ("size", "material")
    _require(all(item["options"][k] for k in keys))
    available = []
    for vid, v in variants.items():
        _require(v["item_id"] == vid and isinstance(v["available"], bool))
        if vid != item["item_id"] and v["available"] and all(v["options"][k] == item["options"][k] for k in keys):
            available.append(_cents(v["price"]))
    price = _cents(item["price"])
    if not available or min(available) >= price:
        return (f'{item["name"]}: no cheaper available alternative has the same size and material (paid {_usd(price)}).'
                if en else f'{item["name"]} 的成交价为 {_usd(price)}，没有同尺码、同材质且更便宜的可售替代款。')
    return (f'{item["name"]}: the cheapest available alternative of the same size and material is '
            f'{_usd(min(available))}, a difference of {_usd(price - min(available))}.'
            if en else f'{item["name"]} 同尺码、同材质的可售替代款最低价为 {_usd(min(available))}，差额 {_usd(price - min(available))}。')


def _answer(account, kind, target, events, en):
    if kind == "pending":
        count = sum(o["status"] in ("pending", "pending (item modified)") for o in account.all())
        return f"Orders still pending on your account: {count}." if en else f"您账户中仍待处理的订单有 {count} 笔。"
    if kind == "tracking":
        return _tracking(account, target, en)
    if kind == "product_total":
        return _product_total(account, target, en)
    if kind == "refund_total":
        return _refund_total(account, events, en)
    if kind == "refund_timing":
        return cancellation_policy(en)
    if kind == "alternative":
        return _alternative(account, target, en)
    raise ValueError("unknown scope")


_READ_ERRORS = (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError,
                RetailStoreError, sqlite3.Error)


_ATTRIBUTES = {
    "material": r"\b(?:materials?|fabrics?|made (?:of|from))\b",
    "size": r"\bsizes?\b",
    "color": r"\bcolou?rs?\b",
}
_OTHER_REQUEST = re.compile(
    r"\b(?:return|exchange|cancel|change|modify|switch|refund|price|cost|total|amount|pay|paid|"
    r"ship|shipping|delivery|tracking|address|status|available|stock|replace|order again|"
    r"(?:and|please|can you|could you|also|will you) order|"
    r"agent|human|transfer|manager|help with|except|exclude|without|unless|instead|not|don't|"
    r"latest|first|last|second|newest|oldest|someone|other|their|his|her)\b")
_ORDER_REF = re.compile(r"(?<!\w)#?w(\d+)\b")
# Once the product, attributes and order number are recognized, reject remaining
# modifiers or requests outside this narrow grammar (e.g. "just the red one").
_QUERY_WORDS = set(
    "a an the my i i'm have do does did were was is are what which how can could would you "
    "please tell me know find check specify show remind identify list clarify confirm ask about "
    "for of on from with that this those these they it them their both each all only in at and also "
    "one two three four 1 2 3 4 couple pair order orders number id ordered bought purchased previous "
    "past across exactly just actually meant product products items item details trying to make sure right "
    "oh wow well that's quite thanks thank great ok okay hello hi".split())


def _product_rows(account, query, oid, fields):
    orders = [account.order(oid)] if oid else account.all()
    products = {}
    for order in orders:
        _require(isinstance(order["items"], list))
        for item in order["items"]:
            name = item["name"]
            _require(re.fullmatch(r"[\w -]{1,64}", name) and item["product_id"])
            pattern = r"(?<!\w)(?:" + "|".join(
                r"[ -]?".join(re.escape(part) for part in re.split("[ -]+", form))
                for form in _forms(name.casefold())) + r")(?!\w)"
            if re.search(pattern, query):
                key = (item["product_id"], name, pattern)
                products.setdefault(key, []).append((order["order_id"], item))
    _require(len(products) == 1)
    (_, name, pattern), matches = next(iter(products.items()))
    rest = re.sub(pattern, " product ", _ORDER_REF.sub("", query))
    for field in fields:
        rest = re.sub(_ATTRIBUTES[field], " ", rest)
    _require(set(re.findall(r"[\w']+", rest)) <= _QUERY_WORDS)
    _require(1 <= len(matches) <= 10)
    groups = {}
    for order_id, item in matches:
        _require(item.get("quantity", 1) == 1 and re.fullmatch(r"[\w-]{1,50}", item["item_id"]))
        details = []
        for field in fields:
            value = item["options"][field]
            _require(isinstance(value, str) and re.fullmatch(r"[\w][\w .-]{0,40}", value))
            details.append(f"{field}: {value}")
        groups.setdefault(order_id, []).append(f"- {name} ({item['item_id']}), " + ", ".join(details))
    label = f"order {oid}" if oid else "your order history"
    result = [f"I found {len(matches)} matching items in {label}." if len(matches) != 1 else
              f"I found one matching item in {label}."]
    for order_id, lines in groups.items():
        result.append(f"{order_id} ({len(lines)}):")
        result.extend(lines)
    if len(matches) > 2 and re.search(r"\b(?:two|both|2|couple)\b", query):
        result.append("Which two did you mean?")
    return "\n".join(result)


def checked_product_reply(text, *, message, record, store, session, owner, turn,
                          traces, events, prior_user=""):
    """Replace a checked draft only for a standalone, explicitly scoped attribute query."""
    if (not owner or record.get("mode") != "checked" or record.get("findings")
            or record.get("recovery_signature") or record.get("terminal") or events
            or record.get("livelock_phase") == "safe_close_and_handoff"
            or any(f.get("kind") != "order_read" for f in record.get("facts", ()))):
        return text
    if any(t.get("tool_name") not in {"get_user_details", "get_order_details"} or
           t.get("success") is not True or t.get("result_success") is not True
           or t.get("skipped") or t.get("blocked_by_guard") or t.get("not_executed") for t in traces):
        return text
    query = message.casefold().replace("’", "'")
    fields = [k for k, pattern in _ATTRIBUTES.items() if re.search(pattern, query)]
    if not fields or _OTHER_REQUEST.search(query) or not re.search(r"\b(?:what|which|tell|show|list)\b", query):
        return text
    refs = set(_ORDER_REF.findall(query))
    if not refs and re.search(r"\b(?:this|that|the same|that particular|this specific) order\b", query):
        refs = set(_ORDER_REF.findall(prior_user.casefold()))
        if not refs:
            return text
    if len(refs) > 1 or (not refs and (re.search(r"\border\b", query)
                                     or not re.search(r"\b(?:my|i (?:ordered|bought|purchased))\b", query))):
        return text
    oid = "#W" + next(iter(refs)) if refs else ""
    audit = {"order_reads": 0, "catalog_reads": 0, "profile_reads": 0, "revision_reads": 0, "answers": []}
    started = time.perf_counter()
    try:
        account = _Account(store, session, owner, audit)
        line = _product_rows(account, query, oid, fields)
        _require(account.version() == account.revision)
        audit.update(revision=account.revision, scope=oid or "account")
        audit["answers"].append({"kind": "item_attributes", "source": "order.items[].options",
                                 "quote": line, "source_turn": turn, "question_id": f"Q{turn}.0"})
        return line
    except _READ_ERRORS:
        audit["unverified"] = ["item_attributes"]
        return text
    finally:
        audit["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
        record["answer_evidence"] = audit


_IDENTITY = re.compile(
    r"(?:my email is |it's |email[: ]+|我的邮箱是)?[\w.+-]+@[\w.-]+\.[\w-]+"
    r"|(?:[\w'-]+\s+){1,3}[\w'-]+,?\s+(?:zip(?: code)?[: ]+)?\d{5}", re.I)
_CONFIRM = re.compile(r"(?:yes|ok|okay|confirm(?:ed)?)(?:,? (?:please )?(?:proceed|go ahead|do it))?"
                      r"|please proceed|确认(?:，按这些办理)?|好的|是的", re.I)
_CHANGED = re.compile(r"\b(?:no|not|don't|ignore|instead|except|actually|forget|only|stop)\b|改成|不用|不要|算了|取消问题", re.I)
_MAY_BE_ANSWERED = re.compile(
    r"[$¥￥]|\d{2,}|(?:immediate|business days?|tracking|unavailable|unknown|cannot verify|already answered)"
    r"|到账|工作日|运单|物流|无法核实", re.I)


def _follow_up(store, session, message, turn, owner, owner_before, action):
    """Never infer consent here. Only read once the regular guard has a fresh, single action."""
    reply = message.strip(" .!。！").replace("’", "'")
    if _CHANGED.search(reply) or not action or not action.get("order_id") or not action.get("op_id"):
        return []
    if not (_IDENTITY.fullmatch(reply) if not owner_before else _CONFIRM.fullmatch(reply)):
        return []
    previous = store.last_response_guard(*session)
    if previous.get("turn") != turn - 1:
        return []
    out = []
    for q in previous.get("receipt_questions", []):
        if q.get("owner") != owner_before or (owner_before and owner_before != owner):
            continue
        if not 0 < turn - q["source_turn"] <= 2 or q.get("order_id") not in ("", action["order_id"]):
            continue
        if q.get("op_id") and q["op_id"] != action["op_id"]:
            continue
        if owner_before and not q.get("op_id"):
            continue
        out.append(q)
    return out


def _select_questions(text, message, record, store, session, owner, owner_before, turn, events):
    actions = [f for f in record["facts"] if f["kind"] in {"prepared", "submitted", "executed"}]
    action = actions[0] if len(actions) == 1 else None
    orders = set(re.findall(r"\bW\d+\b", message.upper()))
    anchor = "#" + next(iter(orders)) if len(orders) == 1 else ""
    questions = [
        dict(kind=k, target=v, question_id=f"Q{turn}.{n}", source_turn=turn, order_id=anchor)
        for n, (k, v) in enumerate(dict.fromkeys(_questions(message)))
    ]
    if not owner:
        # No account data before binding. Keep only explicit, unaddressed requests
        # when the *published* reply asks for verification, never the model draft.
        if (turn and not actions and len(orders) <= 1 and not _CHANGED.search(message)
                and re.search(r"\b(?:email|zip|verify your identity)\b|邮箱|邮编|核对身份", text, re.I)
                and not _MAY_BE_ANSWERED.search(text)):
            pending = [q for q in questions if q["kind"] in {"refund_total", "refund_timing", "product_total"}
                       or (q["kind"] == "tracking" and q["target"][0])]
            if 0 < len(pending) <= 4:
                record["receipt_questions"] = pending
        return []
    if not actions or record.get("mode") != "controlled":
        # A checked reply may consist entirely of a prompt to confirm a previously
        # displayed proposal. Preserve a question only for that exact proposal.
        waiting = [f for f in record["facts"] if f["kind"] == "awaiting_confirmation"]
        if (turn and owner == owner_before and not actions and len(waiting) == 1 and anchor
                and waiting[0].get("order_id") == anchor and waiting[0].get("op_id")
                and not _CHANGED.search(message) and record.get("mode") == "checked"
                and re.fullmatch(r"(?:please confirm(?: the details)?|请确认(?:以上详情)?)[.。!]?", text.strip(), re.I)):
            pending = [dict(q, owner=owner, op_id=waiting[0]["op_id"]) for q in questions
                       if q["kind"] in {"tracking", "refund_timing", "refund_total"}]
            if 0 < len(pending) <= 4:
                record["receipt_questions"] = pending
        return []
    if not questions and turn:
        questions = _follow_up(store, session, message, turn, owner, owner_before, action)
    ready = []
    for q in questions:
        if q["kind"] == "refund_timing":
            if not action or action.get("action") != "cancel" or q["order_id"] not in ("", action["order_id"]):
                continue
        if (q["kind"] == "refund_total" and turn and action and action["kind"] == "prepared"
                and action.get("action") in ("return", "cancel") and action.get("op_id") and action.get("order_id")
                and len(orders) <= 1 and q["order_id"] in ("", action["order_id"])
                and not any(e["event_type"] in ("cancel_executed", "return_requested") for e in events)):
            # A proposal alone is not an executed refund. Carry the question only
            # across acceptance of this exact proposal, never a replacement.
            if not _CHANGED.search(message) and turn - q["source_turn"] < 2:
                record.setdefault("receipt_questions", []).append(
                    dict(q, owner=owner, order_id=action["order_id"], op_id=action["op_id"]))
            continue
        ready.append(q)
    return ready


def complete_receipt(text, *, message, record, store, session, owner, events, language, turn=0, owner_before=None):
    """Only deterministic, independently verified facts may supplement a successful controlled receipt."""
    if (record.get("findings") or record.get("terminal")
            or record.get("recovery_signature") or record.get("livelock_phase") == "safe_close_and_handoff"):
        return text
    kinds = {f["kind"] for f in record["facts"]}
    if kinds.intersection({"failed", "unknown", "handoff_recorded", "confirmation_unavailable"}):
        return text
    try:
        questions = _select_questions(text, message, record, store, session, owner, owner_before, turn, events)
    except _READ_ERRORS:
        return text
    if not questions:
        return text
    started = time.perf_counter()
    audit = record["answer_evidence"] = {
        "order_reads": 0, "catalog_reads": 0, "profile_reads": 0, "revision_reads": 0, "answers": [],
    }
    en = language == "en"
    try:
        _require(len(questions) <= 4)
        account = _Account(store, session, owner, audit)
        for q in questions:
            kind, target = q["kind"], q["target"]
            try:
                line = _answer(account, kind, target, events, en)
                audit["answers"].append({"kind": kind, "source": _FIELDS[kind], "quote": line,
                                         "source_turn": q["source_turn"], "question_id": q["question_id"]})
            except _READ_ERRORS:
                audit.setdefault("unverified", []).append(kind)
        _require(account.revision == account.version())
        audit["revision"] = account.revision
    except _READ_ERRORS:
        audit["answers"] = []
        audit["unverified"] = [q["kind"] for q in questions]
    audit["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    lines = [a["quote"] for a in audit["answers"] if a["quote"] not in text]
    if audit.get("unverified"):
        lines.append("I couldn't verify all the additional details. Please specify the order or items to check."
                     if en else "我无法核实全部附加问题，请补充要查询的订单号或具体商品。")
    return "\n\n".join([text, *lines])
