"""Technical evidence for retail routing. Keep the original message and all business fields intact."""
import re
from typing import NamedTuple


class TechnicalSignal(NamedTuple):
    login: tuple[str, ...]
    failure: tuple[str, ...]
    codes: tuple[str, ...]
    product: bool

    @property
    def hits(self) -> int:
        return len(self.login) + len(self.failure) + int(self.product)


# Only explicit error contexts make a three-digit number a status code. Other numbers,
# including IDs, postal codes and currency amounts, never imply a technical issue.
_CODE = re.compile(
    r"(?:\bhttp(?:/\d(?:\.\d)?)?|\berror(?:[ _-]?code)?|\bstatus[ _-]?code|错误码?|状态码|报错?|返回码)"
    r"\s*[:：#]?\s*([45]\d{2})(?![a-z0-9_]|\.\d|\s*(?:usd|cny|rmb|eur|元|美元))"
    r"|(?<![a-z0-9_.$€¥￥])([45]\d{2})\s*(?:error\b|错误|报错)"
)
_NEGATED = re.compile(
    r"\b(?:no|without)\s+(?:(?:technical|login|log in)\s+)?(?:issues?|errors?|problems?|bugs?|crashes)\b"
    r"|(?:没有|未出现|并无)(?:登录|技术)?(?:故障|问题|报错|错误|崩溃)"
)
_LOGIN = re.compile(
    r"无法登录|登录失败|验证码|\b(?:can(?:'t|not)|unable to)\s+(?:log\s*in|sign\s*in)\b"
    r"|\b(?:login|log in|sign in)\s+(?:failed|failure|issues?|problems?|errors?|doesn't work|is not working)\b"
    r"|\bverification code\b"
)
_FAILURE = re.compile(r"崩溃|闪退|报错|\b(?:errors?|crash(?:ed|es|ing)?|bugs?|technical issues?)\b")
_PRODUCT = re.compile(r"\btechnical\s+(?:specs?|specifications?|details|information)\b|技术(?:规格|参数)")


def retail_technical_signal(message: str) -> TechnicalSignal:
    # Ignore negated phrases locally so that a later, actual failure remains visible.
    text = _NEGATED.sub(" ", message.lower())
    codes = tuple(dict.fromkeys(a or b for a, b in _CODE.findall(text)))
    login = dict.fromkeys(_LOGIN.findall(text))
    failure = dict.fromkeys(_FAILURE.findall(text))
    for code in codes:
        (login if code == "401" else failure)[code] = None
    return TechnicalSignal(tuple(login), tuple(failure), codes, bool(_PRODUCT.search(text)))
