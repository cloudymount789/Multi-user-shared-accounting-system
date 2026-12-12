"""符号执行（CrossHair）报出的两处反例对应的回归用例。

一处是状态机的字符串查表在多张转换表之间取到同一个键，`PENDING` 加
`WITHDRAW` 会先命中还款表，把账主转让的"已取消"错算成"已撤回"；
另一处是金额格式化的负数输出与解析契约不一致。
"""

from __future__ import annotations

import pytest

from ledger.core.enums import RepaymentStatus, TransferStatus
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.money import format_money, parse_money
from ledger.core.states import can_transition, require_transition


def test_string_status_ambiguity_is_rejected() -> None:
    """字符串状态在多个业务对象间含义不同时拒绝转换，不再按表顺序猜测。"""
    with pytest.raises(BusinessError) as excinfo:
        require_transition("PENDING", "WITHDRAW")
    assert excinfo.value.code is ErrorCode.E_VALIDATION
    with pytest.raises(BusinessError):
        can_transition("PENDING", "WITHDRAW")


def test_enum_status_keeps_business_result() -> None:
    """传入枚举时结果不受影响：还款撤回是已撤回，转让撤回是已取消。"""
    assert require_transition(RepaymentStatus.PENDING, "WITHDRAW") == "WITHDRAWN"
    assert require_transition(TransferStatus.PENDING, "WITHDRAW") == "CANCELLED"


def test_negative_display_text_is_not_a_valid_amount() -> None:
    """负号展示文本不属于合法金额；负数只用于展示，不能回填保存。"""
    assert format_money(-1) == "-¥0.01"
    with pytest.raises(BusinessError) as excinfo:
        parse_money("-¥0.01")
    assert excinfo.value.code is ErrorCode.E_VALIDATION
