"""Resolve a reply against a specific published question or complete set of previews.

An answer to a payment question can only fill a draft. A confirmation can only
select existing operation IDs. Neither path supplies authority or write arguments.
"""
from __future__ import annotations

from core.cartpact_config import setting_key
from collections import Counter
from decimal import Decimal, InvalidOperation
import json
import os
import re
import sqlite3


def enabled():
    return all(os.getenv(key) == "1" for key in (
        setting_key("FLOW_V4"), setting_key("COMPOSE_V5"), setting_key("STATE_V6")))


def _text(value):
    return " ".join(value.casefold().replace("’", "'").split())


def _names(board, oid, item_ids, *, explicit_order=False):
    """Only name a complete, unambiguous selection. Keep quantity and order scope."""
    from agents.retail_agenda import mentions

    order = board.orders[oid]
    chosen = [i for i in order["items"] if i["item_id"] in item_ids]
    if not chosen or Counter(i["item_id"] for i in chosen) != Counter(item_ids):
        return set()
    names = {_text(i["name"]) for i in chosen}
    if not all(re.fullmatch(r"[a-z0-9 -]{3,60}", n) for n in names):
        return set()
    if len(names) == len(chosen) == 2:
        a, b = sorted(names)
        aliases = {f"{left} and {article}{right}" for left, right in ((a, b), (b, a))
                   for article in ("", "the ")}
    elif len(names) == 1:
        name, = names
        aliases = {name}
        if name.endswith("watch"):
            aliases.add("watch")
    else:
        return set()
    result = set()
    for alias in aliases:
        if any(mentions(item, alias) for key, other in board.orders.items()
               if key == oid or (not explicit_order and other["status"] == order["status"])
               for item in other["items"] if key != oid or item["item_id"] not in item_ids):
            continue
        if len(names) == 2:
            result.add(alias)
        elif len(chosen) == 1:
            result.add(alias)
            color = chosen[0].get("options", {}).get("color")
            if isinstance(color, str) and re.fullmatch(r"[a-z -]{2,20}", color.casefold()):
                result.add(color.casefold() + " " + alias)
        elif len(chosen) == 2 and not alias.endswith("s"):
            result.update(("both " + alias + "s", "two " + alias + "s"))
    return result


_METHOD = (
    r"(?:(?:my|the|a|an) )?"
    r"(?:(?:original|same) (?:payment method|method),? (?:(?:a|my) )?)?"
    r"(?:(?:(?:original|same) )?(?:pay ?pal(?: account)?|gift[ -]?card|"
    r"credit card|(?:visa|master ?card|amex)(?: card)?|card)"
    r"(?: ending (?:in|with) \d{4})?|(?:original|same) (?:payment method|method))")
_PAY_START = re.compile(
    r"(?:(?:yes|ok|okay|sure|fine|right),? )?(?:please )?"
    r"(?:i confirm that )?(?:i (?:would like to |want to |prefer to |will |would prefer to )?"
    r"|i'd (?:like to |prefer to )|i'll )?(?:use|pay with|go with|choose|prefer|apply it to|refund to) ")
_OTHER_CARD = re.compile(
    r"(?:my |the |a )?(?:other|different) (?:credit )?card(?: (?:i have )?on file)?"
    r"(?:,? the one)? ending (?:in|with) (\d{4})")


def _payment_reply(text, kind, action, focus):
    """Remove only complete, non-competing clauses from a draft answer."""
    text = re.sub(r"^(?:(?:ok(?:ay)?|alright|fine|thanks|thank you|great|i understand|i get it|got it)"
                  r"[,!.] ){1,3}", "", text)
    text = re.sub(r"[.!] (?:thanks|thank you)(?: for your help)?[.!]?$", "", text)
    text = re.sub(r"[.!] (?:just make sure it's (?:done|processed) correctly|"
                  r"i'm ready to (?:do this|be done with this|move on(?: from this)?)(?: now)?)[.!]?$", "", text)
    # The original message remains available to the agenda. Never consume a
    # second instruction or use an order mentioned in a question as a target.
    text = re.sub(r"[.!] (?:also,? )?(?:what(?:'s| is) the (?:status|next step)"
                  r"(?: (?:of|for) (?:my |the |this )?(?:return|exchange|order|cancellation))?|"
                  r"how long (?:will|does) (?:this|it|the refund|the return|the exchange) take|"
                  r"do i (?:still )?need to confirm the cancellation)\?$", "", text)
    follow = re.search(r"[.!] (?:(?:can|could) you )?(?:please )?(?:go ahead and )?"
                       r"(?:process|proceed with) (?:the|this) " + action +
                       r"(?: (?:of|for) (" + focus + r"))?(?: now)?[.?!]?$", text)
    if follow:
        text = text[:follow.start()]
    text = re.sub(r"^i'll just use ", "i'll use ", text)
    if kind == "return":
        text = re.sub(r"^(?:i guess )?i'll (?:just )?take ((?:a|the|my) gift[ -]card)"
                      r"(?: refund)?(?: then)?[.!]?$", r"use \1", text)
    return text, bool(follow and follow[1])


def _refund_restatement(board, part, others, method):
    """An unbound repetition of this refund method need not compete with the draft."""
    if part["kind"] != "return" or any(
            r["kind"] != "return" or r.get("order_id") or r["state"] != "resolve_order" for r in others):
        return False
    last = board.store.last_response_guard(*board.session)
    if last.get("service_path") != "task_questions" or last.get("item_question") != part:
        return False
    from agents.retail_method_slots import method_slot
    plan, _ = board.store.request_plan(*board.session)
    goals = {g["id"]: g for g in plan.get("goals", ())}
    for row in others:
        goal = goals.get(row["id"])
        if (not goal or goal.get("order_id") or goal.get("status") != "open" or goal.get("kind") != "return"
                or goal.get("revision_pending") or goal.get("needs_clarification")):
            return False
        repeat = re.fullmatch(r"(?:(?:can|could) you )?(?:please )?(?:go ahead and )?"
                              r"(?:process (?:the|this) (?:return|refund)|refund it) to ("
                              + _METHOD + r")[.!?]?", _text(goal.get("quote", "")))
        if not repeat or method_slot("return", "use " + repeat[1], board.orders[part["order_id"]],
                                     dict(user_id=board.owner, payment_methods=board.saved)) != method:
            return False
    return True


def payment_answer(board, part, message):
    """Fill one version-checked draft from a complete, unambiguous answer only."""
    from agents.retail_method_slots import method_slot
    from agents.retail_sequence import enabled as sequence_enabled

    if not enabled() or len(message) > 450 or "\n" in message or not getattr(board, "saved", None):
        return
    oid, kind = part["order_id"], part["kind"]
    order = board.orders[oid]
    if (not board.owner or order.get("user_id") != board.owner or board.store.bound_user_id(*board.session) != board.owner
            or order.get("order_id") != oid):
        return
    text = _text(message)
    # Whitelist neutral endings. Never truncate at punctuation that could hide a
    # correction, a second payment, a competing request, or a scope restriction.
    labels = ("return", "refund") if kind == "return" else ("exchange", "change", "modification", "item change")
    action = "(?:" + "|".join(labels) + ")"
    text = re.sub(r"[.!] (?:thank you|thanks|let's get this done|(?:please |let's )?proceed with the "
                  + action + r")[.!]?$", "", text)
    if kind == "return":
        text = re.sub(r"[.!] (?:can|could) you (?:please )?confirm the process for returning these items\?$", "", text)
    else:
        text = re.sub(r"[.!] (?:can|could) you (?:please )?process the " + action + r" now\?$", "", text)
    text = text.rstrip(".!")
    # An answer mentioning a product must denote the whole selected set. Generic
    # replies are safe only after the one actually published payment question.
    aliases = _names(board, oid, part["items"])
    order_ref = rf"(?:order )?#?{re.escape(oid.casefold().lstrip('#'))}"
    targets = [order_ref] + [r"(?:the |my )?" + re.escape(alias) for alias in aliases]
    focus = "(?:" + "|".join(targets) + ")"
    sequence = sequence_enabled()
    scoped = False
    if sequence:
        text, scoped = _payment_reply(text, kind, action, focus)
    others = [r for r in getattr(board, "work", []) if r.get("id") != part["goal_id"]
              and r["state"] in {"collect_details", "blocked", "resolve_order"}
              and r["kind"] in {"return", "exchange", "modify_items", "modify_payment"}]
    if scoped or re.search(r"\b" + focus + r"\b", text):
        others = []
    if others and not (sequence and kind == "return"):
        return
    purpose = r"refund" if kind == "return" else r"(?:price )?difference"
    text = re.sub(r"^for (?:(?:the )?" + action + r"|" + focus + r"|(?:the )?" + purpose
                  + r"(?: (?:of|on|for) " + focus + r")?), ", "", text)
    text = re.sub(r",? (?:for|to (?:pay for|cover)) (?:the |any )?" + purpose
                  + r"(?: (?:of|on|for) (?:the " + action + r"|" + focus + r"))?(?:,? please)?$", "", text)
    start = _PAY_START.match(text)
    if start:
        text = text[start.end():]
    elif kind == "return":
        text = re.sub(r"^(?:(?:yes|okay),? )?(?:please )?(?:refund " + focus + r" to |"
                      r"(?:i'd|i would) (?:like|prefer) (?:it|the refund) to (?:go|be sent|be processed) "
                      r"(?:back )?(?:to|through) )", "", text)
    text = re.sub(r",? please$", "", text)
    alternate = _OTHER_CARD.fullmatch(text)
    if alternate and kind in ("exchange", "modify_items"):
        history = order.get("payment_history", [])
        if len(history) != 1 or history[0].get("transaction_type") != "payment":
            return
        paid = history[0].get("payment_method_id")
        matches = [key for key, rec in board.saved.items() if rec["source"] == "credit_card"
                   and str(rec.get("last_four", "")) == alternate[1]]
        if (len(matches) == 1 and paid in board.saved and paid != matches[0]
                and board.saved[paid]["source"] == "credit_card"):
            return matches[0]
        return
    if not re.fullmatch(_METHOD, text):
        return
    key = method_slot(kind, "use " + text, order, dict(user_id=board.owner, payment_methods=board.saved))
    if key and others and not _refund_restatement(board, part, others, key):
        return
    return key


_REQUEST = re.compile(
    r"(?:(?:yes|okay|ok|sure|fine),? )?(?:please )?"
    r"(?:(?:i'd|i would) like to |i )?(?:proceed with|go ahead with|confirm|approve) (?:the )?")
_TAIL = re.compile(r"(?:[.!] (?:thank you|thanks|the details (?:look|are) correct(?: as shown)?))?[.!]?$")


def _return_confirmed(body, row, board, profile):
    """Match exact product, order, payment and amount references, if supplied."""
    args = row["args"]
    oid, items, key = args["order_id"], args["item_ids"], args["payment_method_id"]
    order = board.orders[oid]
    method = profile["payment_methods"][key]
    if order["status"] != "delivered" or not items or not key.startswith(method["source"] + "_"):
        return False
    ref = re.escape(oid.casefold().lstrip("#"))
    # Any stated amount has to be the complete estimated refund, down to cents.
    cents = row.get("amount_cents")
    if type(cents) is int and cents >= 0:
        amount = f"{cents // 100:,}.{cents % 100:02d}"
        body = body.removesuffix(" for the refund amount of $" + amount)
    original = [p["payment_method_id"] for p in order["payment_history"] if p["transaction_type"] == "payment"]
    destinations = []
    if method["source"] == "paypal":
        destinations.append(r"paypal(?: account)?(?: \(" + re.escape(key) + r"\))?")
    elif method["source"] == "credit_card":
        brand = str(method.get("brand", "")).casefold()
        digits = str(method.get("last_four", ""))
        if not re.fullmatch(r"[a-z ]{2,20}", brand) or not re.fullmatch(r"\d{4}", digits):
            return False
        card = rf"(?:credit|{re.escape(brand)}) card(?: ending in {digits})?"
        destinations.append(card)
    if original == [key]:
        destinations.append("original payment method")
        if method["source"] == "credit_card":
            destinations.append(r"original payment method, (?:a |my )?" + card)
    # Longer read-backs can restate the same request twice. Parse all remaining text.
    body = body.removeprefix("return request details provided. i confirm that i would like to continue with the ")
    if destinations:
        dest = "(?:" + "|".join(destinations) + ")"
        body = re.sub(r" (?:to|and (?:issue )?the refund to|and that the refund should be processed using)"
                      r" (?:my |the )?" + dest + "$", "", body)
    if re.fullmatch(rf"return(?: request)? for (?:order )?#?{ref}", body):
        return True
    match = re.fullmatch(r"return(?: request)? (?:of|for) (?:the |my )?(.+)", body)
    if not match:
        return False
    target = match[1]
    if len(items) == 1:
        # An ID read-back must match the item, not just the order or product name.
        named = re.fullmatch(rf"(.+) \(item (?:id )?{re.escape(items[0])} from order #?{ref}\)", target)
        if named:
            item = next(i for i in order["items"] if i["item_id"] == items[0])
            return named[1] == _text(item["name"])
    qualified = re.fullmatch(rf"(.+) (?:from|in) order #?{ref}", target)
    return (qualified[1] if qualified else target) in _names(board, oid, items, explicit_order=bool(qualified))


_ITEM_KINDS = {"exchange", "modify_items"}
_DIFFERENCE = (r"(?:the )?(?:price )?difference"
               r"(?: of \$(?P<amount>(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\.[0-9]{2}))?")
_USE = re.compile(
    r"(?:,? and |[.,] | )(?:please )?(?:use|using|with|i'll use|i will use) (?P<method>" + _METHOD + r")"
    r"(?: (?:for|to (?P<direction>pay|cover|refund)) " + _DIFFERENCE + r")?$")
_SETTLE = re.compile(
    r"(?:,? and |[.,] )(?:please )?(?P<direction>refund|pay|cover) " + _DIFFERENCE +
    r" (?:to|using|via|with) (?P<method>" + _METHOD + r")$")


def _payment_readback(body, row, order, profile, difference):
    """Consume an optional exact method read-back, never an instruction to change it."""
    from agents.retail_method_slots import method_slot

    match = _USE.search(body) or _SETTLE.search(body)
    if not match:
        return body
    method = method_slot(row["kind"], "use " + match["method"], order, profile)
    if not method or method != row["args"]["payment_method_id"]:
        return ""
    direction = match["direction"]
    if ((direction == "refund" and difference >= 0) or (direction in {"pay", "cover"} and difference <= 0)
            or (match["amount"] and abs(difference) != Decimal(match["amount"].replace(",", "")))):
        return ""
    return body[:match.start()]


def _words(text):
    text = _text(str(text)).replace("gray", "grey").replace("-", " ")
    text = re.sub(r"\binches\b", "inch", text)
    return re.sub(r"(\d)\s+(?=inch|gb|tb|ml|mp|mm|ft|mah)", r"\1", text)


def _variant_readback(description, item, new, product):
    """Parse only catalog values and exact IDs. Every word must match the chosen variant."""
    from agents.retail_catalog import _price

    variants = product["variants"]
    options = {key: _price(v["price"]) for key, v in variants.items()
               if key != item["item_id"] and v["available"] is True}
    if new not in options:
        return False
    text = _words(description)
    text = re.sub(r"^(?:the|a|an) ", "", text)
    rank = re.match(r"(cheapest|least expensive|most expensive|lowest priced|highest priced) (?:available )?", text)
    if rank:
        text = text[rank.end():]
    code = re.fullmatch(r"(?:new )?(?:item|model|option)(?: id)?[: ]+[#]?(\d+)", text)
    if code:
        if code[1] != new:
            return False
        text = ""
    noun = r"(?:" + re.escape(_words(item["name"])) + r"|one|model|option|variant|version)"
    text = re.sub("^" + noun + r"(?:(?: with | in )(?:a |an )?|$)", "", text)
    text = re.sub(" " + noun + r" with ", " with ", text, count=1)
    text = re.sub(" " + noun + "$", "", text)
    stated = {}
    if text:
        # Permit both "blue, size 8" and "8-inch screen, blue". A shared
        # value must be qualified by its field, e.g. dial vs strap color.
        forms = {}
        for key, value in variants[new]["options"].items():
            k, v = _words(key), _words(value)
            if not all(re.fullmatch(r"[a-z0-9 ./+]{1,50}", x) for x in (k, v)):
                return False
            for form in (v, k + " " + v, k + ": " + v, v + " " + k, v + " of " + k):
                forms.setdefault(form, set()).add(key)
            if k.endswith(" size"):
                forms.setdefault(v + " " + k[:-5], set()).add(key)
        while text:
            form = next((f for f in sorted(forms, key=len, reverse=True)
                         if re.match(re.escape(f) + r"(?=[, ]|$)", text)), None)
            if not form or len(forms[form]) != 1:
                return False
            key, = forms[form]
            if key in stated:
                return False
            stated[key] = variants[new]["options"][key]
            text = text[len(form):]
            if text:
                join = re.match(r",? (?:and |with )?(?:a |an )?(?=\S)", text)
                if not join:
                    return False
                text = text[join.end():]
        options = {k: price for k, price in options.items()
                   if all(variants[k]["options"][field] == value for field, value in stated.items())}
    if rank:
        best = max if rank[1] in {"most expensive", "highest priced"} else min
        price = best(options.values(), default=None)
        return [k for k, value in options.items() if value == price] == [new]
    return bool(code or (stated and list(options) == [new]))


def _item_confirmed(body, row, board, *, profile=None, products=None, difference=None):
    args = row["args"]
    oid, items, new = args["order_id"], args["item_ids"], args["new_item_ids"]
    order = board.orders[oid]
    if not items or len(items) != len(new) or any(a == b for a, b in zip(items, new)):
        return False
    if profile is not None:
        body = _payment_readback(body, row, order, profile, difference)
    ref = re.escape(oid.casefold().lstrip("#"))
    body, qualified = re.subn(rf" (?:from|in|on) (?:order )?#?{ref}$", "", body)
    aliases = _names(board, oid, items, explicit_order=bool(qualified))
    for name in aliases:
        if body == f"changes to the {name} order":
            return True
        target = re.fullmatch(
            r"(?:(?:exchange|item change|modification)(?: request)? (?:of|for|to)|exchanging|changing)"
            rf" (?:the |my )?{re.escape(name)}(?: (?:for|to) (.+))?", body)
        if not target:
            continue
        if not target[1]:
            return True
        if len(items) != 1:
            return False
        item = next(i for i in order["items"] if i["item_id"] == items[0])
        if products is None:
            result = board.store.get_product_details(*board.session, item["product_id"])
            if not result.get("success"):
                return False
            product = result["product"]
        else:
            product = products[item["product_id"]]
        return _variant_readback(target[1], item, new[0], product)
    return False


def _item_evidence(row, board, profile):
    """Recheck the exact displayed snapshot, stock, signed cents and payment independently."""
    from agents.retail_catalog import _price

    store, args = board.store, row["args"]
    order = board.orders[row["order_id"]]
    expected = "pending" if row["kind"] == "modify_items" else "delivered"
    method = args["payment_method_id"]
    if (order["status"] != expected or method not in profile["payment_methods"]
            or row["payment_method_id"] != method or json.loads(row["args_json"]) != args
            or store.prepare_version(*board.session, row["kind"], args) != (board.owner, row["base_fingerprint"])):
        raise ValueError("stale item proposal")
    preview = json.loads(row["preview_json"])
    original = {item["item_id"]: item for item in order["items"]}
    if store._action_display(row["kind"], args, order, profile, preview, row["op_id"]) != row["display_text"]:
        raise ValueError("stale display")
    if row["kind"] == "return":
        total = sum(_price(original[k]["price"]) for k in args["item_ids"])
        if total != _price(preview["refund_amount"]) or total * 100 != row["amount_cents"]:
            raise ValueError("refund mismatch")
        return {}
    products, difference = {}, Decimal(0)
    for old, new in zip(args["item_ids"], args["new_item_ids"], strict=True):
        item = original[old]
        pid = item["product_id"]
        if pid not in products:
            result = store.get_product_details(*board.session, pid)
            if not result.get("success") or result["product"]["product_id"] != pid:
                raise ValueError("unverified product")
            products[pid] = result["product"]
        if products[pid]["name"] != item["name"] or old == new:
            raise ValueError("invalid replacement")
        variant = products[pid]["variants"][new]
        if variant["available"] is not True or variant.get("item_id", new) != new:
            raise ValueError("unavailable variant")
        difference += _price(variant["price"]) - _price(item["price"])
    if (Decimal(str(preview["price_difference"])) != difference
            or not store._catalog_matches(order, args, products, preview)):
        raise ValueError("stale display")
    return dict(profile=profile, products=products, difference=difference)


def _item_group(body, rows, board, profile):
    """Require one and only one complete assignment of all named operations."""
    evidence = {r["op_id"]: _item_evidence(r, board, profile) for r in rows}

    def matches(clause, row):
        clause = clause.removeprefix("the ")
        if row["kind"] == "return":
            return _return_confirmed(clause, row, board, profile)
        return _item_confirmed(clause, row, board, **evidence[row["op_id"]])

    if len(rows) == 1:
        return matches(body, rows[0])
    body = re.sub(r"^both (?:the )?", "", body)
    # A shared label must denote every operation, never a return plus an exchange.
    label = "return" if all(r["kind"] == "return" for r in rows) else "exchange"
    shared = re.match(label + r"s? (?:of|for) (?:both )?", body)
    if shared and len({r["kind"] == "return" for r in rows}) == 1:
        body = body[shared.end():]
    else:
        shared = None
    assignments = set()
    for split in re.finditer(r",? and ", body):
        clauses = [body[:split.start()], body[split.end():]]
        if shared:
            clauses = [label + " of " + re.sub(r"^(?:the )?" + label + " of ", "", s) for s in clauses]
        for first, second in (rows, rows[::-1]):
            if matches(clauses[0], first) and matches(clauses[1], second):
                assignments.add((first["op_id"], second["op_id"]))
    return len(assignments) == 1


def _repeated_preview(previous, row, turn, board):
    """A missed submission may have led to one complete re-display, never a carried approval."""
    store = board.store
    if turn != row["displayed_turn"] + 2:
        return False
    last = store.last_response_guard(*board.session)
    prior = store.confirmation_decision(*board.session, turn - 1, row["op_id"])
    if (last.get("turn") != turn - 1 or last.get("preview_repeated") is not True
            or not prior or prior["approved"] != 1 or prior["source"] != "classifier"
            or prior["category"] != "unconditional_approve"):
        return False
    history = store.visible_history(*board.session, full=True)
    return (bool(history) and history[-1] == dict(role="assistant", content=previous)
            and previous.count(row["display_text"]) == 1
            and set(re.findall(r"\bop-[a-z0-9_-]+", previous.casefold())) == {row["op_id"].casefold()})


def _address_confirmed(body, row, profile):
    if row["kind"] == "modify_user_address":
        return body in ("address change on my user profile", "address change on my profile",
                        "address update on my account")
    args = row["args"]
    fields = ("address1", "address2", "city", "state", "zip", "country")
    if not all(isinstance(args[k], str) and (args[k] or k == "address2") for k in fields):
        return False
    if all(profile["address"].get(k) == args[k] for k in fields):
        if body == "address change to my default address in " + _text(args["city"]):
            return True
    address = _text(", ".join(args[k] for k in fields if args[k]))
    return body in {"changing my address to " + address, "changing my shipping address to " + address}


def confirmed_group(message, previous, rows, decisions, board):
    """Only the entire freshly displayed group is eligible for this additional path.

    select_commits checks every classifier decision before calling this. Recheck
    the exact pending rows to avoid applying a reply to a revised or older group.
    """
    if (not enabled() or not getattr(board, "owner", None) or not getattr(board, "orders", None)
            or len(rows) not in (1, 2)
            or any(c in message for c in "?\r\n") or len(message) > 480):
        return False
    text = _text(message)
    prefix = _REQUEST.match(text)
    if not prefix:
        return False
    body = _TAIL.sub("", text[prefix.end():])
    if not body or re.search(r"\b(?:not|unless|if|wait|stop|except|only|instead|but|don't|never)\b", body):
        return False
    try:
        ids = {r["op_id"].casefold() for r in rows}
        kinds = {r["kind"] for r in rows}
        item_group = kinds <= _ITEM_KINDS | {"return"} and (len(rows) == 2 or bool(kinds & _ITEM_KINDS))
        repeated = (item_group and len(rows) == 1 and
                    _repeated_preview(previous, rows[0], decisions[rows[0]["op_id"]]["turn"], board))
        if (len(ids) != len(rows) or previous.casefold().count("operation id:") != len(rows)
                or (not repeated and Counter(re.findall(r"\bop-[a-z0-9_-]+", previous.casefold())) != Counter(ids))):
            return False
        for r in rows:
            d = decisions[r["op_id"]]
            if (d.get("source") != "classifier" or r["status"] != "displayed"
                    or d.get("op_id") != r["op_id"] or (not repeated and d.get("turn") != r["displayed_turn"] + 1)
                    or d.get("category") != "unconditional_approve" or not d.get("approved")
                    or r.get("superseded_by") or r.get("consumed_at") or not r.get("args")
                    or r["retail_user_id"] != board.owner or not r["display_text"]
                    or previous.count(r["display_text"]) != 1
                    or r["display_text"].splitlines()[1] != "Operation ID: " + r["op_id"]):
                return False
            if r["kind"] != "modify_user_address":
                if (r["args"]["order_id"] != r["order_id"]
                        or board.orders[r["order_id"]]["user_id"] != board.owner):
                    return False
        if (board.store.bound_user_id(*board.session) != board.owner
                or board.store.active_pending(*board.session) != list(rows)):
            return False
        if len({r["order_id"] for r in rows}) != len(rows):
            return False
        if item_group:
            store = board.store
            turn = store.current_turn(*board.session)
            for r in rows:
                recorded = store.confirmation_decision(*board.session, turn, r["op_id"])
                if (not recorded or recorded["source"] != "classifier" or recorded["approved"] != 1
                        or recorded["category"] != "unconditional_approve"
                        or decisions[r["op_id"]]["turn"] != turn):
                    return False
            lookup = store.get_user_details(*board.session)
            if (not lookup.get("success") or lookup["user"]["user_id"] != board.owner
                    or store.order_snapshot(*board.session, board.owner) != board.orders):
                return False
            return _item_group(body, rows, board, lookup["user"])
        if len(rows) == 2:
            if kinds == {"cancel"}:
                return bool(re.fullmatch(r"cancel(?:l)?ing both (?:pending )?orders|both order cancellations", body))
            return kinds == {"cancel", "return"} and bool(re.fullmatch(
                r"both (?:the )?(?:cancellation and (?:the )?return|return and (?:the )?cancellation)", body))
        row = rows[0]
        if row["kind"] == "cancel":
            ref = re.escape(row["order_id"].casefold().lstrip("#"))
            return bool(re.fullmatch(rf"cancel(?:l)?ing (?:order )?#?{ref}", body))
        lookup = board.store.get_user_details(*board.session)
        if not lookup.get("success") or lookup["user"]["user_id"] != board.owner:
            return False
        if row["kind"] == "return":
            return _return_confirmed(body, row, board, lookup["user"])
        if row["kind"] in ("modify_address", "modify_user_address"):
            return _address_confirmed(body, row, lookup["user"])
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, InvalidOperation,
            RuntimeError, StopIteration, sqlite3.Error):
        return False
    return False
