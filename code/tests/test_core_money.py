"""金额解析、格式化与运算的单元测试。"""

from __future__ import annotations

from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.money import Money, format_money, format_yuan, parse_money


def _expect_validation(func, *args, **kwargs) -> BusinessError:
    try:
        func(*args, **kwargs)
    except BusinessError as exc:
        assert exc.code == ErrorCode.E_VALIDATION
        assert exc.field
        return exc
    raise AssertionError(f"应当抛出 E_VALIDATION：{func} {args}")


def test_parse_money_boundaries() -> None:
    assert parse_money("0.01") == Money(1)
    assert parse_money("999999.99") == Money(99_999_999)
    assert parse_money("0.1") == Money(10)
    assert parse_money("1280.00") == Money(128_000)
    assert parse_money("1") == Money(100)


def test_parse_money_rejects_invalid_text() -> None:
    for text in ("", "   ", "abc", "0", "-0.01", "0.001", "1000000.00", "1.234",
                 "1,2,3", "¥", "1.2.3", "0.00", None, 12.34):
        _expect_validation(parse_money, text)


def test_parse_money_accepts_formatted_text() -> None:
    assert parse_money("¥1,280.00") == Money(128_000)
    assert parse_money("￥1,280.00") == Money(128_000)
    assert parse_money("1,280.00") == Money(128_000)
    assert parse_money("¥0.01") == Money(1)


def test_format_money_and_yuan() -> None:
    assert format_money(128_000) == "¥1,280.00"
    assert format_money(1) == "¥0.01"
    assert format_money(99_999_999) == "¥999,999.99"
    assert format_money(0) == "¥0.00"
    assert format_money(-128_000) == "-¥1,280.00"
    assert format_yuan(128_000) == "1,280.00"
    assert format_yuan(1) == "0.01"
    assert format_yuan(-128_000) == "-1,280.00"


def test_format_and_parse_are_inverse() -> None:
    for cents in (1, 10, 99, 100, 128_000, 99_999_999):
        assert parse_money(format_money(cents)).cents == cents
        assert parse_money(format_yuan(cents)).cents == cents
    _expect_validation(format_money, 1.5)
    _expect_validation(format_yuan, True)


def test_money_arithmetic() -> None:
    assert Money(1000).add(Money(280)) == Money(1280)
    assert Money(1280).sub(Money(280)) == Money(1000)
    assert Money(1000).neg() == Money(-1000)
    assert Money(-1000).neg() == Money(1000)
    assert Money(0).is_zero()
    assert not Money(1).is_zero()
    assert Money(100).add(Money(100)).sub(Money(200)).is_zero()


def test_money_comparison() -> None:
    assert Money(100) < Money(200)
    assert Money(100) <= Money(100)
    assert Money(200) > Money(100)
    assert Money(200) >= Money(200)
    assert not Money(200) < Money(100)


def test_money_currency_must_match() -> None:
    _expect_validation(Money(100, "USD").add, Money(100))
    _expect_validation(Money(100).sub, Money(100, "USD"))
    _expect_validation(Money(100, "USD").__lt__, Money(100))
    _expect_validation(Money(100, "USD").__ge__, Money(100))


def test_money_constructor_validation() -> None:
    _expect_validation(Money, 1.5)
    _expect_validation(Money, True)
    _expect_validation(Money, 100, "")
    assert str(Money(128_000)) == "¥1,280.00"
