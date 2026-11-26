"""状态机转换的单元测试。"""

from __future__ import annotations

from ledger.core.enums import (
    RefundStatus,
    RepaymentStatus,
    RequestStatus,
    SettlementStatus,
    TransactionStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.states import (
    REFUND_TRANSITIONS,
    REPAYMENT_TRANSITIONS,
    REQUEST_TRANSITIONS,
    SETTLEMENT_TRANSITIONS,
    TRANSACTION_TRANSITIONS,
    Action,
    can_transition,
    require_transition,
)


def _expect_state(status, action) -> BusinessError:
    try:
        require_transition(status, action)
    except BusinessError as exc:
        assert exc.code == ErrorCode.E_STATE
        return exc
    raise AssertionError(f"应当抛出 E_STATE：{status} {action}")


def test_transaction_legal_transitions() -> None:
    assert TRANSACTION_TRANSITIONS
    for (source, action), target in TRANSACTION_TRANSITIONS.items():
        assert can_transition(source, action)
        assert require_transition(source, action) == target


def test_refund_shares_transaction_table() -> None:
    assert REFUND_TRANSITIONS is TRANSACTION_TRANSITIONS
    for (source, action), target in TRANSACTION_TRANSITIONS.items():
        refund_source = RefundStatus(source.value)
        assert can_transition(refund_source, action)
        assert require_transition(refund_source, action) == target


def test_settlement_legal_transitions() -> None:
    for (source, action), target in SETTLEMENT_TRANSITIONS.items():
        assert can_transition(source, action)
        assert require_transition(source, action) == target


def test_repayment_legal_transitions() -> None:
    for (source, action), target in REPAYMENT_TRANSITIONS.items():
        assert can_transition(source, action)
        assert require_transition(source, action) == target


def test_request_legal_transitions() -> None:
    for (source, action), target in REQUEST_TRANSITIONS.items():
        assert can_transition(source, action)
        assert require_transition(source, action) == target


def test_transaction_illegal_transitions_are_exhaustive() -> None:
    for status in TransactionStatus:
        for action in Action:
            legal = (status, action) in TRANSACTION_TRANSITIONS
            assert can_transition(status, action) is legal
            if not legal:
                _expect_state(status, action)


def test_named_illegal_transitions() -> None:
    named = [
        (TransactionStatus.PENDING_REVIEW, Action.VOID),
        (TransactionStatus.EFFECTIVE, Action.WITHDRAW),
        (RefundStatus.PENDING_REVIEW, Action.VOID),
        (RefundStatus.EFFECTIVE, Action.WITHDRAW),
        (SettlementStatus.CLOSED, Action.CANCEL),
        (SettlementStatus.CANCELLED, Action.LOCK),
        (RepaymentStatus.CONFIRMED, Action.WITHDRAW),
        (RequestStatus.APPROVED, Action.REJECT),
    ]
    for status, action in named:
        assert not can_transition(status, action)
        _expect_state(status, action)


def test_state_error_message_is_chinese() -> None:
    exc = _expect_state(TransactionStatus.PENDING_REVIEW, Action.VOID)
    assert "待审核" in str(exc)
    assert "作废" in str(exc)
    assert exc.field == "status"
