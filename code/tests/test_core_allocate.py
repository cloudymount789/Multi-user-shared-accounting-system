"""分摊算法的单元测试。"""

from __future__ import annotations

import random

from ledger.core.allocate import allocate_by_ratio, split_evenly, validate_shares
from ledger.core.errors import BusinessError, ErrorCode


def _expect_validation(func, *args, **kwargs) -> None:
    try:
        func(*args, **kwargs)
    except BusinessError as exc:
        assert exc.code == ErrorCode.E_VALIDATION
    else:
        raise AssertionError(f"应当抛出 E_VALIDATION：{func} {args}")


def test_split_evenly_ten_yuan_three_people() -> None:
    assert split_evenly(1000, ["m1", "m2", "m3"]) == [
        ("m1", 334),
        ("m2", 333),
        ("m3", 333),
    ]


def test_split_evenly_follows_input_order() -> None:
    assert split_evenly(5, ["c", "a", "b"]) == [("c", 2), ("a", 2), ("b", 1)]
    assert split_evenly(0, ["a", "b"]) == [("a", 0), ("b", 0)]


def test_custom_shares_seven_three() -> None:
    shares = [("a", 700), ("b", 300)]
    validate_shares(1000, shares)
    _expect_validation(validate_shares, 1000, [("a", 700), ("b", 299)])


def test_allocate_by_ratio_seventy_thirty() -> None:
    assert allocate_by_ratio(2000, [("a", 70), ("b", 30)]) == [("a", 1400), ("b", 600)]


def test_allocate_by_ratio_refund_ten_yuan() -> None:
    result = allocate_by_ratio(1000, [("a", 40), ("b", 40), ("c", 40)])
    assert result == [("a", 334), ("b", 333), ("c", 333)]


def test_allocate_by_ratio_largest_remainder_tie_by_input_order() -> None:
    assert allocate_by_ratio(100, [("a", 1), ("b", 1), ("c", 1)]) == [
        ("a", 34),
        ("b", 33),
        ("c", 33),
    ]
    assert allocate_by_ratio(100, [("a", 1), ("b", 2)]) == [("a", 33), ("b", 67)]


def test_split_evenly_random_totals_keep_sum() -> None:
    rng = random.Random(20261126)
    for _ in range(60):
        total = rng.randint(0, 5_000_000)
        count = rng.randint(1, 12)
        members = [f"m{index}" for index in range(count)]
        result = split_evenly(total, members)
        assert [member for member, _ in result] == members
        assert sum(share for _, share in result) == total
        assert all(share >= 0 for _, share in result)


def test_allocate_by_ratio_random_totals_keep_sum() -> None:
    rng = random.Random(7)
    for _ in range(60):
        total = rng.randint(0, 5_000_000)
        count = rng.randint(1, 12)
        weights = [(f"m{index}", rng.randint(0, 5000)) for index in range(count)]
        if sum(weight for _, weight in weights) == 0:
            weights[0] = (weights[0][0], 1)
        result = allocate_by_ratio(total, weights)
        assert [member for member, _ in result] == [member for member, _ in weights]
        assert sum(share for _, share in result) == total
        assert all(share >= 0 for _, share in result)


def test_invalid_allocation_inputs() -> None:
    _expect_validation(split_evenly, -1, ["a"])
    _expect_validation(split_evenly, 100, [])
    _expect_validation(split_evenly, 100, ["a", "a"])
    _expect_validation(split_evenly, 100, [""])
    _expect_validation(allocate_by_ratio, 100, [])
    _expect_validation(allocate_by_ratio, 100, [("a", 0)])
    _expect_validation(allocate_by_ratio, 100, [("a", -1)])
    _expect_validation(allocate_by_ratio, -1, [("a", 1)])
    _expect_validation(allocate_by_ratio, 100, [("a", 1), ("a", 1)])
    _expect_validation(validate_shares, 100, [("a", 50)])
    _expect_validation(validate_shares, 100, [("a", 101), ("b", -1)])
    _expect_validation(validate_shares, 100, [("a", 50), ("a", 50)])
    _expect_validation(validate_shares, -1, [])
