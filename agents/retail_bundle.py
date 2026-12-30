"""Resolve customer-specified lines as a group, before any one-shot order operation."""
from collections import Counter
import re

from agents.retail_agenda import history, mentions
from agents.retail_service_v2 import ids

_EDIT = re.compile(r"\b(?:swap|replac\w*|modif\w*|upgrad\w*|switch|chang\w*|exchang\w*)\b", re.I)
_REVERSAL = re.compile(r"\b(?:forget|only|just|instead|keep|exclude|except|no longer|not|don't|"
                       r"ignore|never mind|cancel|wait|hold off|leave)\b", re.I)
_MULTI = re.compile(r"\b(?:both|all (?:of )?(?:my |the )?(?:items|products)|everything|"
                    r"(?:two|three|four|2|3|4) (?:different )?(?:items|products))\b", re.I)


def overview(req, board):
    """Offer verified, relevant choices after authentication. Never choose between lookalikes."""
    if not board.owner or not board.orders or req.retail_pending:
        return
    request = " ".join(history(req, board).values())[-1500:]
    if not (_EDIT.search(request) or re.search(r"\b(?:return\w*|cancel\w*|send back)\b", request, re.I)):
        return
    if re.search(r"\b(?:shipping|address|payment method|delivery location)\b", request, re.I) and not re.search(
            r"\b(?:cancel\w*|return\w*|exchange\w*|swap|upgrade)\b", request, re.I):
        return
    if re.search(r"\b(?:wait|stop|never mind|no longer|forget|on behalf|don't (?:want|proceed)|"
                 r"my (?:friend|wife|husband)'?s?|someone else|human|supervisor)\b", request, re.I):
        return
    if re.search(r"\b(?:how (?:much|many)|tracking|what (?:is|was) the price|total price)\b", request, re.I):
        return
    lines = []
    named = set(ids(request))
    for oid, order in board.orders.items():
        if named and oid not in named:
            continue
        for item in order["items"]:
            if not mentions(item, request):
                continue
            opts = ", ".join(str(v) for v in (item.get("options") or {}).values())
            line = f"{oid} ({order['status']}) — {item['name']}, item {item['item_id']}"
            if opts:
                line += " (" + opts + ")"
            lines.append(line)
    if not lines and not named and re.search(
            r"\b(?:return|send back|exchange|swap)\b.{0,42}\b(?:orders?|items?|products?|purchases?)\b",
            request, re.I):
        lines = [f"{k} (delivered) — " + ", ".join(i["name"] for i in o["items"])
                 for k, o in board.orders.items() if o["status"] == "delivered"]
    if not lines and not named and re.search(
            r"\b(?:my orders|pending orders|some orders|multiple orders|several orders|"
            r"my (?:current )?items|two items|a few (?:changes|upgrades))\b", request, re.I):
        lines = [f"{k} ({o['status']}) — " + ", ".join(i["name"] for i in o["items"])
                 for k, o in board.orders.items() if o["status"] in {"pending", "delivered"}]
    if not lines or len(lines) > 10 or len("".join(lines)) > 1250:
        return
    ask = ("Which items and changes should I include? Please give the desired options, "
           "not catalog IDs. All item changes for one order need to be grouped together.")
    if re.search(r"\b(?:return|send back)\b", request, re.I) and not _EDIT.search(request):
        ask = ("Which delivered items should I include? For each return, I can check the original "
               "payment method or an existing gift card.")
    if re.search(r"\bcancel\w*\b", request, re.I) and not _EDIT.search(request):
        ask = ('Which entire pending orders do you want to cancel? For each, is the reason '
               '"ordered by mistake" or "no longer needed"?')
    return "I found these matches in your account:\n" + "\n".join(lines) + "\n" + ask


def scope(orders, utterances):
    """Return coverage requirements, never a list of authorized items.

    The customer may refine a previously requested group over several messages.
    Require explicit narrowing before dropping one of the requested lines.
    """
    groups = {}
    for oid, order in orders.items():
        lines = order["items"]
        if len(lines) < 2 or order["status"] not in {"pending", "delivered"}:
            continue
        active, accumulated, minimum = None, {}, {}
        for message in utterances.values():
            # "Order X. Exchange two items. The first is ... The second is ..."
            # Preserve the count even before we know both item IDs.
            refs = set(ids(message))
            selected = [i for i in lines if mentions(i, message)]
            numbered = re.search(r"\b(return|exchange|swap|modify|change|replace|send back)\s+"
                                  r"(?:(?:both|all) of |the |these |my )?(both|two|three|four|[234])"
                                  r"\s+(?:different )?(?:items|products)\b", message, re.I)
            if (numbered and (refs == {oid} or (not refs and len(selected) >= 2))
                    and not re.search(r"\b(?:not|never|don't|if|unless|wait|no longer)\b", message, re.I)):
                n = {"both":2,"two":2,"three":3,"four":4}.get(numbered[2].lower())
                n = n or int(numbered[2])
                verb = numbered[1].lower()
                k = ("return" if verb in {"return", "send back"} else
                     "exchange" if order["status"] == "delivered" else "modify_items")
                minimum[k] = n
                if len(selected) == n and len({i["name"] for i in selected}) == n:
                    accumulated.setdefault(k, set()).update(i["item_id"] for i in selected)
                active = (k, [i for i in lines if i["item_id"] in accumulated.get(k, ())], n)
            for part in re.split(r"[.!?;\n]+", message.replace("’", "'")):
                named = set(ids(part))
                if named and named != {oid}:
                    continue
                change = _EDIT.search(part)
                refund = re.search(r"\b(?:return\w*|send back)\b", part, re.I)
                if not (change or refund) or (change and refund):
                    continue
                kind = ("return" if refund else "exchange" if order["status"] == "delivered" else "modify_items")
                if re.search(r"\b(?:payment method|change my address|what if|might|hypothetical|unless)\b", part, re.I):
                    continue
                selected = [i for i in lines if mentions(i, part)]
                if not named and not selected:
                    continue
                if re.search(r"\b(?:only|just)\b.{0,26}\b(?:one|this|the|my)\b", part, re.I) and len(selected) == 1:
                    active = None
                    accumulated.clear()
                    minimum.clear()
                    continue
                if _REVERSAL.search(part):
                    continue
                if (not selected and named and _MULTI.search(part) and
                        (kind not in minimum or minimum[kind] == len(lines))):
                    selected = lines
                if not selected or (len(selected) > 1 and len({i["name"] for i in selected}) == 1
                                    and not _MULTI.search(part)):
                    continue
                if not named and len(selected) == 1 and any(
                        k != oid and any(mentions(i, part) for i in o["items"]) for k, o in orders.items()):
                    continue
                accumulated.setdefault(kind, set()).update(i["item_id"] for i in selected)
                intended = [i for i in lines if i["item_id"] in accumulated[kind]]
                if len(intended) >= 2 or kind in minimum:
                    active = (kind, intended, minimum.get(kind, 0))
        if active:
            groups[oid] = active
    return groups


def incomplete(groups, kind, args):
    if not isinstance(args.get("order_id"), str):
        return
    pair = groups.get(args.get("order_id"))
    if pair and kind in {"exchange", "modify_items", "return"}:
        expected, lines, minimum = pair
        incoming = args.get("item_ids")
        if not isinstance(incoming, list) or not all(isinstance(i, str) for i in incoming):
            return "Check the item list before preparing this change."
        if kind == expected and ((minimum and len(incoming) != max(minimum,len(lines))) or
                                 Counter(i["item_id"] for i in lines) - Counter(incoming)):
            if not lines:
                return (f'You mentioned {minimum} items for {args["order_id"]}. '
                        "Please list them together so I can review all the changes at once.")
            return ("Please review the entire item list for " + args["order_id"] + " together: "
                    + ", ".join(f"{i['name']} ({i['item_id']})" for i in lines)
                    + ". This order permits a single request. What should happen to each item? "
                    "If you now want only one, please specify which one.")


def variant_reply(board, message, previous):
    """Offer checked replacements when a customer cannot supply a replacement identifier."""
    if (board.route not in {"model", "item_lookup"} or not board.choices or
            re.search(r"\b(?:if|unless|except|return|cancel|refund|tracking|address|payment|"
                      r"no longer|never mind|already|wait|stop|instead of)\b", message, re.I)):
        return
    if not (_EDIT.search(message) or re.search(r"\b(?:item id|options|variants?|models?|alternatives?)\b",
                                              message, re.I)):
        return
    refs = set(ids(message))
    if not refs:
        refs = {key for key, order in board.orders.items() if any(
            re.search(r"\b" + re.escape(i["item_id"]) + r"\b", message) for i in order["items"])}
    matches = [(k, v) for k, v in board.choices.items() if (not refs or k in refs)
               and "new_item_id=" in v]
    if len(matches) != 1:
        return
    key, details = matches[0]
    if details.count("old_item_id=") != 1 or key in getattr(board, "groups", {}):
        return
    old = re.search(r"^(.+) old_item_id=(\d+) order price=\$(\d+\.\d{2})\.", details, re.M)
    if not old:
        return
    if any(mentions(i, message) for o in board.orders.values() for i in o["items"]) and not any(
            mentions(i, message) and i["item_id"] == old[2] for i in board.orders[key]["items"]):
        return
    options = re.findall(r"^new_item_id=(\d+) \$(\d+\.\d{2}) \(delta ([+-]\d+\.\d{2})\) (.+)$",
                         details, re.M)
    if not options or any(code in previous or code in message for code, *_ in options):
        return
    status = board.orders[key]["status"]
    action = "an exchange" if status == "delivered" else "an item change before shipping"
    return (f"For {old[1]} {old[2]} on {key} ({status}, paid " + "$" + old[3] +
            f"), I can check {action}. Here are in-stock options:\n" +
            "\n".join(f"- {code}: {spec}, price " + "$" + amount + " (difference " + delta + " USD)"
                      for code, amount, delta, spec in options) +
            "\nWhich option meets your requirements? Please include any other item changes on this "
            "order and your preferred payment method for the difference.")
