"""Literal order references, shared by all retail controllers."""
import re

_ID = re.compile(r"(?<!\w)#?(W\d{5,12})\b", re.I)


def ids(text):
    return tuple(dict.fromkeys("#" + m.upper() for m in _ID.findall(text)))
