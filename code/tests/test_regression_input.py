"""输入校验缺陷的回归用例。

对应模糊测试报告 ``test/fuzz/report.json`` 与 ``test/fuzz/repro/`` 下的反例，
覆盖三处问题：自定义分摊、分页参数和日期解析。这些用例在修复前会失败
（``TypeError`` / ``ValueError`` 穿透，或者浮点、布尔被静默转换后通过），
修复后应当全部通过。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import pytest

import helpers as h
from ledger.core.enums import Direction, Role
from ledger.core.errors import BusinessError, ErrorCode
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.transaction import Category
from ledger.services.common import Page, parse_day
from ledger.services.entry_service import EntryService
from ledger.services.query_service import QueryService


@dataclass(frozen=True)
class Scene:
    """三人共享账本场景：账主甲、成员乙丙与一个支出类别。"""

    owner: User
    ledger: Ledger
    members: list[LedgerMember]
    category: Category

    @property
    def member_ids(self) -> list[str]:
        return [member.member_id for member in self.members]


@pytest.fixture()
def scene(repos) -> Scene:
    """建立回归用例使用的共享账本。"""
    owner = h.add_user(repos, nickname="甲")
    ledger = h.add_ledger(repos, owner, name="输入校验回归账本")
    members = [h.add_member(repos, ledger, owner, role=Role.OWNER)]
    for nickname in ("乙", "丙"):
        user = h.add_user(repos, nickname=nickname)
        members.append(h.add_member(repos, ledger, user))
    category = h.add_category(repos, ledger, name="餐饮")
    return Scene(owner, ledger, members, category)


def _expect_validation(call, field: str) -> BusinessError:
    """调用应当抛出指定字段的校验错误，返回异常供进一步核对。"""
    with pytest.raises(BusinessError) as info:
        call()
    error = info.value
    assert error.code == ErrorCode.E_VALIDATION, f"错误码应为 E_VALIDATION：{error}"
    assert error.field == field, f"出错字段应为 {field}：{error}"
    return error


# ---------------------------------------------------------------- 自定义分摊
INVALID_SHARE_CASES = [
    pytest.param(lambda member_id: [None], id="元素为None"),
    pytest.param(lambda member_id: [""], id="元素为空串"),
    pytest.param(lambda member_id: [(member_id,)], id="一元组"),
    pytest.param(lambda member_id: [(member_id, None)], id="份额为None"),
    pytest.param(lambda member_id: [(member_id, "")], id="份额为空串"),
    pytest.param(lambda member_id: 1, id="顶层为整数"),
    pytest.param(lambda member_id: "0", id="顶层为字符串"),
    pytest.param(lambda member_id: ((member_id, 1000),), id="顶层为元组"),
]


@pytest.mark.parametrize("make_shares", INVALID_SHARE_CASES)
def test_custom_shares_reject_invalid_input(repos, scene, make_shares) -> None:
    """REQ-006：分摊条目或容器不合法时只准抛 E_VALIDATION，字段为 shares。"""
    shares = make_shares(scene.member_ids[0])
    service = EntryService(repos)
    _expect_validation(
        lambda: service.preview_custom(
            scene.owner.user_id, scene.ledger.ledger_id, 1000, shares
        ),
        "shares",
    )


@pytest.mark.parametrize(
    ("share", "total_cents"),
    [
        pytest.param(1000.5, 1000, id="浮点1000.5"),
        pytest.param(1000.0, 1000, id="浮点1000.0"),
        pytest.param(True, 1, id="布尔True"),
        pytest.param(False, 1, id="布尔False"),
    ],
)
def test_custom_shares_reject_float_and_bool(
    repos, scene, share: object, total_cents: int
) -> None:
    """REQ-006：份额必须是整数分，浮点不能被 int() 截断，布尔也不能当成 1。"""
    service = EntryService(repos)
    _expect_validation(
        lambda: service.preview_custom(
            scene.owner.user_id,
            scene.ledger.ledger_id,
            total_cents,
            [(scene.member_ids[0], share)],
        ),
        "shares",
    )


def test_create_rejects_invalid_shares(repos, scene) -> None:
    """REQ-006：真实录入与预览共用分摊解析，非法份额同样要被拦下。"""
    service = EntryService(repos)
    _expect_validation(
        lambda: service.create(
            scene.owner.user_id,
            scene.ledger.ledger_id,
            Direction.EXPENSE,
            1000,
            scene.category.category_id,
            scene.member_ids[0],
            shares=[(scene.member_ids[0], 1000.5)],
        ),
        "shares",
    )


def test_valid_custom_shares_still_accepted(repos, scene) -> None:
    """REQ-007：合法二元组仍按成员加入顺序返回，合计等于总额。"""
    service = EntryService(repos)
    lines = service.preview_custom(
        scene.owner.user_id,
        scene.ledger.ledger_id,
        1000,
        [(scene.member_ids[1], 300), (scene.member_ids[0], 700)],
    )
    assert [(line.member_id, line.share_cents) for line in lines] == [
        (scene.member_ids[0], 700),
        (scene.member_ids[1], 300),
    ]


# ------------------------------------------------------------------ 分页参数
@pytest.mark.parametrize(
    ("limit", "offset", "field"),
    [
        pytest.param(None, 0, "limit", id="limit为None"),
        pytest.param(50, None, "offset", id="offset为None"),
        pytest.param(1.0, 0, "limit", id="limit为1.0"),
        pytest.param(1.5, 0, "limit", id="limit为1.5"),
        pytest.param(float("nan"), 0, "limit", id="limit为NaN"),
        pytest.param(True, 0, "limit", id="limit为True"),
        pytest.param(50, 0.0, "offset", id="offset为0.0"),
        pytest.param(50, 1.5, "offset", id="offset为1.5"),
        pytest.param(50, float("inf"), "offset", id="offset为Inf"),
        pytest.param(50, True, "offset", id="offset为True"),
        pytest.param(0, 0, "limit", id="limit为0"),
        pytest.param(-1, 0, "limit", id="limit为负数"),
        pytest.param(501, 0, "limit", id="limit超过500"),
        pytest.param(10**9, 0, "limit", id="limit超大"),
        pytest.param(50, -1, "offset", id="offset为负数"),
        pytest.param(50, -(10**9), "offset", id="offset负超大"),
    ],
)
def test_page_validate_rejects_invalid(limit: object, offset: object, field: str) -> None:
    """分页参数非整数或越界时抛 E_VALIDATION，并指明具体字段。"""
    _expect_validation(lambda: Page(limit=limit, offset=offset).validate(), field)


@pytest.mark.parametrize(
    ("limit", "offset"),
    [(1, 0), (50, 0), (500, 0), (500, 10**9)],
)
def test_page_validate_accepts_valid(limit: int, offset: int) -> None:
    """合法分页参数仍然通过校验。"""
    Page(limit=limit, offset=offset).validate()


def test_query_service_rejects_float_limit(repos, scene) -> None:
    """分页校验要在进入查询切片之前拦下浮点 limit，不能漏到查询层。"""
    service = QueryService(repos)
    _expect_validation(
        lambda: service.query(
            scene.owner.user_id, scene.ledger.ledger_id, None, limit=1.0, offset=0
        ),
        "limit",
    )


# ------------------------------------------------------------------ 日期解析
@pytest.mark.parametrize(
    "value",
    [
        pytest.param(None, id="None"),
        pytest.param(20261005, id="整数"),
        pytest.param(1.5, id="浮点"),
        pytest.param(True, id="布尔"),
        pytest.param(b"2026-10-05", id="字节串"),
        pytest.param(["2026-10-05"], id="列表"),
    ],
)
def test_parse_day_rejects_non_text(value: object) -> None:
    """REQ-011：非字符串日期入参抛 E_VALIDATION，字段为 date。"""
    _expect_validation(lambda: parse_day(value), "date")


def test_parse_day_accepts_text() -> None:
    """合法日期文本仍返回当天零点。"""
    assert parse_day("2026-10-05") == datetime(2026, 10, 5)
