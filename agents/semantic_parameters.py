"""Ground catalogue parameters in customer turns and authenticated snapshots.

A model may nominate values for an existing request. It cannot change the
target of that request or authorize it. A destination is independent of the
scope decision: one literal can survive a question about which orders to edit.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.core.references import ids
from agents.semantic_address_scope import PROFILE_ORIGIN
from agents.semantic_plan import Address
from agents.core.planning.destinations import _address, _city, _code, _same, _unique, _UNSAFE, _STREET, _NAMES
from agents.core.planning.resolver import named
from agents.core.planning.world import proposals
from agents.core.planning.addresses import ADDRESS, COMPACT, compact_destination
from agents.core.planning.ledger import revise
from agents.core.planning.veto import quoted
from agents.core.planning.address_source import COPY, entries, location, resolve

PARAMETERS = """
For an address goal, also supply "destination":{"turn":3,"address":{"address1":"...","address2":"","city":"...","state":"...","zip":"..."}} for a literal address, or "destination":{"turn":3,"copy_from":"B"} for an explicitly requested copy from B. Use the customer_turns key where the NEW destination was given, even if different from source. Never invent fields or copy the current address from an agent statement. Omit destination if unknown. A request to keep an address/payment unchanged is NOT a goal.
"""


class Destination(BaseModel):
    model_config = ConfigDict(extra="forbid")
    turn: int = Field(strict=True, gt=0)
    address: Address | None = None
    copy_from: str = ""


_VETO = re.compile(
    r"\b(?:avoid|except|exclude|never|without|not|no need|don't|do not|ignore|leave|keep|unchanged|"
    r"rather than|instead of|unless|hypothetical|old|previous|currently|original|existing|on file|used to)\b",
    re.I,
)


def _origin(text):
    return bool(_VETO.search(text) or re.search(r"\bfrom\b", text, re.I))


def _target(world, target):
    if not target:
        return _address(world.user.get("address"))
    if world.orders.get(target, {}).get("status") == "pending":
        return entries(world).get(target)
    return None


def _streets(world, text):
    """Return only saved addresses identified by a street, never by a ZIP guess."""
    choices = {}
    for k, addr in [("profile", _target(world, "")), *entries(world).items()]:
        if not addr:
            continue
        street = re.sub(r"^\d+[a-z]?\s+", "", addr["address1"], flags=re.I)
        if street and re.search(r"(?<!\w)" + re.escape(street) + r"(?!\w)", text, re.I):
            choices[k] = addr
    return choices


def saved_address_question(world, text, target):
    """Distinguish saved addresses by reference, even when ZIP is withheld."""
    if not _target(world, target) or set(ids(text)) - entries(world).keys():
        return ""
    choices = _streets(world, text)
    labels = {}
    for key, addr in choices.items():
        labels.setdefault(tuple(sorted(addr.items())), f"{key} ({addr['address1']}, {addr['city']})")
    if len(labels) < 2:
        return ""
    return ("There are several saved destinations on that street. Which one should I copy for "
            f"{target or 'your profile'}? " + "; ".join(labels.values()) +
            ". Name the source order or profile without repeating the ZIP, or provide a different full address.")


def _excluded_scope(clause):
    """A standalone exclusion can narrow scope, never supply an address."""
    words = set(clause.casefold().replace("’", "'").replace(",", " ").split())
    if not words & {"profile", "account"} and not {"other", "orders"} <= words:
        return False
    if "orders" in words and "other" not in words:
        return False
    if not re.search(r"\b(?:don't|do not|no need)\b", clause, re.I):
        return False
    return words <= {
        "i", "my", "the", "any", "to", "at", "time", "this", "now", "please", "and", "or",
        "don't", "do", "not", "no", "need", "want", "make", "changes", "change", "update", "modify",
        "profile", "account", "other", "pending", "orders",
    }


def _profile_destination(world, text, target):
    """Check a directed copy. Match each optional location to its own snapshot."""
    if not target or quoted(text) or ids(text) != (target,):
        return None
    current, profile = _target(world, target), _target(world, "")
    if not current or not profile or _same(current, profile):
        return None
    clauses = [s.strip() for s in re.split(r"[.!?;]+", text.casefold().replace("’", "'")) if s.strip()]
    if not clauses or not PROFILE_ORIGIN.search(clauses[0]):
        return None
    # An explicit exclusion of other orders or of the profile cannot expand
    # the scope. A correction, a condition, or a reference to this order can.
    if not all(_excluded_scope(clause) for clause in clauses[1:]):
        return None
    instruction = clauses[0]
    if _UNSAFE.search(instruction) or _VETO.search(instruction) or "address" not in instruction.split():
        return None
    parts = PROFILE_ORIGIN.split(instruction)
    if len(parts) != 2 or not re.search(r"\b(?:use|copy)\b", parts[0]):
        return None
    # A source or old-address qualifier must be a complete known label.
    # Strip syntax and the exact target handle, never arbitrary user values.
    def matches(fragment, address, syntax):
        fragment = fragment.replace(target.casefold(), " ")
        words = fragment.replace(",", " ").split()
        label = " ".join(w for w in words if w not in syntax)
        city = address["city"].casefold()
        state = address["state"].casefold()
        return label in ("", city, city + " " + state)

    shared = {"order", "for", "the", "my", "shipping", "delivery", "address"}
    if (not matches(parts[0], profile, shared | {"use", "copy", "please", "i", "would", "like", "to"})
            or not matches(parts[1], current, shared | {"to", "replace", "current"})):
        return None
    if (parts[1].strip() and "replace" not in parts[1].split()
            and not re.fullmatch(r"\s*for (?:order )?#?w\d+\s*", parts[1])):
        return None
    return dict(profile)


def saved_destination(world, text, target):
    if PROFILE_ORIGIN.search(text):
        return _profile_destination(world, text, target)
    current = _target(world, target)
    source = entries(world)
    text = re.sub(r"(?<=[.!?])\s+(?:There are|I (?:have|need)) no other (?:pending )?"
                  r"orders?(?: or profile updates?)?(?: I need)?(?: at this time)?[.! ]*$", "", text, flags=re.I)
    if (not current or not text or quoted(text) or _UNSAFE.search(text)
            or _VETO.search(text) or set(ids(text)) - source.keys()):
        return None
    explicit = COPY.findall(text)
    if explicit:
        if len(explicit) != 1 or re.search(r"\bfrom\b", COPY.sub("", text), re.I):
            return None
        key = "#" + explicit[0].upper().lstrip("#")
        if key == target or key not in source or set(ids(text)) - {target, key}:
            return None
        dest = source[key]
        if _same(current, dest):
            return None
        # An order handle must agree with every supplied destination qualifier.
        if any(_city(text, a) and a["city"] != dest["city"] for a in source.values()):
            return None
        if re.search(_STREET, text, re.I) and dest["address1"].casefold() not in text.casefold():
            return None
        if set(re.findall(r"(?<!\w)\d{5}\b", text)) - {dest["zip"]}:
            return None
        if re.search(r"\b(?:suite|apt|unit|apartment)\b", text, re.I) and (
                not dest["address2"] or dest["address2"].casefold() not in text.casefold()):
            return None
        return dict(dest)
    if set(ids(text)) - {target} or _origin(text):
        return None
    # Match the entire destination phrase, not a street or city anywhere
    # in the turn. An unknown qualifier must never be silently discarded.
    choices = []
    for a in [*source.values(), _target(world, "")]:
        if not a:
            continue
        street = re.sub(r"^\d+[a-z]?\s+", "", a["address1"], flags=re.I)
        city = re.escape(a["city"])
        place = rf"(?:{city}|{re.escape(street)})(?:, {re.escape(a['state'])})?"
        if re.search(rf"\b(?:to|use|copy) (?:my |the )?(?:saved )?{place} address"
                     rf"(?: in {city})?(?: instead)?[.!? ]*$", text, re.I):
            choices.append(a)
    dest = _unique(choices)
    return dict(dest) if dest and not _same(current, dest) else None


def _literal(text, current):
    """Extract exactly one complete new address without using an origin clause."""
    choices = []
    for clause in re.split(r"(?<=[.!?;])\s+", text):
        if quoted(clause) or _UNSAFE.search(clause):
            continue
        if _origin(clause):
            continue
        if found := compact_destination([clause], current):
            choices.append(found)
    return _unique(choices)


def _verified(fields, text, current):
    if not fields or not fields.address1 or not fields.zip or not fields.city or not fields.state:
        return None
    raw = fields.model_dump()
    raw["country"] = raw["country"] or "USA"
    if not _address(raw) or _code(raw["state"]) not in _NAMES:
        return None
    # Require an ordered, contiguous quote. Never assemble a destination out
    # of independent fragments of a current address and a requested address.
    actual = _literal(text, current)
    if actual and _same(actual, raw):
        return actual
    # Compact parser supports a finite street suffix vocabulary. For other
    # streets require an exact contiguous customer literal including the unit.
    if list(COMPACT.finditer(text)) or _UNSAFE.search(text) or _origin(text):
        return None
    if not re.fullmatch(r"\d+\w? [\w.' -]{2,72}", fields.address1):
        return None
    quote = ", ".join(x for x in (fields.address1, fields.address2, fields.city, fields.state, fields.zip) if x)
    if text.count(quote) != 1 or not re.search(r"\b(?:to|new address is|correct address is)\s*$",
                                               text.split(quote)[0], re.I):
        return None
    raw["state"] = _code(fields.state)
    return raw


def _proposal(world, plan, t, answer):
    for row in proposals(answer):
        if row.get("action") != t.action or not row.get("destination"):
            continue
        if t.order and world.order_id(row.get("order")) != t.order:
            continue
        if not t.order and row.get("order") not in ("profile", ""):
            continue
        try:
            slot = Destination.model_validate(row["destination"])
        except ValidationError:
            continue
        if bool(slot.address) == bool(slot.copy_from):
            continue
        text = plan.evidence.get(str(slot.turn), "")
        if (not text or quoted(text)
                or set(ids(text)) - world.orders.keys()):
            continue
        if slot.turn != len(plan.evidence):
            # A slot may precede the target by exactly one customer turn.
            # Do not mine older replies, revisions or earlier transactions.
            last = plan.evidence[str(len(plan.evidence))]
            if (not t.order or slot.turn != len(plan.evidence)-1 or set(ids(last)) != {t.order}
                    or ids(text) or not re.fullmatch(
                        r"(?:for |just |only )?(?:order )?#?W\d{5,12}[.! ]*", last.strip(), re.I)
                    or not re.search(r"\b(?:correct|new) address\b", text, re.I)):
                continue
        if slot.copy_from:
            key = world.order_id(slot.copy_from)
            if not key or key not in ids(text) or key == t.order or not COPY.search(text):
                continue
            value = saved_destination(world, text, t.order)
            if value and value == entries(world).get(key):
                return value, slot.turn
        elif not set(ids(text)) - {t.order} and (value := _verified(slot.address, text, location(world, t))):
            return value, slot.turn
    return None, None


def address_choice(text):
    return bool(re.search(r"\b(?:should I|which|whether|do you recommend)\b.{0,180}\bor\b.{0,80}\b(?:orders?|profile|account)\b", text, re.I))


def item_choice(world, task, answer, message):
    """A unique model handle can resolve a compound noun on a named return.

    Require the noun from the purchased item's title as a suffix of the
    requested object, plus a unique matching unit on the specified order.
    Never overwrite an existing selection or infer a quantity.
    """
    if (task.action != "return" or task.items or task.item_answer or task.operation
            or set(ids(message)) != {task.order} or task.order not in world.orders
            or quoted(message) or _UNSAFE.search(message) or _VETO.search(message.replace("’", "'"))
            or re.search(r"\b(?:not|no longer|except|another|also|and|both|all|instead|keep|only one)\b",
                         message, re.I)):
        return ""
    hits = re.findall(r"\breturn (?:my |the )?([a-z]{7,})(?= (?:from|on|in|I|that|which)\b)", message, re.I)
    if len(hits) != 1:
        return ""
    rows = world.orders[task.order]["items"]
    word = hits[0].casefold()
    matches = [x for x in rows if (noun := x["name"].split()[-1].casefold())
               and len(noun) >= 5 and word.endswith(noun)]
    if len(matches) != 1 or any(named(x, message) for x in rows if x not in matches):
        return ""
    goals = [g.get("items") for g in proposals(answer)
             if g.get("action") == task.action and world.order_id(g.get("order")) == task.order]
    if len(goals) != 1 or not isinstance(goals[0], list) or len(goals[0]) != 1:
        return ""
    chosen = world.item_id(goals[0][0], task.order)
    return chosen if chosen == matches[0]["item_id"] else ""


def hydrate(plan, world, answer, message, audit):
    """Carry grounded slots into active drafts. Do not create operations here."""
    now = len(plan.evidence)
    if not now or quoted(message) or set(ids(message)) - world.orders.keys():
        return
    # The catalogue may propose a profile edit from the noun in an exclusion.
    # Retire only a newly inferred draft with no positive profile evidence.
    profile = [s.strip() for s in re.split(r"[.!?;]+", message.casefold().replace("’", "'"))
               if re.search(r"\b(?:profile|account)\b", s)]
    for t in plan.active():
        if t.action == "modify_user_address" and t.source == now and not t.operation and profile:
            if all(_excluded_scope(re.sub(r"\b(profile|account) address\b", r"\1", s)) for s in profile):
                t.state, t.changed = "revised", now
                audit["profile_excluded"] = True
                continue
        if sku := item_choice(world, t, answer, message):
            t.items = t.item_answer = [sku]
            t.link(now, message)
            audit["item_grounded"] = True
        if t.action not in ADDRESS or t.operation or not (current := location(world, t)):
            continue
        linked = t.source == now or str(now) in t.facts or (plan.slot == "address" and plan.focus == t.key)
        if not linked:
            continue
        # A correction or a different answer supersedes any older slot.
        if t.destination and t.destination.startswith(("bound:", "scope:", "copy:")):
            t.destination, t.address = "", {}
        if address_choice(message):
            addr = _literal(message, current)
            if addr and not _same(addr, current):
                t.address, t.destination = addr, f"scope:{now}"
                audit["destination_scope_pending"] = True
            continue
        found, source = _proposal(world, plan, t, answer)
        if found:
            audit["destination_grounded"] = True
        else:
            found = saved_destination(world, message, t.order)
        if found and not _same(found, current):
            origin = "copy" if COPY.search(message) or PROFILE_ORIGIN.search(message) else "bound"
            t.address, t.destination = found, f"{origin}:{source or now}"
            t.link(now, message)


def draft_address(world, task, lines):
    current = location(world, task)
    if task.destination.startswith("copy:"):
        evidence = task.facts.get(task.destination.split(":")[1], "")
        fresh = saved_destination(world, evidence, task.order)
        return fresh if fresh and fresh == task.address else None
    if current and task.destination.startswith("bound:") and _address(task.address):
        if not _same(task.address, current):
            return dict(task.address)
    if lines and (COPY.search(lines[-1]) or PROFILE_ORIGIN.search(lines[-1])):
        return saved_destination(world, lines[-1], task.order)
    if current and lines:
        message = lines[-1]
        if COMPACT.search(message) and _origin(message) and not _literal(message, current):
            return None
        if (_streets(world, message) and not re.search(_STREET, message, re.I)
                and not COMPACT.search(message)):
            return saved_destination(world, message, task.order)
    return resolve(world, task, lines)


def profile_exception(message, world):
    """A profile exclusion is not a cancellation of a shipping instruction.

    Resolve one explicit pending order plus one unambiguous saved destination,
    or leave the complete message to the normal clarification path.
    """
    if (quoted(message) or len(set(ids(message))) != 1
            or re.search(r"\b(?:unless|hold off|wait|except|if|never|rather than|maybe|instead of)\b", message, re.I)):
        return None
    match = re.search(r"\bI (?:don't|do not) (?:want to )?(?:change|update|modify) "
                      r"(?:my |the )?(?:profile|account|default) address(?: itself)?,? but ", message, re.I)
    if not match:
        return None
    rest = message[match.end():]
    if re.search(r"\b(?:not|don't|ignore|stop|avoid|never|withdraw|hold off)\b", rest, re.I):
        return None
    key = ids(message)[0]
    if not re.search(r"\b(?:send|sent|ship|shipped|redirect|deliver|delivered) to\b", rest, re.I):
        return None
    address = saved_destination(world, re.split(r"[.?!]\s", rest, 1)[0], key)
    if not address:
        return None
    return key, address, message[:match.start()] + rest


def keep_preflight(plan, message):
    """No additional changes requested during the pre-lock review."""
    if plan.slot != "preflight" or quoted(message):
        return False
    task = next((t for t in plan.active() if t.key == plan.focus and t.action == "modify_items"), None)
    if not task or set(ids(message)) - {task.order}:
        return False
    text = message.replace("’", "'").strip()
    if not re.fullmatch(
        r"(?:no[,!. ]+)?I (?:do not|don't) (?:need|want) to change (?:the |my )?"
        r"(?:shipping |delivery )?address(?: (?:or|and) (?:the |my )?payment(?: method)?)?"
        r"(?: for (?:this|that|the|my) order| for order #?W\d{5,12})?[.! ]*"
        r"(?:(?:I'd like to |I want to |please )?keep (?:the |my )?(?:current |same )?address(?: for now)?[. ]*)?",
        text, re.I):
        return False
    if any(t.order == task.order and t.action in ADDRESS | {"modify_payment"} for t in plan.active()):
        return False
    if task.order not in plan.reviewed:
        plan.reviewed.append(task.order)
    return True


def clarify_scope(plan, world, message):
    """Only use a closed, unambiguous target selection to bind a prior literal."""
    waiting = [t for t in plan.active() if t.action in ADDRESS and t.destination.startswith("scope:")]
    if not waiting or plan.slot != "address" or quoted(message):
        return False
    if not re.fullmatch(
        r"(?:yes[, ]+)?(?:please )?(?:update |change |apply (?:it )?to |use (?:it )?for )?"
        r"(?:(?:all|both)(?: of)? (?:the |my )?(?:pending )?orders|(?:just |only )?(?:order )?#?W\d{5,12})"
        r"(?: (?:and|plus) (?:my |the )?(?:profile|account|default)(?: address)?(?: too)?)?[!. ]*",
        message.strip(), re.I):
        return False
    selected = set(ids(message))
    pending = {k for k, o in world.orders.items() if o["status"] == "pending"}
    if not selected:
        if re.search(r"\bboth\b", message, re.I) and len(pending) != 2:
            return False
        selected = pending
    if not selected or selected - pending:
        return False
    if re.search(r"\b(?:profile|account|default)\b", message, re.I):
        selected.add("")
    address = _unique([t.address for t in waiting if _address(t.address)])
    if not address or len({t.destination for t in waiting}) != 1:
        return False
    source = waiting[0].destination.split(":")[1]
    original = _literal(plan.evidence.get(source, ""), address)
    if not original or not _same(original, address):
        return False
    # Avoid changing other unresolved edits with a different destination.
    drafts = [t for t in plan.active() if t.action in ADDRESS]
    if any(t.address and not _same(t.address, address) for t in drafts):
        return False
    if any(t.action in ADDRESS and t.order in selected and
           t.state in {"done", "waiting", "withdrawn", "stale", "revised"} for t in plan.tasks):
        return False
    now = len(plan.evidence) + 1
    for order in sorted(selected - {t.order for t in drafts}):
        draft = revise(plan, "modify_address" if order else "modify_user_address", order, now, message, [])
        if draft:
            drafts.append(draft)
    for t in drafts:
        if t.order not in selected:
            if t in waiting:
                t.state, t.changed = "withdrawn", now
            continue
        t.address, t.destination = dict(address), "bound:" + source
        t.link(now, message)
    return True
