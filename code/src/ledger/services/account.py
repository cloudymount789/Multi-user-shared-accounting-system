"""账号与个人账本的共用构造逻辑，供身份服务与账本服务复用。"""

from __future__ import annotations

from ledger.core.clock import now
from ledger.core.enums import Direction, LedgerType, MemberStatus, Role
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.ids import new_id
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.transaction import Category
from ledger.infra.repositories import RepositorySet

PHONE_LENGTH = 11

# 新建账本时预置的类别，顺序即界面下拉的排序（REQ-005、REQ-013）
DEFAULT_CATEGORIES: tuple[tuple[str, Direction], ...] = (
    ("餐饮", Direction.EXPENSE),
    ("交通", Direction.EXPENSE),
    ("购物", Direction.EXPENSE),
    ("居住", Direction.EXPENSE),
    ("娱乐", Direction.EXPENSE),
    ("医疗", Direction.EXPENSE),
    ("工资", Direction.INCOME),
    ("其他", Direction.EXPENSE),
)


def normalize_phone(phone: object, field: str = "phone") -> str:
    """校验手机号为 11 位数字并去掉首尾空白（REQ-001、REQ-002）。"""
    if not isinstance(phone, str) or not phone.strip():
        raise BusinessError(ErrorCode.E_VALIDATION, "手机号不能为空", field)
    text = phone.strip()
    if len(text) != PHONE_LENGTH or not text.isdigit():
        raise BusinessError(ErrorCode.E_VALIDATION, "手机号需为 11 位数字", field)
    return text


def mask_phone(phone: object) -> str:
    """按 REQ-024 隐藏手机号中间四位，界面只展示该结果。"""
    if not isinstance(phone, str) or len(phone) != PHONE_LENGTH:
        return ""
    return f"{phone[:3]}****{phone[-4:]}"


def new_member(ledger_id: str, user: User, role: Role, join_seq: int) -> LedgerMember:
    """构造一条正常状态的成员关系，join_seq 决定分摊尾分顺序。"""
    return LedgerMember(
        member_id=new_id(),
        ledger_id=ledger_id,
        user_id=user.user_id,
        role=role,
        status=MemberStatus.ACTIVE,
        display_name=user.nickname,
        join_seq=join_seq,
    )


def add_default_categories(repos: RepositorySet, ledger_id: str) -> list[Category]:
    """为新账本写入默认类别，重复写入由唯一约束拦住。"""
    categories: list[Category] = []
    for index, (name, direction) in enumerate(DEFAULT_CATEGORIES, start=1):
        category = Category(
            category_id=new_id(),
            name=name,
            direction=direction,
            ledger_id=ledger_id,
            sort_order=index,
        )
        repos.categories.add(category)
        categories.append(category)
    return categories


def create_personal_ledger(repos: RepositorySet, user: User, name: str | None = None) -> Ledger:
    """创建默认个人账本，创建者即 OWNER（REQ-001）。"""
    with repos.ledgers.db.transaction():
        ledger = Ledger(
            ledger_id=new_id(),
            name=name or f"{user.nickname}的个人账本",
            type=LedgerType.PERSONAL,
            owner_id=user.user_id,
            created_at=now(),
        )
        repos.ledgers.add(ledger)
        repos.members.add(new_member(ledger.ledger_id, user, Role.OWNER, 1))
        add_default_categories(repos, ledger.ledger_id)
        return ledger
