"""Select a conservative English fast path. This module never grants write authority."""
from __future__ import annotations

from core.cartpact_config import setting_key
import os
import re
import unicodedata
from collections.abc import Mapping

from mcp_tools.retail_domain import WRITE_KINDS


# Accept complete approval phrases, not substrings of a question, condition or correction.
# Unrecognised text (including free-form parameters) stays in the normal agent flow.
_ACTIONS = {
    "cancel": ("cancel", "cancellation"),
    "return": ("return",),
    "exchange": ("exchange",),
    "modify_items": ("item change", "item modification", "item update", "order item change"),
    "modify_address": ("shipping address change", "shipping address update", "delivery address change"),
    "modify_payment": ("payment change", "payment update", "payment method change", "payment method update"),
    "modify_user_address": ("default address change", "default address update", "account address change",
                            "profile address change", "default shipping address change"),
}
_KINDS = {label: {kind} for kind, labels in _ACTIONS.items() for label in labels}
_KINDS["address change"] = _KINDS["address update"] = {"modify_address", "modify_user_address"}
_KINDS["change"] = _KINDS["modification"] = _KINDS["update"] = {
    k for k in _ACTIONS if k.startswith("modify_")}
_REF = re.compile(r"(?:order (?:id )?)?#?(w\d{1,12})|(?:operation (?:id )?)?(op-[a-z0-9_-]+)")
_LABELS = "|".join(sorted(_KINDS, key=len, reverse=True))
_LABEL = re.compile(rf"({_LABELS})(s?)\b")
_AFFIRM = re.compile(
    r"(?:(?:i |we )(?:hereby )?(?:confirm|approve|accept|authorize|agree to)|"
    r"(?:please )?(?:(?:i would like to |i'd like to |let's )?(?:go ahead|proceed)(?: and proceed)?"
    r"(?: with| and)?|(?:confirm|approve|submit|process|execute|put through)|do it))\b")
_SUFFIX = re.compile(
    r"(?:^| )(?:(?:exactly )?as (?:shown|displayed|outlined|listed|presented|described|proposed|discussed)|"
    r"now|please|(?:thanks(?: so much)?|thank you(?: very much)?)(?: for your help)?)$")
_ASK = re.compile(r"(?:do you (?:want me to|approve|confirm)|would you like me to|should i|shall i|"
                  r"please confirm(?: that i should)?) "
                  r"(?:(?:proceed|go ahead) with |submit |process )?(.+?)[?.!]*$")
_PROMPT = re.compile(
    r"(?:please confirm|please confirm the displayed actions|"
    r"(?:this proposed action has not been carried out\. )?reply with an explicit confirmation"
    r'(?:, such as "yes, please proceed", to carry out exactly these details)?)[.!?]?')


def _normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().replace("’", "'").split())


def _target(phrase, rows):
    """Resolve one scope. Never disambiguate by filtering to the approved rows first."""
    text = re.sub(r"^(?:only |just )", "", phrase).removesuffix(" only")
    text = re.sub(r"^(?:the |my |this |these |those )", "", text)
    if text in {"everything", "all of this"}:
        text = "all"
    quantifier = re.match(r"(all|both)\b(?: of(?= ))?(?:(?: the| my| these| those)(?= ))? ?", text)
    if quantifier:
        text = text[quantifier.end():]
    text = re.sub(r"^(?:listed|proposed|displayed|shown) ", "", text)
    label = _LABEL.match(text)
    candidates = rows
    if label:
        candidates = [p for p in rows if p["kind"] in _KINDS[label[1]]]
        text = re.sub(r"^(?:of |for )?(?:my |the )?", "", text[label.end():].strip())
        inner = re.match(r"(all|both)\b(?: of(?= ))?(?:(?: the| my)(?= ))? ?", text)
        if inner:
            if quantifier:
                return []
            quantifier = inner
            text = text[inner.end():]
    if text in {"it", "this", "that", "action", "request", "operation", "order"}:
        if quantifier or len(candidates) != 1 or (text == "order" and not candidates[0].get("order_id")):
            return []
    elif text in {"", "them", "actions", "operations", "requests", "orders"}:
        if text == "orders":
            if len({p.get("order_id") for p in candidates if p.get("order_id")}) != len(candidates):
                return []
        if not quantifier and (len(candidates) != 1 or text or (label and label[2])):
            return []
    else:
        ref = _REF.fullmatch(text)
        if not ref or quantifier:
            return []
        candidates = [p for p in candidates if (
            p["op_id"].casefold() == ref[2] if ref[2]
            else (p.get("order_id") or "").casefold().lstrip("#") == ref[1])]
        if len(candidates) != 1:
            return []
    if quantifier and quantifier[1] == "both" and len(candidates) != 2:
        return []
    return [p["op_id"] for p in candidates]


def _scope(message, previous, rows):
    text = " ".join(re.sub(r"[!.,]+", " ", message).split())
    repeated = re.fullmatch(
        r"(?:yes )?i (?:confirm|approve) (?:all|both)(?: the)? (?:displayed|proposed|listed) "
        r"(?:actions|changes)(?: exactly as (?:listed|shown|displayed))? "
        r"(?:please )?(?:proceed|go ahead) with (both|all)", text)
    if repeated:
        if len(rows) != 2 or any(row["op_id"].casefold() not in previous for row in rows):
            return []
        return [row["op_id"] for row in rows]
    for _ in range(4):
        text = _SUFFIX.sub("", text)
    yes = re.match(r"yes\b ?", text)
    if yes:
        text = text[yes.end():]
    text = text.removeprefix("please ")
    approval = _AFFIRM.match(text)
    if approval:
        text = text[approval.end():].strip()
    elif not yes and not re.match(r"(?:(?:only|just) )?(?:cancel|return|exchange) ", text):
        return []
    if not text or text in {"it", "this", "that"}:
        # A short answer only binds to an actual confirmation prompt, not an unrelated question.
        last = previous.splitlines()[-1].strip()
        ask = _ASK.fullmatch(last)
        single_prompt = _PROMPT.fullmatch(last)
        if ask and not single_prompt and ask[1] not in {"proceed", "go ahead"}:
            return _target(ask[1], rows)
        if len(rows) != 1 or not (ask or single_prompt):
            return []
        return [rows[0]["op_id"]]
    # Resolve coordinated actions independently. For an ID list the same verb applies
    # to every ID, so "cancel A and B" cannot select a return on B.
    result, verb = [], ""
    parts = text.split(" and ")
    if len(parts) > len(rows) or (len(parts) > 1 and "only" in text.split()):
        return []
    for part in parts:
        if not part:
            return []
        if verb and _REF.fullmatch(part):
            part = verb + " " + part
        verb_match = _LABEL.match(re.sub(r"^the ", "", part))
        verb = verb_match[1] if verb_match else ""
        selected = _target(part, rows)
        if not selected or set(selected).intersection(result):
            return []
        result.extend(selected)
    return result


def _echoed_cancel(text, args, details):
    reason = args.get("reason")
    if set(args) != {"order_id", "reason"} or reason not in ("ordered by mistake", "no longer needed"):
        return False
    if (len(details) not in (6, 7) or details[0] != "ORDER CANCELLATION DETAILS (PENDING CONFIRMATION)"
            or details[2] != f"Order: {args['order_id']} (status: pending)"
            or (len(details) == 7 and not details[3].startswith("Items in this entire order: "))
            or details[-3] != f"Reason: {reason}"
            or not re.fullmatch(r"Refund amount: \$[\d,]+\.\d\d to the original payment methods", details[-2])):
        return False
    why = (r"(?:(?:because |as )?(?:i ordered it |it was ordered |ordered )?by mistake)"
           if reason == "ordered by mistake" else r"(?:because |as )?(?:it is |it's )?no longer needed")
    form = (r"(?:yes,? )?(?:i'd like to |i would like to |i |please )?(?:confirm|approve) "
            r"(?:the )?cancellation of (?:order )?#?" + args["order_id"].lower().lstrip("#") +
            r",? " + why + r"(?:[.!] (?:yes,? )?please proceed)?[.!]?")
    return bool(re.fullmatch(form, text))


def _echoed_exchange(text, args, details):
    # A bare item ID means the item surrendered. The replacement needs an
    # explicit direction. Never use a price without checking the signed delta.
    if set(args) != {"order_id", "item_ids", "new_item_ids", "payment_method_id"}:
        return False
    old, new = args.get("item_ids"), args.get("new_item_ids")
    method = args.get("payment_method_id")
    if (not all(isinstance(ids, list) and len(ids) == 1 and isinstance(ids[0], str)
                and re.fullmatch(r"[0-9]{1,16}", ids[0]) for ids in (old, new))
            or old == new or not isinstance(method, str) or not re.fullmatch(r"paypal_[0-9]+", method)
            or len(details) != 10 or details[0] != "EXCHANGE REQUEST DETAILS (PENDING CONFIRMATION)"
            or details[2] != f"Order: {args['order_id']} (status: delivered)"
            or details[3] != "Items:" or details[5] != "New items:"
            or details[8] != f"Payment method for the difference: PayPal ({method})"):
        return False
    money = r"\$([0-9]{1,3}(?:,[0-9]{3}){0,4}\.[0-9]{2})"
    cents = []
    for line, ids in ((details[4], old), (details[6], new)):
        item = re.fullmatch(r"- [^()]+ \(item_id: " + ids[0] + r"(?:, [^()]*)?\), price " + money, line)
        if not item or line.count("item_id:") != 1:
            return False
        cents.append(int(item[1].replace(",", "").replace(".", "")))
    delta = cents[1] - cents[0]
    if delta <= 0:
        return False
    amount = "$" + f"{delta // 100:,}.{delta % 100:02d}"
    if details[7] != f"Price difference: {amount} to pay":
        return False
    order = args["order_id"].lower().lstrip("#")
    original = rf"(?:(?:old|original) )?item id:? #?{old[0]}"
    replacement = rf"new item id:? #?{new[0]}"
    form = (r"(?:yes,? )?(?:i |please )?(?:confirm|approve) (?:the )?exchange"
            rf"(?: for order #?{order})?, (?:{original}(?: for {replacement})?|{replacement}), "
            r"(?:pay |paying )?" + re.escape(amount) + r" (?:by|via|using) paypal[.!]?")
    return bool(re.fullmatch(form, text))


def _echoed_details(message, previous, displayed, by_op):
    """Resolve an exact detail read-back on the turn immediately after one full preview.

    Free-form corrections, partial addresses and extra requests stay on the normal
    path. Only select an operation ID. Never transcribe arguments from the reply.
    """
    if len(displayed) != 1 or any(c in message for c in "\r\n") or re.search(
            r"\b(?:unless|if|except|don't|not|wait|instead|hold off|provided that|subject to|but)\b",
            _normalize(message)):
        return []
    row = displayed[0]
    kind, op = row["kind"], row["op_id"]
    if kind not in ("modify_address", "modify_user_address", "exchange", "cancel"):
        return []
    decision = by_op[op]
    if (decision.get("source") != "classifier" or decision.get("turn") != row["displayed_turn"] + 1
            or row.get("superseded_by") or row.get("consumed_at")):
        return []
    display, args = row.get("display_text"), row.get("args")
    if (not isinstance(display, str) or not display or previous.count(display) != 1
            or not isinstance(args, Mapping) or previous.casefold().count("operation id:") != 1
            or re.findall(r"\bop-[a-z0-9_-]+", previous.casefold()) != [op.casefold()]):
        return []
    details = display.splitlines()
    if (len(details) < 5 or details[1] != f"Operation ID: {op}"
            or not _PROMPT.fullmatch(_normalize(details[-1]))):
        return []
    if kind != "modify_user_address" and (
            args.get("order_id") != row["order_id"] or not re.fullmatch(r"#W[0-9]{1,12}", row["order_id"])):
        return []
    if kind in ("exchange", "cancel"):
        if kind == "exchange" and any(row[k] != args.get(k) for k in ("payment_method_id", "item_ids") if k in row):
            return []
        matches = _echoed_exchange if kind == "exchange" else _echoed_cancel
        return [op] if matches(_normalize(message), args, details) else []
    fields = ("address1", "address2", "city", "state", "zip", "country")
    if set(args) - set(fields) - {"order_id"}:
        return []
    if any(not isinstance(args.get(k), str) or (k != "address2" and not args[k].strip())
           or not re.fullmatch(r"[A-Za-z0-9 .#'-]{0,90}", args[k]) for k in fields):
        return []
    address = ", ".join(args[k] for k in fields if args[k])
    account = kind == "modify_user_address"
    target = "ACCOUNT" if account else "ORDER"
    if (len(details) != (5 if account else 6)
            or details[0] != f"{target} ADDRESS CHANGE DETAILS (PENDING CONFIRMATION)"
            or not details[-3].startswith("Current address: ")
            or details[-2] != "New address: " + address):
        return []
    if account:
        if row.get("order_id") or args.get("order_id"):
            return []
        qualifier = r"(?:(?:account|default|profile) )?"
    else:
        if details[2] != f"Order: {row['order_id']} (status: pending)":
            return []
        qualifier = r"(?:(?:shipping|delivery|order) )?"
    form = (r"(?:yes,? )?(?:(?:please )?(?:proceed|go ahead) with|i (?:confirm|approve)) "
            r"(?:the |my )?" + qualifier + r"address (?:change|update) to " + re.escape(_normalize(address)) + r"[.!]?")
    return [op] if re.fullmatch(form, _normalize(message)) else []


def select_commits(message, previous, displayed, decisions, *, board=None) -> list[str]:
    """Return proposed op IDs in preview order, or [] for normal handling.

    Use the previous full assistant message and ALL displayed rows before invalidation.
    decisions is a same-turn mapping keyed by op_id from the store, or the validated
    classifier list after restrictions. The caller must still check turn, ownership,
    exact args, operation validity, tool guards and the transaction in the store.
    """
    if not isinstance(message, str) or not isinstance(previous, str) or not previous.strip():
        return []
    if not isinstance(displayed, (list, tuple)) or not displayed or len(message) > 768:
        return []
    if isinstance(decisions, Mapping):
        if any(not isinstance(d, Mapping) or d.get("op_id") != op for op, d in decisions.items()):
            return []
        decisions = list(decisions.values())
    if not isinstance(decisions, (list, tuple)) or len(displayed) != len(decisions):
        return []
    by_op = {}
    for d in decisions:
        op = d.get("op_id") if isinstance(d, Mapping) else None
        if not isinstance(op, str) or op in by_op:
            return []
        by_op[op] = d
    seen, approved, turns = set(), set(), set()
    for p in displayed:
        op = p.get("op_id") if isinstance(p, Mapping) else None
        if not isinstance(op, str) or not op.strip() or op.casefold() in seen or op not in by_op:
            return []
        seen.add(op.casefold())
        shown = p.get("displayed_turn")
        kind, oid = p.get("kind"), p.get("order_id")
        if (not isinstance(kind, str) or kind not in WRITE_KINDS.values() or p.get("status") != "displayed"
                or type(shown) is not int or shown < 1
                or (oid is not None and not isinstance(oid, str))
                or (kind != "modify_user_address" and not oid)):
            return []
        args = p.get("args")
        if args is not None and (not isinstance(args, Mapping) or args.get("order_id", oid) != oid):
            return []
        d = by_op[op]
        if "turn" in d and (type(d["turn"]) is not int or d["turn"] <= shown):
            return []
        turns.add(d.get("turn"))
        if d.get("source", "classifier") != "classifier":
            return []
        value = d.get("approved")
        if (d.get("category") == "unconditional_approve"
                and (value is True or (type(value) is int and value == 1 and "turn" in d))):
            approved.add(op)
    if len(turns) != 1 or not approved:
        return []
    raw_previous = previous
    previous = "\n".join(_normalize(line) for line in previous.strip().splitlines())
    normalized = _normalize(message)
    wanted = set(_scope(normalized, previous, displayed))
    if not wanted and os.getenv(setting_key("V9")) == "1" and len(approved) == len(displayed) == 1:
        from agents.v92_consent import restated_scope
        single = restated_scope(message, raw_previous, displayed)
        if single in approved:
            wanted = set(_scope("yes please proceed", previous, displayed))
    if not wanted and os.getenv(setting_key("FLOW_V4")) == "1":
        wanted = set(_echoed_details(message, raw_previous, displayed, by_op))
    if not wanted and board is not None and len(approved) == len(displayed):
        from agents.retail_answer_scope import confirmed_group, enabled
        if enabled() and confirmed_group(message, raw_previous, displayed, by_op, board):
            wanted = approved
    if not wanted or not wanted <= approved:
        return []
    # A new summary mentioning only some previews must not implicitly sweep in older ones.
    referenced = set(re.findall(r"\bop-[a-z0-9_-]+", previous))
    if referenced and any(op.casefold() not in referenced for op in wanted):
        return []
    prior_orders = set(re.findall(r"\bw\d+\b", previous))
    if not referenced and prior_orders and not re.search(r"\b(?:op-|w\d+\b)", normalized):
        if any(p["op_id"] in wanted and (p.get("order_id") or "").casefold().lstrip("#") not in prior_orders
               for p in displayed):
            return []
    return [p["op_id"] for p in displayed if p["op_id"] in wanted]
