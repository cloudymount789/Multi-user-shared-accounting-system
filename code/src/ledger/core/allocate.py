"""分摊算法：均分、按比例分配与份额校验。"""

from __future__ import annotations

from .errors import BusinessError, ErrorCode


def _validate_total(total_cents: object) -> int:
    """总额必须是非负整数分。"""
    if isinstance(total_cents, bool) or not isinstance(total_cents, int) or total_cents < 0:
        raise BusinessError(ErrorCode.E_VALIDATION, "总额必须是非负整数分", "total_cents")
    return total_cents


def _validate_member_ids(member_ids: list[str]) -> None:
    """参与者不能为空、不能重复，标识必须是非空文本。"""
    if isinstance(member_ids, str) or not isinstance(member_ids, (list, tuple)):
        raise BusinessError(ErrorCode.E_VALIDATION, "参与成员必须是列表", "member_ids")
    if not member_ids:
        raise BusinessError(ErrorCode.E_VALIDATION, "参与成员不能为空", "member_ids")
    seen: set[str] = set()
    for member_id in member_ids:
        if not isinstance(member_id, str) or not member_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "成员标识不能为空", "member_ids")
        if member_id in seen:
            raise BusinessError(ErrorCode.E_VALIDATION, f"参与成员重复：{member_id}", "member_ids")
        seen.add(member_id)


def split_evenly(total_cents: int, member_ids: list[str]) -> list[tuple[str, int]]:
    """均分金额，前余数人各多 1 分，顺序与传入成员顺序一致。"""
    total = _validate_total(total_cents)
    _validate_member_ids(member_ids)

    base, remainder = divmod(total, len(member_ids))
    return [
        (member_id, base + (1 if index < remainder else 0))
        for index, member_id in enumerate(member_ids)
    ]


def allocate_by_ratio(total_cents: int, weights: list[tuple[str, int]]) -> list[tuple[str, int]]:
    """按权重分配金额，使用最大余数法，余数相同按传入顺序优先。"""
    total = _validate_total(total_cents)
    if isinstance(weights, str) or not isinstance(weights, (list, tuple)):
        raise BusinessError(ErrorCode.E_VALIDATION, "分配权重必须是列表", "weights")
    if not weights:
        raise BusinessError(ErrorCode.E_VALIDATION, "分配权重不能为空", "weights")

    seen: set[str] = set()
    sum_weight = 0
    for member_id, weight in weights:
        if not isinstance(member_id, str) or not member_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "成员标识不能为空", "weights")
        if member_id in seen:
            raise BusinessError(ErrorCode.E_VALIDATION, f"参与成员重复：{member_id}", "weights")
        seen.add(member_id)
        if isinstance(weight, bool) or not isinstance(weight, int) or weight < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "权重必须是非负整数", "weights")
        sum_weight += weight

    if sum_weight <= 0:
        raise BusinessError(ErrorCode.E_VALIDATION, "权重合计必须大于 0", "weights")

    shares = [total * weight // sum_weight for _, weight in weights]
    remainders = [total * weight % sum_weight for _, weight in weights]
    leftover = total - sum(shares)
    order = sorted(range(len(weights)), key=lambda index: (-remainders[index], index))
    for index in order[:leftover]:
        shares[index] += 1

    return [(member_id, shares[index]) for index, (member_id, _) in enumerate(weights)]


def validate_shares(total_cents: int, shares: list[tuple[str, int]]) -> None:
    """校验分摊：每份非负、参与者不重复、合计等于总额。"""
    total = _validate_total(total_cents)
    if isinstance(shares, str) or not isinstance(shares, (list, tuple)):
        raise BusinessError(ErrorCode.E_VALIDATION, "分摊明细必须是列表", "shares")
    if not shares:
        raise BusinessError(ErrorCode.E_VALIDATION, "分摊明细不能为空", "shares")

    seen: set[str] = set()
    actual = 0
    for member_id, share in shares:
        if not isinstance(member_id, str) or not member_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "成员标识不能为空", "shares")
        if member_id in seen:
            raise BusinessError(ErrorCode.E_VALIDATION, f"参与成员重复：{member_id}", "shares")
        seen.add(member_id)
        if isinstance(share, bool) or not isinstance(share, int) or share < 0:
            raise BusinessError(ErrorCode.E_VALIDATION, "份额必须是非负整数分", "shares")
        actual += share

    if actual != total:
        raise BusinessError(
            ErrorCode.E_VALIDATION,
            f"分摊合计 {actual} 分与总额 {total} 分不一致",
            "shares",
        )
