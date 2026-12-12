"""金额值对象与解析、格式化规则。

金额一律使用整数分，禁止浮点数参与计算。解析范围为 0.01 到 999999.99 元。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import BusinessError, ErrorCode

MIN_CENTS = 1
MAX_CENTS = 99_999_999

_PLAIN_PATTERN = re.compile(r"^\d{1,6}(?:\.\d{1,2})?$")
_FORMATTED_PATTERN = re.compile(r"^[¥￥]?(?:\d{1,3}(?:,\d{3})*|\d{1,6})(?:\.\d{1,2})?$")
_CURRENCY_SYMBOLS = "¥￥"


def _ensure_int(value: object, field: str) -> int:
    """校验整数分参数，布尔值不算整数。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise BusinessError(ErrorCode.E_VALIDATION, "金额必须使用整数分表示", field)
    return value


@dataclass(frozen=True, slots=True)
class Money:
    """金额值对象，cents 为整数分，currency 默认人民币。"""

    cents: int
    currency: str = "CNY"

    def __post_init__(self) -> None:
        if isinstance(self.cents, bool) or not isinstance(self.cents, int):
            raise BusinessError(ErrorCode.E_VALIDATION, "金额必须使用整数分表示", "cents")
        if not isinstance(self.currency, str) or not self.currency.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "币种不能为空", "currency")

    def _require_same_currency(self, other: Money) -> None:
        if self.currency != other.currency:
            raise BusinessError(
                ErrorCode.E_VALIDATION,
                f"币种不一致：{self.currency} 与 {other.currency}",
                "currency",
            )

    def add(self, other: Money) -> Money:
        """金额相加，币种必须一致。"""
        self._require_same_currency(other)
        return Money(self.cents + other.cents, self.currency)

    def sub(self, other: Money) -> Money:
        """金额相减，币种必须一致。"""
        self._require_same_currency(other)
        return Money(self.cents - other.cents, self.currency)

    def neg(self) -> Money:
        """取相反数，用于应付金额展示。"""
        return Money(-self.cents, self.currency)

    def is_zero(self) -> bool:
        """判断金额是否为零。"""
        return self.cents == 0

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.cents < other.cents

    def __le__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.cents <= other.cents

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.cents > other.cents

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        self._require_same_currency(other)
        return self.cents >= other.cents

    def __str__(self) -> str:
        return format_money(self.cents)


def _to_cents(text: str) -> int:
    """把已通过正则校验的文本转换为整数分。"""
    integer_part, _, decimal_part = text.partition(".")
    fraction = decimal_part.ljust(2, "0") if decimal_part else "00"
    return int(integer_part) * 100 + int(fraction)


def parse_money(text: object, field: str = "金额") -> Money:
    """解析金额文本为 Money，空值、非数字、越界均抛 E_VALIDATION。

    为便于界面回填，也接受带 ¥ 或千分位逗号的展示文本。解析范围与业务
    一致，只接受 0.01 到 999999.99 元的正金额；``format_money`` 对负数
    输出的负号文本不属于合法金额，会被拒绝，两者在负数上并不互逆。
    """
    if not isinstance(text, str):
        raise BusinessError(ErrorCode.E_VALIDATION, "金额必须是文本", field)

    raw = text.strip()
    if not raw:
        raise BusinessError(ErrorCode.E_VALIDATION, "金额不能为空", field)

    candidate = raw
    if not _PLAIN_PATTERN.fullmatch(candidate):
        if not _FORMATTED_PATTERN.fullmatch(candidate):
            raise BusinessError(ErrorCode.E_VALIDATION, f"金额格式不正确：{raw}", field)
        candidate = candidate.lstrip(_CURRENCY_SYMBOLS).replace(",", "")

    cents = _to_cents(candidate)
    if cents < MIN_CENTS or cents > MAX_CENTS:
        raise BusinessError(
            ErrorCode.E_VALIDATION,
            f"金额需在 0.01 到 999999.99 元之间，当前为 {raw}",
            field,
        )
    return Money(cents)


def _format_plain(cents: int) -> str:
    """格式化为带千分位的纯数字金额。"""
    _ensure_int(cents, "cents")
    sign = "-" if cents < 0 else ""
    yuan, fen = divmod(abs(cents), 100)
    return f"{sign}{yuan:,}.{fen:02d}"


def format_money(cents: int) -> str:
    """格式化为带人民币符号的展示文本，如 ¥1,280.00。"""
    body = _format_plain(abs(_ensure_int(cents, "cents")))
    return f"-¥{body}" if cents < 0 else f"¥{body}"


def format_yuan(cents: int) -> str:
    """格式化为不带符号的元金额，如 1,280.00。"""
    return _format_plain(cents)
