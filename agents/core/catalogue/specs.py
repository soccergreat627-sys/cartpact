"""Distinguish a requested variant from a description of the purchased item."""

from __future__ import annotations
import re

_SIZE = {
    "XS": "extra small",
    "S": "small",
    "M": "medium",
    "L": "large",
    "XL": "extra large",
    "XXL": "double extra large",
}
_RELATIVE = re.compile(
    r"\b(?:bigger|smaller|higher|lower|faster|shorter|longer|lighter|cheaper|warmer|larger|more powerful|different colou?r|best available|top of the line|any (?:other )?(?:version|model|size|color)|you (?:recommend|choose)|better|more expensive|one size up|one size down)\b",
    re.I,
)
_SOFT = re.compile(
    r"\b(?:preferably|if possible|if available|ideally|or|either|prefer|preference|if not|instead of|any|don't|not|rather than|except for)\b",
    re.I,
)


def _has(text, key, value):
    if value.lower() in ("yes", "no"):
        label = re.escape(key)
        no = bool(re.search(r"\b(?:not|non|without|no)[- ]" + label + r"\b", text, re.I))
        return bool(re.search(r"\b" + label + r"\b", text, re.I)) and no == (value.lower() == "no")
    if key.lower() == "size" and value.upper() in _SIZE:
        words = _SIZE[value.upper()]
        return bool(
            re.search(r"(?<!extra )\b" + words + r"\b", text, re.I)
            or re.search(r"(?<![\w'’])" + re.escape(value.upper()) + r"(?!\w)", text)
            or re.search(r"\bsize\s+" + re.escape(value) + r"\b", text, re.I)
        )
    if value.isdigit():
        return bool(re.search(r"\b" + re.escape(key) + r"\s*(?:of |: )?" + value + r"\b", text, re.I))
    return bool(
        re.search(r"(?<!\w)" + re.escape(value).replace(r"\ ", r"[\s-]*") + r"(?!\w)", text, re.I)
    )


def constraints(lines, item, choices):
    """An explicit, non-negated value on the last relevant turn can constrain a pick."""
    target = {}
    signal = False
    for text in lines:
        if _RELATIVE.search(text):
            signal = True
        for k, current in item["options"].items():
            values = {str(r["options"][k]) for r in choices if r["options"][k] != current}
            mentioned = [v for v in values if _has(text, k, v)]
            if not mentioned:
                continue
            signal = True
            if (
                len(mentioned) == 1
                and not _SOFT.search(text)
                and not re.search(
                    r"\b(?:used to have|my previous|old one was|already own|previously ordered)\b",
                    text,
                    re.I,
                )
            ):
                target[k] = mentioned[0]
            else:
                target.pop(k, None)
    return signal, target


def ask_specs(item, choices):
    options = []
    for k in item["options"]:
        possible = {str(r["options"][k]) for r in choices}
        if len(possible) > 1:
            options.append(f"{k} ({', '.join(sorted(possible)[:7])})")
    if not options and choices:
        options = [f"{k} ({v})" for k, v in choices[0]["options"].items()]
    return (
        f"Which specifications do you want for the new {item['name']}? "
        f"Available attributes include {'; '.join(options)}. I will check the combination and price before any change."
    )


def offer_menu(goal, item, choices, requested, lines):
    """Collect a remaining preference when multiple versions fit the partial description."""
    if len(choices) < 2 or not requested.get("match") or requested.get("rank"):
        return None
    if any(
        re.search(
            r"\b(?:any (?:one|model|version|colou?r)|anything|whichever|either one|don't care|no preference|you (?:decide|choose))\b",
            line,
            re.I,
        )
        for line in lines
    ):
        return None
    vary = [k for k in item["options"] if len({x["options"][k] for x in choices}) > 1]
    if not vary:
        return None
    rows = []
    for n, r in enumerate(choices[:5], 1):
        variation = ", ".join(f"{k} {r['options'][k]}" for k in vary)
        rows.append(f"{n}. {variation} at USD {r['price']:,.2f} ({r['delta']:+,.2f})")
    view = dict(task=goal.key, old=item["item_id"], choices=[r["id"] for r in choices[:5]])
    intro = f'{len(choices)} available versions of the {item["name"]} match those specifications.'
    if len(choices) > 5:
        intro += " These are the five least expensive."
    return (
        view,
        intro
        + "\n"
        + "\n".join(rows)
        + "\nWhich option number or additional specification do you prefer?",
    )


def select_menu(view, goal, message):
    """Only literal selections on the outstanding task. A choice never confirms a write."""
    if view.get("task") != goal.key or goal.items != [view.get("old")]:
        return ""
    table = view.get("choices", [])
    m = re.fullmatch(
        r"(?:i(?:'d like| want| choose|'ll take) |please use |please )?(?:the )?(?:option |number |#)?([1-5]|first|second|third|fourth|fifth)(?: one| option)?(?:,? please)?[. !]*",
        message.strip(),
        re.I,
    )
    if not m:
        return ""
    index = (
        int(m[1]) - 1
        if m[1].isdigit()
        else ["first", "second", "third", "fourth", "fifth"].index(m[1].lower())
    )
    return table[index] if 0 <= index < len(table) else ""
