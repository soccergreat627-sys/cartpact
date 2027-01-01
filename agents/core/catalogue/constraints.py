"""Occurrence-scoped catalogue constraints for item changes and exchanges.

Only user clauses, authenticated purchase lines and current same-product stock
enter this solver. Its output is a set of preview arguments, never consent.
"""

from __future__ import annotations

from collections import Counter
from copy import copy, deepcopy
from decimal import Decimal
import re
from types import SimpleNamespace

from agents.core.catalogue import replacements as base
from agents.retail_service_v2 import ids as order_ids
from agents.core.planning.slots import Need
from agents.core.catalogue.inventory import _ERRORS, _equal, _ordered

select_offered = base.select_offered
__all__ = ["replacements", "select_offered"]

_SEGMENT = re.compile(
    r"\s+(?=(?:(?:first|second|third|fourth|fifth|last)(?:ly)?|next|finally),\s+|"
    r"(?:i(?:'m| am)? (?:also )?(?:want|need|would like|hope|hoping) to|i'd (?:also )?like to|please)"
    r" (?:exchange|swap|modify|change|replace|upgrade|return|cancel)\b|"
    r"(?:i (?:don't|do not) need|if (?:there|none|neither|that|those))\b)",
    re.I,
)
_COMMON = re.compile(r"\b(?:both|every|each|all|their (?:cheapest|most expensive))\b", re.I)
_SOURCE = re.compile(
    r"\b(?:exchange|change|replace|modify|swap|trade|switch)\s+(.{1,125}?)\s+(?:for|to|with)\s+", re.I
)
_RELATIVE = re.compile(r"\b(\d+(?:\.\d+)?)\s+(more|fewer|less)\s+([a-z]+)\b", re.I)
_ORDERED_PREFERENCE = re.compile(
    r"\b(?:prefer\w*|first choice|last choice|if not|otherwise|if possible|if available|"
    r"if (?:neither|none|those|that)|as a fallback|in order of preference)\b",
    re.I,
)
_NEXT = re.compile(r"\b(?:slightly|a little|one step|just a bit|next|one size)\b", re.I)


def _restore(lines, rows, board=None):
    """Restore independent noun phrases even if the planner joined sentences."""
    anchors = "|".join(base._aliases(row).pattern for row in rows)
    noun = r"(?:(?:the|my|a|an) )?(?:new |current |other )?(?:" + anchors + r")"
    headers = re.compile(r"\s+(?=(?:as )?for " + noun + r"(?:\s*[,.;:]|\s+i\b))", re.I)
    coordinated = re.compile(
        r"\s+(?:and|then|plus)\s+(?=" + noun + r"\s+(?:for|to|with|that|should|needs?)\b)", re.I
    )
    known = {r["product_id"]: r["name"] for r in rows}
    if board:
        for order in board.orders.values():
            if order.get("user_id") == board.owner:
                known.update(
                    {
                        r["product_id"]: r["name"]
                        for r in order["items"]
                        if r.get("product_id") and r.get("name")
                    }
                )
    nouns = Counter(base._canon(name).split()[-1] for name in known.values())
    short = {
        base._canon(name).split()[-1]: name
        for name in known.values()
        if len(base._canon(name).split()[-1]) <= 3 and nouns[base._canon(name).split()[-1]] == 1
    }
    result = []
    for line in lines:
        text = _SEGMENT.sub(". ", line.replace("’", "'"))
        for word, name in short.items():
            text = re.sub(
                r"\b((?:the|my|a|an) (?:new |current )?)" + re.escape(word) + r"\b",
                lambda m: m[1] + name,
                text,
                flags=re.I,
            )
        text = headers.sub(". ", text)
        if not base._SHARED_SPEC.search(line):
            text = coordinated.sub(". ", text)
        if len({r["product_id"] for r in rows}) < len(rows):
            text = re.sub(
                r"\s+(?:and|then)\s+(?=(?:exchange|change|replace|modify|swap)\b)", ". ", text, flags=re.I
            )
            if (
                len(rows) == 2
                and rows[0]["item_id"] == rows[1]["item_id"]
                and re.search(r"\bthe other\b", text, re.I)
            ):
                text = re.sub(
                    r"\b(?:for )?one (?=(?:should|in|with|to|to be|must)\b)",
                    "first one ",
                    text,
                    count=1,
                    flags=re.I,
                )
                text = re.sub(r"(?:\s+and )?\bthe other\b", ". second one", text, flags=re.I)
        result.append(text)
    return result


def _source_line(piece, rows, positions):
    """Use the *old* color, size, etc. only as a selector, never as a target."""
    m = _SOURCE.search(piece)
    if not m:
        return None
    source = base._canon(m[1])
    direct = [
        n
        for n in positions
        if re.search(r"(?<!\w)" + re.escape(rows[n]["item_id"].casefold()) + r"(?!\w)", source)
    ]
    if len(direct) == 1:
        return direct[0]
    possible = set(positions)
    for key in rows[positions[0]]["options"]:
        matches = {n for n in positions if base._match(source, key, rows[n]["options"][key])}
        if matches:
            possible &= matches
    return next(iter(possible)) if len(possible) == 1 else None


def _duplicates(lines, rows):
    """Translate only uniquely identified duplicate lines to explicit ordinals."""
    families = Counter(row["product_id"] for row in rows)
    if max(families.values()) < 2:
        return lines
    output = []
    for line in lines:
        rebuilt = []
        for piece in base._SPLIT.split(line):
            if not piece:
                continue
            positions = sorted(base._mentions(piece, rows))
            if (
                len(positions) > 1
                and len({rows[n]["product_id"] for n in positions}) == 1
                and not _COMMON.search(piece)
            ):
                pos = _source_line(piece, rows, positions)
                if pos is not None and positions.index(pos) < len(base._ORDINALS):
                    piece = base._ORDINALS[positions.index(pos)] + " " + piece
            rebuilt.append(piece)
        output.append(". ".join(rebuilt))
    return output


def _limit_text(s):
    # Keep strict and inclusive limits distinct. An explicit correction is
    # still handled by the ordinary turn-by-turn budget parser.
    s = re.sub(
        r"\b(?:not (?:be |cost )?more expensive than (?:my|the|this) (?:current|original) (?:one|item|model)|"
        r"(?:at )?(?:the )?same price or (?:cheaper|lower|less)|"
        r"(?:can't|cannot|won't|don't want to) pay (?:anything |any )?extra)\b",
        "no extra cost",
        s,
        flags=re.I,
    )
    s = re.sub(
        r"\b(?:doesn't exceed|does not exceed|(?:must |should )?not exceed|no higher than|"
        r"(?:can't|cannot|won't) (?:spend|pay) more than|at or below)\s+(?=(?:USD\s*|\$)\d)",
        "at most ",
        s,
        flags=re.I,
    )
    return s


def _subject_issue(order, rows, lines):
    """Reject a stale product selection. This solver may not retarget the order."""
    for row in rows:
        alias = base._aliases(row)
        same = [it for it in order["items"] if it["product_id"] == row["product_id"]]
        requested = {it["item_id"] for it in rows if it["product_id"] == row["product_id"]}
        keep = re.compile(
            r"\b(?:keep|leave) (?:the |my |this )?" + alias.pattern + r"\s+(?:as is|alone|unchanged)\b",
            re.I,
        )
        for line in reversed(lines):
            if not alias.search(line):
                continue
            if keep.search(line):
                return Need(
                    "items", f'You asked to keep the {row["name"]}. Which other items should I change?'
                )
            if len(same) > 1 and len(requested) == 1:
                for piece in base._SPLIT.split(line):
                    if not alias.search(piece):
                        continue
                    n = _source_line(piece, same, list(range(len(same))))
                    if n is not None and same[n]["item_id"] not in requested:
                        return Need(
                            "items",
                            f'Which original {row["name"]} should I replace? Please specify its current attributes.',
                        )
            if re.search(r"\b(?:exchange|swap|change|modify|replace|upgrade)\b", line, re.I):
                break
    return None


def _absolute(item, parts):
    """Resolve count deltas against the purchase, not the last proposed SKU."""
    exact = {}
    labels = {base._canon(k): k for k in item["options"]}

    def convert(m):
        field = labels.get(base._canon(m[3]))
        if not field or not str(item["options"][field]).isdigit():
            return m[0]
        target = Decimal(item["options"][field]) + Decimal(m[1]) * (1 if m[2].lower() == "more" else -1)
        if target <= 0 or target != int(target):
            raise ValueError("The requested count must be a positive whole number.")
        exact[field] = str(int(target))
        return f"{int(target)} {field}"

    return [_RELATIVE.sub(convert, _limit_text(part)) for part in parts], exact


def _snapshot(board):
    """One read per product within a turn. Every access still checks ownership."""
    products = {}

    def product(*args):
        if args not in products:
            products[args] = board.store.get_product_details(*args)
        return products[args]

    reader = SimpleNamespace(bound_user_id=board.store.bound_user_id, get_product_details=product)
    return SimpleNamespace(owner=board.owner, orders=board.orders, session=board.session, store=reader)


def _lexical_aliases(parts, vocab):
    """Recognize a singular option name and short forms of an adapter type."""
    result = list(parts)
    for values in vocab.values():
        for raw in sorted(values):
            value = base._canon(raw)
            if re.fullmatch(r"[a-z]{4,}s", value) and not value.endswith(("ss", "us")):
                short = value[:-1]
            elif re.fullmatch(r"[a-z]{2,4} adapter", value):
                short = value.split()[0]
            else:
                continue
            if any(base._canon(v) == short for v in values):
                continue
            pattern = r"\b" + re.escape(short) + r"\b" + (r"(?!\s+adapter)" if " " in value else "")
            result = [re.sub(pattern, value, p, flags=re.I) for p in result]
    return result


def _preferences(parts, vocab):
    """Recognize ordered alternatives only with evidence of a priority order."""
    targets = [base._targets(p) for p in parts]
    text = " ".join(targets)
    if not _ORDERED_PREFERENCE.search(text) or not re.search(
        r"\b(?:otherwise|or|if not|if neither|last choice|then|if those|if that)\b", text
    ):
        return {}
    ranks = {}
    for field, values in vocab.items():
        hits = []
        for i, s in enumerate(targets):
            for value in values:
                m = base._match(s, field, value)
                if m:
                    hits.append((i, m.start(), m.end(), value))
        if len({x[3] for x in hits}) < 2:
            continue
        hits.sort()
        # Do not circumvent a later correction or an explicit negative.
        first, last = hits[0][0], hits[-1][0]
        clause = " ".join(targets[first : last + 1])
        if (
            not _ORDERED_PREFERENCE.search(clause)
            or re.search(
                r"\b(?:actually|rather than|instead of|changed my mind|avoid|never|except)\b", clause
            )
            or not re.search(
                r"\b(?:or|otherwise|if not|if neither|then|if those|if that|last choice)\b", clause
            )
        ):
            continue
        priority = [x[3] for x in hits]
        if len(set(priority)) != len(priority):
            continue
        ranks[field] = priority
    return ranks


def _minimal(rows, item, spec, text):
    """Narrow relative requests without arbitrarily breaking genuine ties."""
    for field, relation in spec.get("direction", {}).items():
        if relation not in ("higher", "lower") or field not in item["options"] or not _NEXT.search(text):
            continue
        values = _ordered(field, [r["options"][field] for r in rows])
        best = (min if relation == "higher" else max)(values)
        rows = [r for r, value in zip(rows, values, strict=True) if value == best]
    if re.search(
        r"\b(?:closest (?:possible )?(?:in )?price|smallest price difference|closest to (?:my|the) (?:original|current) price)\b",
        text,
    ):
        cost = min(abs(Decimal(str(r["delta"]))) for r in rows)
        rows = [r for r in rows if abs(Decimal(str(r["delta"]))) == cost]
    return rows


_RELAX = re.compile(
    r"\b(?:"
    r"(?:willing|happy|open|prepared) to (?:change|relax|adjust|compromise on)|"
    r"(?:can|could|may) (?:change|relax|adjust)|"
    r"(?:i am|i'm) flexible (?:about|on|with)) "
    r"(?:any|all)(?: of)? (?:the |my |these |those )?"
    r"(?:specifications?|specs|features?|attributes?|options?)\b|"
    r"\b(?:all|any)(?: of)? (?:the |my |these |those )?"
    r"(?:specifications?|specs|features?|attributes?|options?) (?:can|may) (?:change|vary|differ)\b",
    re.I,
)
_COMPARATIVE = re.compile(
    r"\b(larger|bigger|smaller|higher|lower|more|less|largest|biggest|smallest) "
    r"((?:(?:room|screen|frame) )?size|room|coverage|display|screen|frame|volume|capacity|storage)\b",
    re.I,
)
_KEEP_BOUNDARY = re.compile(
    r"\s*(?:,|\band\b|\bbut\b)\s+(?=(?:(?:i want|please|make it|a|an|the|with|go for) )*"
    r"(?:higher|lower|larger|smaller|bigger|largest|biggest|smallest|more storage|less storage)\b)",
    re.I,
)
_NEGATED_SIZE = re.compile(
    r"\b(?:not|never|don't|won't|avoid|no|cannot|can't)\b(?! (?:extra|additional|more than|less than|available|only))"
    r"(?:(?!\b(?:and|but|instead)\b)[^.,;]){0,30}\b(?:higher|lower|larger|bigger|smaller|largest|biggest|smallest)\b"
    r"(?! (?:cost|price|refund|charge|fee|difference))",
    re.I,
)
_AMEND = re.compile(r"\b(?:actually|instead|i meant|correction|changed my mind|i'd rather)\b", re.I)


def _revise_dimension(previous, part, axes):
    """An explicit correction can revoke an earlier hold on the same axis."""
    if not _AMEND.search(part):
        return
    for axis in axes:
        label = re.escape(axis)
        fixed = re.compile(
            r"\b(?:(?:keep|retain)(?: (?:the|its|my|same|original|current))*|same) "
            + label
            + r"\b(?: (?:the same|unchanged))?|\b"
            + label
            + r" (?:unchanged|the same)\b",
            re.I,
        )
        moving = re.compile(r"\b(?:higher|lower|largest|smallest|biggest) " + label + r"\b", re.I)
        if bool(fixed.search(part)) == bool(moving.search(part)):
            continue
        obsolete = moving if fixed.search(part) else fixed
        previous[:] = [obsolete.sub(" ", s) for s in previous]


def _dimensions(parts, item):
    """Bind a relative size to a single catalogue axis before V9 parses it.

    A tablet's screen and storage can both grow. Only an explicit label (or
    a single possible axis) justifies a comparison. Keep constraints ending
    before 'but larger ...' must not freeze the new dimension as well.
    """
    fields = {base._canon(k): k for k in item["options"]}
    sizes = [k for k in fields if k == "size" or k.endswith(" size")]
    axes = [k for k in fields if k in sizes or k in ("storage", "capacity")]
    aliases = {k: k for k in axes}
    for k in sizes:
        if k.endswith(" size"):
            aliases[k[:-5]] = k
    if len(sizes) == 1:
        aliases["size"] = sizes[0]
    if "capacity" in fields:
        aliases["volume"] = "capacity"
    if "room size" in fields:
        aliases["coverage"] = "room size"
    if "screen size" in fields:
        aliases["display"] = "screen size"
    # A short label can lock an attribute only when its expansion is unique.
    labels = Counter(k.split()[0] for k in fields)
    retain = {k.split()[0]: k for k in fields if " " in k and labels[k.split()[0]] == 1}
    if len(sizes) == 1:
        retain["size"] = sizes[0]
    result = []
    for part in parts:

        def normalize(m):
            change, label = m[1].casefold(), m[2].casefold()
            axis = aliases.get(label)
            if not axis:
                if label == "size" and axes == ["capacity"]:
                    axis = axes[0]
                else:
                    return m[0]
            if change in ("largest", "biggest", "smallest"):
                return change + " " + axis
            direction = "lower" if change in ("smaller", "lower", "less") else "higher"
            return direction + " " + axis

        # "One size up" means the nearest available larger size.
        if len(sizes) == 1:
            part = re.sub(
                r"\b(?:one|a|the next|next) size (up|down)\b",
                lambda m: "next " + ("larger" if m[1].lower() == "up" else "smaller") + " size",
                part,
                flags=re.I,
            )
        for token, label in retain.items():
            if label == token:
                continue
            part = re.sub(
                r"\b((?:same|original|current|keep|retain)(?: the)?) (?!"
                + re.escape(label)
                + r"\b)"
                + re.escape(token)
                + r"\b",
                lambda m: m[1] + " " + label,
                part,
                flags=re.I,
            )
            prefix = label.removesuffix(" " + token)
            guard = r"(?<!" + re.escape(prefix) + r" )" if label.endswith(" " + token) else ""
            part = re.sub(
                guard + r"\b" + re.escape(token) + r" (?=unchanged\b|the same\b)",
                label + " ",
                part,
                flags=re.I,
            )
        part = _COMPARATIVE.sub(normalize, part)
        # Retain the ordinary generic "bigger one" handling for single-axis
        # products, including products with a multiword size key.
        if len(axes) == 1 and axes[0].endswith(" size"):
            part = re.sub(
                r"\b(larger|bigger|smaller)(?= (?:one|version|model|with|and|but|while|than)\b|[.,!?]|$)",
                lambda m: ("lower" if m[1].lower() == "smaller" else "higher") + " " + axes[0],
                part,
                flags=re.I,
            )
        if axes and _NEGATED_SIZE.search(part):
            return Need("options", f'Which exact size or capacity do you want for the {item["name"]}?')
        if len(axes) > 1 and re.search(
            r"\b(?:larger|bigger|smaller)\b(?! (?:price|refund|cost|charge|fee|difference))", part, re.I
        ):
            return Need("options", f'For the {item["name"]}, should I change ' + " or ".join(axes) + "?")
        _revise_dimension(result, part, axes)
        if re.search(r"\b(?:keep|retain|same|original|unchanged)\b", part, re.I):
            result.extend(_KEEP_BOUNDARY.split(part))
        else:
            result.append(part)
    return result


def _alternative(c, t, pos, item, parts, stock, vocab):
    """An explicit relaxation asks for suggestions, never for an automatic pick."""
    start = next((i for i, p in enumerate(parts) if _RELAX.search(p)), None)
    if start is None:
        return None
    name = item["name"]
    slot = base._slot(t.items, pos)
    prior = t.variants.pop(slot, None)
    # Never interpret a refusal, exception or conditional proposal as consent
    # to relax every attribute. Ask for a new, unambiguous specification.
    tail = " ".join(parts[start:])
    if re.search(
        r"\b(?:not|never|can't|cannot|don't|won't|except|unless|provided|as long as|excluding)\b",
        tail,
        re.I,
    ):
        return Need("options", f"Which {name} specifications must I keep when looking for alternatives?")
    # Keep every monetary and numeric limit, prior exclusions, and any new,
    # more specific requests. Other earlier specifications are a ranking signal.
    before = parts[:start]
    after = parts[start:]
    old, old_ranges = base._ranges(before, item)
    new, new_ranges = base._ranges(after, item)
    prior_spec, negative, _ = base._parse(old, item, vocab)
    spec, new_negative, ambiguous = base._parse(new, item, vocab)
    if ambiguous:
        return Need("options", f"Which {', '.join(sorted(ambiguous))} should the {name} have?")
    for k, vals in new_negative.items():
        negative.setdefault(k, set()).update(vals)
    if prior_spec.get("keep"):
        spec["keep"] = sorted(set(prior_spec["keep"]) | set(spec.get("keep", [])))
    for k in ("max_price", "min_price", "lt_price", "max_delta", "min_delta", "lt_delta"):
        if k in prior_spec:
            spec.setdefault(k, prior_spec[k])
    if "price" in prior_spec.get("rank", {}):
        spec.setdefault("rank", {}).setdefault("price", prior_spec["rank"]["price"])
    ranges = {**old_ranges, **new_ranges}
    choices = [r for r in stock if base._within(r, ranges)]
    combined = any(base._COMBINED.search(p) for p in parts)
    if combined and len(t.items) > 1:
        return Need(
            "options", f"What individual price limit should I use for the {name} within the total budget?"
        )
    if combined:
        choices = [
            r
            for r in choices
            if base._within_total(parts, Decimal(str(r["price"])), Decimal(str(r["delta"])))
        ]
    eligible = base._proposal(item, choices, spec, negative)["choices"]
    if not eligible:
        return Need(
            "options", f"No other in-stock {name} meets the remaining limits. Which limit can change?"
        )
    targets = {**prior_spec.get("prefer", {}), **prior_spec.get("match", {})}
    targets.update(
        {
            k: item["options"][k]
            for k in item["options"]
            if prior_spec.get("keep_rest") and k not in targets
        }
    )

    def distance(row):
        differences = sum(not _equal(k, v, row["options"][k]) for k, v in targets.items())
        return differences, abs(Decimal(str(row["delta"]))), row["id"]

    eligible.sort(key=distance)
    offer = base._menu(
        c,
        t,
        pos,
        eligible,
        f"Here are the closest available {name} alternatives, ranked by matching attributes and then price difference. Please check all specifications before choosing.",
    )
    # A stale automatic choice from before the relaxation cannot accept a
    # substitute. Validate the actual selection against the freshly sorted
    # menu, including quoted prices. A changed ordinal requires a new choice.
    if prior and len(after) > 1:
        checked = copy(t)
        checked.variants = {}
        for line in reversed(after[1:]):
            if base.select_offered(checked, c.plan.alternative, line):
                break
        if checked.variants.get(slot) == prior and not base._requested_codes(after, item) - {
            prior.casefold()
        }:
            chosen = next(r for r in eligible if r["id"] == prior)
            c.plan.alternative = {}
            return chosen
    return offer


def _solve(c, t, pos, item, originals):
    stock, vocab = base._catalog(c.board, t.order, item)
    if not stock:
        return base._solve(c, t, pos, item, originals)
    try:
        parts, exact = _absolute(item, originals)
    except ValueError:
        return Need("options", f'Which positive count do you want for the {item["name"]}?')
    parts = _dimensions(_lexical_aliases(parts, vocab), item)
    if isinstance(parts, Need):
        return parts
    alternate = _alternative(c, t, pos, item, parts, stock, vocab)
    if alternate is not None:
        return alternate
    text = " ".join(parts)
    preference = _preferences(parts, vocab)
    initial, ranges = base._ranges(parts, item)
    spec, exclude, ambiguous = base._parse(initial, item, vocab)
    for field, target in exact.items():
        # A subsequent named correction can supersede the relative target.
        given = spec.get("match", {}).get(field)
        if (
            given
            and given != target
            and re.search(r"\b(?:actually|correction|i meant|instead)\b", text, re.I)
        ):
            continue
        if not any(_equal(field, r["options"][field], target) for r in stock):
            return Need(
                "options",
                f'No in-stock {item["name"]} has {target} {field}. Which count would work instead?',
            )
        spec.setdefault("match", {})[field] = target
        spec.get("direction", {}).pop(field, None)
    # For ordinary exact specifications retain the existing parser, including
    # its same-product, conflict, stock, conditional and stale-menu checks.
    if (
        not preference
        and not exact
        and not spec.get("direction")
        and not re.search(r"\b(?:closest|smallest price difference)\b", text, re.I)
    ):
        return base._solve(c, t, pos, item, parts)
    if (
        base._requested_codes(parts, item)
        or re.search(r"(?<!\w)\d{6,}(?!\w)", text)
        or ambiguous - set(preference)
    ):
        return base._solve(c, t, pos, item, parts)
    for field in preference:
        for label in ("match", "prefer"):
            spec.get(label, {}).pop(field, None)
    if preference and spec.pop("keep_rest", False):
        affected = set(preference)
        for label in ("match", "direction", "rank", "prefer"):
            affected.update(spec.get(label, {}))
        spec["keep"] = sorted(set(spec.get("keep", [])) | (item["options"].keys() - affected))
    choices = [r for r in stock if base._within(r, ranges)]
    result = base._proposal(item, choices, spec, exclude)
    eligible = result["choices"]
    if result["status"] not in ("unique", "ambiguous") or not eligible:
        if exact:
            return Need(
                "options",
                f'{item["name"]}: no available version meets the requested count and other limits. Which requirement can change?',
            )
        return base._solve(c, t, pos, item, parts)
    for field, ranking in preference.items():
        pool = next(
            (
                [r for r in eligible if r["options"][field] == v]
                for v in ranking
                if any(r["options"][field] == v for r in eligible)
            ),
            [],
        )
        if not pool:
            return Need(
                "options",
                f'No available {item["name"]} matches your {field} choices. Which alternative would work?',
            )
        eligible = pool
        spec.setdefault("prefer", {})[field] = pool[0]["options"][field]
    previous = t.variants.get(base._slot(t.items, pos))
    if previous:
        selected = next((r for r in eligible if r["id"] == previous), None)
        if selected:
            return selected
        t.variants.pop(base._slot(t.items, pos), None)
        if not any(r["id"] == previous for r in stock):
            return base._menu(c, t, pos, eligible, f'The selected {item["name"]} is no longer available.')
    eligible = _minimal(eligible, item, spec, text)
    if len(eligible) == 1:
        return eligible[0]
    same = [r for r in eligible if base._unchanged(item, r, spec)]
    if len(same) == 1 and not exclude:
        return same[0]
    if re.search(r"\b(?:any (?:one|model|version|option)|you (?:decide|choose|pick))\b", text, re.I):
        return (same or eligible)[0]
    return base._menu(c, t, pos, same or eligible, f'Which matching {item["name"]} do you want?')


_RECEIVED = re.compile(r"\b(?:received|delivered|arrived|got|exchanged)\b", re.I)
_MIRROR = re.compile(r"\b(?:same|identical|match|copy|exactly like)\b", re.I)
_FULL_COPY = re.compile(
    r"\b(?:same (?:one|version|model|item|specifications|specs|features and options)|"
    r"identical|match (?:the |my )?one|copy|exactly like)\b",
    re.I,
)


def _reference(c, t, pos, item, clauses):
    """Bind a received-product reference to another verified purchase line.

    An exchange request does not prove a replacement was delivered. Inspect
    original ordered lines only, never the requested future variants.
    """
    text = " ".join(clauses)
    if not _MIRROR.search(text) or not _RECEIVED.search(text):
        return None
    direct = re.search(
        r"\b(?:same .{0,48}?\bas|match|copy|exactly like|identical to)\b.{0,96}?"
        r"\b(?:received|delivered|arrived|got|exchanged)\b",
        text,
        re.I,
    )
    if not direct and not re.search(
        r"\b(?:received|delivered|arrived|got)\b.{0,75}\b(?:order|get|buy|want|use) (?:the )?same one\b",
        text,
        re.I,
    ):
        return None
    name = item["name"]
    ask = Need(
        "options",
        f"Which received {name} do you mean? Please give its order number and the specifications to copy.",
    )
    world = c.world
    if not world or world.user.get("user_id") != c.board.owner:
        return ask
    if re.search(
        r"\b(?:not the same|don't (?:copy|match)|not like|not the one|instead of the one)\b", text, re.I
    ):
        return ask
    refs = set(order_ids(text)) - {t.order}
    if len(refs) > 1:
        return ask
    sources = []
    for oid, row in c.board.orders.items():
        if (
            oid == t.order
            or (refs and oid not in refs)
            or row.get("user_id") != c.board.owner
            or row.get("status") not in {"delivered", "exchange requested"}
        ):
            continue
        for source in row["items"]:
            if source.get("product_id") != item["product_id"]:
                continue
            if (
                row.get("order_id") != oid
                or world.orders.get(oid) != row
                or source.get("name") != name
                or source.get("options", {}).keys() != item["options"].keys()
            ):
                return ask
            if source["item_id"] in row.get("exchange_items", []) and not re.search(
                r"\b(?:received|delivered|original)\b", text, re.I
            ):
                return ask
            sources.append((oid, source))
    if len(sources) != 1:
        return ask
    oid, source = sources[0]
    snapshot = deepcopy(c.board.orders[oid])
    attrs = source["options"]
    if not all(isinstance(v, str) and v.strip() for v in attrs.values()):
        return ask
    full = bool(_FULL_COPY.search(text) or re.search(r"\bsame " + re.escape(name) + r"\b", text, re.I))
    fields = set(attrs) if full else set()
    for field in attrs:
        if re.search(r"\bsame (?:\w+ (?:and |, )?)?" + re.escape(field) + r"\b", base._canon(text)):
            fields.add(field)
    if not fields:
        return ask
    stock, vocab = base._catalog(c.board, t.order, item)
    # Retain independent budget limits, named overrides and subsequent
    # corrections. "Same type" is relative to the source, not the old target.
    extra = []
    for clause in clauses:
        if _MIRROR.search(clause) or _RECEIVED.search(clause):
            tail = re.split(
                r"\b(?:except(?: for)?|but|only change|with|instead use)\s+", clause, flags=re.I
            )
            extra.extend(tail[1:])
        elif not re.match(r"^Use SKU ", clause):
            extra.append(clause)
    parts, ranges = base._ranges(extra, item)
    spec, negative, ambiguous = base._parse(parts, item, vocab)
    if ambiguous:
        return ask
    for clause in clauses:
        if not base._COMBINED.search(clause):
            spec.update(base._budget(base._canon(clause)))
    match = spec.setdefault("match", {})
    overrides = set(match) | set(spec.get("direction", {})) | set(spec.get("prefer", {}))
    if re.search(r"\b(?:except|only change|but|instead use)\b", text, re.I) and not overrides:
        return ask
    if overrides & fields and not re.search(
        r"\b(?:except|but|only change|instead|actually|with)\b", text, re.I
    ):
        if any(k not in match or not _equal(k, attrs[k], match[k]) for k in overrides & fields):
            return ask
    for field in fields - overrides:
        match[field] = attrs[field]
    if full and not overrides:
        spec["id"] = source["item_id"]
    result = base._proposal(item, [r for r in stock if base._within(r, ranges)], spec, negative)
    if world.orders.get(oid) != snapshot or c.board.orders.get(oid) != snapshot:
        return ask
    candidates = result["choices"]
    if not candidates:
        return Need(
            "options",
            f"The received {name} has "
            + ", ".join(f"{k} {v}" for k, v in attrs.items())
            + ". No different in-stock version meets those details and limits. What can change?",
        )
    prior = t.variants.get(base._slot(t.items, pos))
    if prior:
        chosen = next((r for r in candidates if r["id"] == prior), None)
        if chosen:
            return chosen
    if result["status"] == "unique":
        return candidates[0]
    return base._menu(
        c, t, pos, candidates, f"Which {name} should I use with those matching specifications?"
    )


async def replacements(c, t, order, rows, lines):
    """Return the V9 preview contract, staging all writes to the plan until validation."""
    invalid = Need("order", "Please verify the order and its items before I quote the replacements.")
    c.plan.alternative = {}
    try:
        if not base._valid(c, t, order, rows):
            return invalid
        before = deepcopy(order)
        ids = list(t.items)
        restored = _restore(lines, rows, c.board)
        if issue := _subject_issue(order, rows, restored):
            return issue
        scoped = _duplicates(restored, rows)
        groups, unknown = base._scoped_turns(c.board, rows, scoped)
        # A guessed occurrence is never evidence when old products share a name.
        repeats = len({r["product_id"] for r in rows}) != len(rows)
        if unknown and any(not g for g in groups) and not repeats:
            groups = await base._associate(c, rows, scoped, t.order)
        else:
            base._copy_requested(c, t.order, rows, groups)
        if before != order or t.items != ids or not base._valid(c, t, order, rows):
            return invalid
        draft = copy(t)
        draft.variants = dict(t.variants)
        work = SimpleNamespace(
            board=_snapshot(c.board),
            plan=SimpleNamespace(alternative={}),
            world=getattr(c, "world", None),
        )
        chosen = []
        waiting = None
        for pos, (item, clauses) in enumerate(zip(rows, groups, strict=True)):
            work.plan.alternative = {}
            result = _reference(work, draft, pos, item, clauses)
            if result is None:
                result = _solve(work, draft, pos, item, clauses)
            if isinstance(result, Need):
                if waiting is None:
                    waiting = (result, work.plan.alternative)
                continue
            draft.variants[base._slot(ids, pos)] = result["id"]
            chosen.append(result)
        if before != order or t.items != ids or not base._valid(c, t, order, rows):
            return invalid
        if hasattr(c, "audit"):
            c.audit.update(catalog_requested=len(rows), catalog_resolved=len(chosen))
        if waiting:
            t.variants = draft.variants
            response, c.plan.alternative = waiting
            return response
        total = sum(Decimal(str(x["delta"])) for x in chosen)
        subtotal = sum(Decimal(str(x["price"])) for x in chosen)
        if not base._within_total([_limit_text(s) for s in lines], subtotal, total):
            return Need(
                "options",
                f"The replacement subtotal is USD {subtotal:,.2f} (net USD {total:+,.2f}). "
                "That exceeds your total limit. Which specification may change?",
            )
        names = "; ".join(f'{row["name"]} ({base._show(x)})' for row, x in zip(rows, chosen, strict=True))
        t.variants = draft.variants
        return [r["id"] for r in chosen], total, names
    except _ERRORS:
        return invalid
