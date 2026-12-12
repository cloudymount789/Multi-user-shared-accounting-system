"""跨模块端到端集成测试：真实 SQLite 文件库上的三人分摊、退款结算与并发确认。

自底向上串起 infra.db、infra.repositories、domain（transaction/refund/settlement）
与 services（identity、ledger、entry、review、refund、settlement、query），
对应 REQ-005、REQ-007、REQ-008、REQ-011、REQ-012、REQ-015、REQ-017、
REQ-018、REQ-019 与 REQ-021。

三个场景的业务动作都通过服务层公开方法完成，读校验走服务视图或仓储；
数据库用 tempfile 在工作区 lab04/.tmp 下建真实文件库，不使用 :memory:。
并发场景的“两笔各 60 元待确认登记”受服务层待确认额度校验限制，第二笔
无法再经服务登记，按仓储补写构造，确认动作仍全部走服务层，详见该用例注释。
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest

from ledger.core.clock import now
from ledger.core.enums import (
    Direction,
    LedgerType,
    RefundStatus,
    RepaymentStatus,
    ReviewAction,
    Role,
    SettlementStatus,
    TargetType,
    TransactionStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.ids import new_id
from ledger.domain.identity import Ledger, LedgerMember, User
from ledger.domain.settlement import Repayment
from ledger.domain.transaction import Category, Transaction
from ledger.infra.db import Database
from ledger.infra.repositories import RepositorySet
from ledger.services.audit_service import AuditService
from ledger.services.entry_service import EntryService
from ledger.services.identity_service import IdentityService
from ledger.services.ledger_service import LedgerService
from ledger.services.query_service import QueryService
from ledger.services.refund_service import RefundService
from ledger.services.review_service import ReviewService
from ledger.services.settlement_service import SettlementService
from ledger.services.views import BalanceCard

PASSWORD = "Passw0rd!"


# ---------------------------------------------------------------- 测试基础设施


def _unique_temp_dir(parent: Path) -> Path:
    """用 tempfile 取唯一目录名，再用默认权限建目录。

    Windows 版 tempfile.mkdtemp 会按 0700 建目录；在当前沙箱下这样建出的目录
    连创建进程自己都读不了（WinError 5），所以先借 mkstemp 占一个唯一名字，
    删掉占位文件后再用 os.makedirs 建目录。
    """
    descriptor, name = tempfile.mkstemp(prefix="ledger-integration-", dir=str(parent))
    os.close(descriptor)
    os.unlink(name)
    os.makedirs(name)
    return Path(name)


def _temp_root() -> Path:
    """在工作区 lab04/.tmp 下建临时目录；该处不可写时退回 tempfile 默认目录。"""
    workspace_tmp = Path(__file__).resolve().parents[4] / ".tmp"
    try:
        workspace_tmp.mkdir(parents=True, exist_ok=True)
        return _unique_temp_dir(workspace_tmp)
    except OSError:
        return _unique_temp_dir(Path(tempfile.gettempdir()))


@pytest.fixture()
def db_path() -> Iterator[Path]:
    """每个用例一个独立临时目录与一个真实文件库路径。"""
    root = _temp_root()
    try:
        yield root / "ledger.db"
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture()
def database(db_path: Path) -> Iterator[Database]:
    """建库并迁移后的文件库连接。"""
    db = Database(str(db_path))
    db.migrate()
    try:
        yield db
    finally:
        db.close()


def _check(actual: object, expected: object, label: str) -> None:
    """带中文标签的等值断言，失败信息给出实际值与期望值。"""
    assert actual == expected, f"{label}：实际 {actual!r}，期望 {expected!r}"


def _net_by_name(cards: list[BalanceCard]) -> dict[str, int]:
    """把成员往来卡片转换成姓名到净额的映射。"""
    return {card.name: card.balance.net_cents for card in cards}


# ---------------------------------------------------------------- 场景构造


@dataclass(frozen=True)
class ThreeMemberLedger:
    """三人共享账本场景：甲为账主，乙被指定为管理员，丙为普通成员。"""

    owner: User
    user_b: User
    user_c: User
    ledger: Ledger
    owner_member: LedgerMember
    member_b: LedgerMember
    member_c: LedgerMember
    category: Category
    transaction: Transaction

    @property
    def ledger_id(self) -> str:
        return self.ledger.ledger_id

    @property
    def member_ids(self) -> list[str]:
        return [self.owner_member.member_id, self.member_b.member_id, self.member_c.member_id]


def _expense_category(repos: RepositorySet, ledger_id: str) -> Category:
    """取账本默认的“餐饮”支出类别，避免硬编码主键。"""
    for category in repos.categories.list_by_ledger(ledger_id, Direction.EXPENSE):
        if category.name == "餐饮":
            return category
    raise AssertionError(f"账本 {ledger_id} 缺少默认支出类别“餐饮”")


def _build_three_member_ledger(database: Database) -> ThreeMemberLedger:
    """注册三人、建共享账本、邀请并接受、指定乙为管理员、录入 120 元待审核支出。"""
    repos = RepositorySet.build(database)
    identity = IdentityService(repos)
    owner = identity.register("13800002001", PASSWORD, "甲")
    user_b = identity.register("13800002002", PASSWORD, "乙")
    user_c = identity.register("13800002003", PASSWORD, "丙")

    ledgers = LedgerService(repos)
    ledger = ledgers.create(owner.user_id, "三人旅行账本", LedgerType.SHARED)
    for user in (user_b, user_c):
        invitation = ledgers.invite(owner.user_id, ledger.ledger_id, user.phone)
        ledgers.accept_invitation(user.user_id, invitation.token)

    owner_member = repos.members.by_ledger_user(ledger.ledger_id, owner.user_id)
    member_b = repos.members.by_ledger_user(ledger.ledger_id, user_b.user_id)
    member_c = repos.members.by_ledger_user(ledger.ledger_id, user_c.user_id)
    assert owner_member is not None and member_b is not None and member_c is not None
    ledgers.set_role(owner.user_id, ledger.ledger_id, member_b.member_id, Role.ADMIN)

    category = _expense_category(repos, ledger.ledger_id)
    entry = EntryService(repos)
    transaction = entry.create(
        owner.user_id,
        ledger.ledger_id,
        Direction.EXPENSE,
        12000,
        category.category_id,
        owner_member.member_id,
        [owner_member.member_id, member_b.member_id, member_c.member_id],
        note="门票",
    )
    return ThreeMemberLedger(
        owner=owner,
        user_b=user_b,
        user_c=user_c,
        ledger=ledger,
        owner_member=owner_member,
        member_b=member_b,
        member_c=member_c,
        category=category,
        transaction=transaction,
    )


# ---------------------------------------------------------------- 场景一


def test_三人分摊与还款闭环(database: Database) -> None:
    """REQ-005/007/008/012/015/017/018：120 元三人分摊，审核后还款结清。"""
    repos = RepositorySet.build(database)
    scenario = _build_three_member_ledger(database)
    ledger_id = scenario.ledger_id
    entry = EntryService(repos)
    review = ReviewService(repos)
    settlement = SettlementService(repos)
    query = QueryService(repos)

    # 1. 成员与角色：三人都是有效成员，乙在提交前被指定为管理员
    member_cards = {
        card.member.user_id: card
        for card in LedgerService(repos).members(scenario.owner.user_id, ledger_id)
    }
    _check(len(member_cards), 3, "在册成员数")
    _check(scenario.ledger.owner_id, scenario.owner.user_id, "共享账本账主")
    _check(member_cards[scenario.user_b.user_id].member.role, Role.ADMIN, "乙的账本角色")
    _check(member_cards[scenario.user_c.user_id].member.role, Role.MEMBER, "丙的账本角色")

    # 2. 提交：共享支出进入待审核，三人各 40 元，付款人与录入者分离
    pending_detail = entry.detail(scenario.owner.user_id, scenario.transaction.transaction_id)
    _check(
        pending_detail.row.transaction.status,
        TransactionStatus.PENDING_REVIEW,
        "提交后的收支状态",
    )
    _check(pending_detail.row.transaction.amount_cents, 12000, "支出总额（分）")
    _check(
        pending_detail.row.transaction.payer_member_id,
        scenario.owner_member.member_id,
        "实际付款成员",
    )
    _check(pending_detail.row.transaction.recorder_id, scenario.owner.user_id, "录入者")
    _check(
        [(line.display_name, line.share_cents) for line in pending_detail.splits],
        [("甲", 4000), ("乙", 4000), ("丙", 4000)],
        "三人均分结果",
    )
    _check(
        [record.action for record in pending_detail.reviews],
        [ReviewAction.SUBMIT],
        "提交审核留痕",
    )

    # 3. 管理员审核通过，状态与历史都要落库
    pending_rows = review.pending(scenario.user_b.user_id, ledger_id)
    _check([row.target_id for row in pending_rows], [scenario.transaction.transaction_id], "待审核列表")
    review.approve(
        scenario.user_b.user_id,
        TargetType.TRANSACTION,
        pending_rows[0].target_id,
        pending_rows[0].version,
    )
    approved_detail = entry.detail(scenario.owner.user_id, scenario.transaction.transaction_id)
    _check(
        approved_detail.row.transaction.status,
        TransactionStatus.EFFECTIVE,
        "审核通过后的收支状态",
    )
    _check(
        [record.action for record in approved_detail.reviews],
        [ReviewAction.SUBMIT, ReviewAction.APPROVE],
        "审核历史",
    )
    _check(
        [line.share_cents for line in approved_detail.splits],
        [4000, 4000, 4000],
        "审核后分摊不变",
    )

    # 4. 个人消费与成员往来：甲消费 40 元、待收 80 元
    moment = now()
    month_start = date(moment.year, moment.month, 1)
    summary_a = query.personal_summary(
        scenario.owner.user_id, ledger_id, moment.year, moment.month
    )
    _check(summary_a.gross_consumption_cents, 4000, "甲的当月消费（分）")
    _check(summary_a.income_cents, 0, "甲的当月普通收入（分）")
    summary_b = query.personal_summary(
        scenario.user_b.user_id, ledger_id, moment.year, moment.month
    )
    _check(summary_b.gross_consumption_cents, 4000, "乙的当月消费（分）")

    stats = {
        row.statistics.member_id: row.statistics
        for row in query.member_statistics(
            scenario.owner.user_id, ledger_id, month_start, moment.date()
        )
    }
    stats_a = stats[scenario.owner_member.member_id]
    _check((stats_a.paid_cents, stats_a.share_cents), (12000, 4000), "甲的实付与承担")
    _check(
        (stats_a.receivable_cents, stats_a.payable_cents),
        (8000, 0),
        "甲审核后的应收与应付",
    )
    stats_b = stats[scenario.member_b.member_id]
    _check(
        (stats_b.receivable_cents, stats_b.payable_cents),
        (0, 4000),
        "乙审核后的应收与应付",
    )

    before_repay = _net_by_name(settlement.balances(scenario.owner.user_id, ledger_id))
    _check(before_repay, {"甲": 8000, "乙": -4000, "丙": -4000}, "还款前的成员往来净额")

    # 5. 生成方案并锁定，转账建议两人各付甲 40 元
    plan = settlement.create(scenario.owner.user_id, ledger_id)
    _check(plan.status, SettlementStatus.DRAFT, "方案生成后的状态")
    _check(
        {
            (item.from_member_id, item.to_member_id, item.amount_cents)
            for item in plan.items
        },
        {
            (scenario.member_b.member_id, scenario.owner_member.member_id, 4000),
            (scenario.member_c.member_id, scenario.owner_member.member_id, 4000),
        },
        "转账建议",
    )
    settlement.lock(scenario.owner.user_id, plan.settlement_id, plan.version)
    locked = repos.settlements.by_id(plan.settlement_id)
    _check(locked.status, SettlementStatus.LOCKED, "锁定后的方案状态")
    _check(locked.version, 2, "锁定后的方案版本")

    # 6. 乙登记 40 元，确认前欠款不变，确认后甲待收降到 40 元
    item_b = next(
        item for item in plan.items if item.from_member_id == scenario.member_b.member_id
    )
    repayment_b = settlement.register_repayment(scenario.user_b.user_id, item_b.item_id, 4000)
    _check(repayment_b.status, RepaymentStatus.PENDING, "乙登记还款的状态")
    _check(repayment_b.amount_cents, 4000, "乙登记还款的金额（分）")
    after_register = _net_by_name(settlement.balances(scenario.owner.user_id, ledger_id))
    _check(after_register, {"甲": 8000, "乙": -4000, "丙": -4000}, "乙登记未确认时的净额")
    view = settlement.current(scenario.owner.user_id, ledger_id)
    line_b = next(line for line in view.lines if line.item.item_id == item_b.item_id)
    _check((line_b.paid_cents, line_b.remaining_cents), (0, 4000), "乙确认前的已付与剩余")

    settlement.confirm_repayment(scenario.owner.user_id, repayment_b.repayment_id, 1)
    after_confirm_b = _net_by_name(settlement.balances(scenario.owner.user_id, ledger_id))
    _check(after_confirm_b, {"甲": 4000, "乙": 0, "丙": -4000}, "乙确认后的成员往来净额")

    # 7. 丙同样登记并确认，甲待收归零，方案归档
    item_c = next(
        item for item in plan.items if item.from_member_id == scenario.member_c.member_id
    )
    repayment_c = settlement.register_repayment(scenario.user_c.user_id, item_c.item_id, 4000)
    settlement.confirm_repayment(scenario.owner.user_id, repayment_c.repayment_id, 1)
    after_confirm_c = _net_by_name(settlement.balances(scenario.owner.user_id, ledger_id))
    _check(after_confirm_c, {"甲": 0, "乙": 0, "丙": 0}, "两笔确认后的成员往来净额")
    _check(
        repos.settlements.by_id(plan.settlement_id).status,
        SettlementStatus.CLOSED,
        "全部结清后的方案状态",
    )
    _check(settlement.current(scenario.owner.user_id, ledger_id), None, "结清后的当前方案")
    summary_after = query.personal_summary(
        scenario.owner.user_id, ledger_id, moment.year, moment.month
    )
    _check(
        (summary_after.gross_consumption_cents, summary_after.income_cents),
        (4000, 0),
        "收回垫款后的消费与普通收入",
    )

    # 8. 操作日志：提交与审核各留一条，操作者可追溯
    logs = AuditService(repos).query(scenario.owner.user_id, ledger_id)
    actions = {log.action for log in logs}
    _check({"CREATE", "APPROVE"} <= actions, True, "操作日志包含提交与审核两类动作")
    submit_logs = [
        log
        for log in logs
        if log.action == "CREATE" and log.target_id == scenario.transaction.transaction_id
    ]
    approve_logs = [
        log
        for log in logs
        if log.action == "APPROVE"
        and log.target_type == "TRANSACTION"
        and log.target_id == scenario.transaction.transaction_id
    ]
    _check(len(submit_logs), 1, "提交日志条数")
    _check(len(approve_logs), 1, "审核日志条数")
    _check(submit_logs[0].actor_id, scenario.owner.user_id, "提交日志操作者")
    _check(approve_logs[0].actor_id, scenario.user_b.user_id, "审核日志操作者")


# ---------------------------------------------------------------- 场景二


def test_部分退款与结算快照(database: Database) -> None:
    """REQ-011/014/017/018/019：沿用场景一的三人账本，30 元退款按人各 10 元后再结算。"""
    repos = RepositorySet.build(database)
    scenario = _build_three_member_ledger(database)
    ledger_id = scenario.ledger_id
    transaction_id = scenario.transaction.transaction_id
    entry = EntryService(repos)
    review = ReviewService(repos)
    refunds = RefundService(repos)
    settlement = SettlementService(repos)
    query = QueryService(repos)

    # 1. 先让 120 元支出生效，退款才有可退依据
    submitted = repos.transactions.by_id(transaction_id, with_splits=True)
    review.approve(
        scenario.user_b.user_id, TargetType.TRANSACTION, transaction_id, submitted.version
    )
    _check(
        repos.transactions.by_id(transaction_id).status,
        TransactionStatus.EFFECTIVE,
        "原支出生效状态",
    )
    before_refund = {
        balance.member_id: balance
        for balance in refunds.remaining(scenario.owner.user_id, transaction_id)
    }
    _check(
        {balance.refundable_cents for balance in before_refund.values()},
        {4000},
        "退款前逐人剩余可退（分）",
    )

    # 2. 登记 30 元共享退款，按剩余份额比例分给三人各 10 元
    received_at = now().date()
    refund = refunds.register(
        scenario.owner.user_id, transaction_id, 3000, received_at
    )
    _check(refund.status, RefundStatus.PENDING_REVIEW, "退款登记状态")
    _check(refund.amount_cents, 3000, "退款金额（分）")
    _check(
        (refund.payer_member_id, refund.recorder_id),
        (scenario.owner_member.member_id, scenario.owner.user_id),
        "退款收款人与登记人",
    )
    _check(
        sorted(allocation.amount_cents for allocation in refund.allocations),
        [1000, 1000, 1000],
        "退款逐人分配（分）",
    )

    # 3. 待审核退款不冲减消费、不占用可退额
    pending_summary = query.personal_summary(
        scenario.owner.user_id, ledger_id, received_at.year, received_at.month
    )
    _check(
        (pending_summary.gross_consumption_cents, pending_summary.refund_amount_cents),
        (4000, 0),
        "待审核退款前的消费与退款",
    )
    pending_remaining = {
        balance.member_id: balance
        for balance in refunds.remaining(scenario.owner.user_id, transaction_id)
    }
    _check(
        {balance.refundable_cents for balance in pending_remaining.values()},
        {4000},
        "待审核退款不占用剩余可退",
    )

    # 4. 管理员审核通过，逐人累计退 10 元、剩余可退 30 元
    pending_rows = review.pending(scenario.user_b.user_id, ledger_id)
    _check([row.target_id for row in pending_rows], [refund.refund_id], "待审核退款列表")
    review.approve(
        scenario.user_b.user_id,
        TargetType.REFUND,
        pending_rows[0].target_id,
        pending_rows[0].version,
    )
    approved_refund = repos.refunds.by_id(refund.refund_id, with_allocations=True)
    _check(approved_refund.status, RefundStatus.EFFECTIVE, "退款审核后的状态")
    balances = {
        balance.member_id: balance
        for balance in refunds.remaining(scenario.owner.user_id, transaction_id)
    }
    for member, name in (
        (scenario.owner_member, "甲"),
        (scenario.member_b, "乙"),
        (scenario.member_c, "丙"),
    ):
        balance = balances[member.member_id]
        _check(
            (balance.refunded_total_cents, balance.refundable_cents),
            (1000, 3000),
            f"{name}的累计已退与剩余可退（分）",
        )
    _check(
        sum(balance.refundable_cents for balance in balances.values()),
        9000,
        "三人剩余可退合计（分）",
    )
    after_refund = query.personal_summary(
        scenario.owner.user_id, ledger_id, received_at.year, received_at.month
    )
    _check(
        (
            after_refund.gross_consumption_cents,
            after_refund.refund_amount_cents,
            after_refund.net_consumption_cents,
        ),
        (4000, 1000, 3000),
        "退款生效后甲的消费、退款与净消费",
    )

    # 5. 退款后成员净额：甲 6000，乙丙各 -3000
    net_after_refund = _net_by_name(settlement.balances(scenario.owner.user_id, ledger_id))
    _check(net_after_refund, {"甲": 6000, "乙": -3000, "丙": -3000}, "退款后的成员净额")

    # 6. 生成方案并锁定，快照保存当时的成员净额
    plan = settlement.create(scenario.owner.user_id, ledger_id)
    _check(plan.status, SettlementStatus.DRAFT, "方案生成后的状态")
    _check(
        {
            (item.from_member_id, item.to_member_id, item.amount_cents)
            for item in plan.items
        },
        {
            (scenario.member_b.member_id, scenario.owner_member.member_id, 3000),
            (scenario.member_c.member_id, scenario.owner_member.member_id, 3000),
        },
        "退款后的转账建议",
    )
    settlement.lock(scenario.owner.user_id, plan.settlement_id, plan.version)
    snapshot = repos.settlements.snapshot(plan.settlement_id)
    assert snapshot is not None, "锁定后应当保存结算快照"
    _check(
        {row["member_id"]: row["net_cents"] for row in snapshot.balance_rows()},
        {
            scenario.owner_member.member_id: 6000,
            scenario.member_b.member_id: -3000,
            scenario.member_c.member_id: -3000,
        },
        "快照中的成员净额",
    )
    _check(
        snapshot.ledger_version,
        repos.ledgers.by_id(ledger_id).version,
        "快照中的账目版本",
    )
    _check(snapshot.transaction_id_list(), [transaction_id], "快照纳入的原支出")
    _check(entry.detail(scenario.owner.user_id, transaction_id).is_locked, True, "原支出锁定标记")

    # 7. 确认一笔 30 元收款，方案状态推进到部分已还，快照保持不变
    item_b = next(
        item for item in plan.items if item.from_member_id == scenario.member_b.member_id
    )
    repayment = settlement.register_repayment(scenario.user_b.user_id, item_b.item_id, 3000)
    confirmed = settlement.confirm_repayment(scenario.owner.user_id, repayment.repayment_id, 1)
    _check(confirmed.status, RepaymentStatus.CONFIRMED, "收款确认后的登记状态")
    _check(
        repos.settlements.by_id(plan.settlement_id).status,
        SettlementStatus.PARTIALLY_PAID,
        "确认一笔后的方案状态",
    )
    view = settlement.current(scenario.owner.user_id, ledger_id)
    _check(view.status_text, "部分已还", "方案状态文案")
    line_b = next(line for line in view.lines if line.item.item_id == item_b.item_id)
    _check((line_b.paid_cents, line_b.remaining_cents), (3000, 0), "乙那笔的已付与剩余")
    _check(
        _net_by_name(settlement.balances(scenario.owner.user_id, ledger_id)),
        {"甲": 3000, "乙": 0, "丙": -3000},
        "确认一笔后的成员净额",
    )
    _check(
        repos.settlements.snapshot(plan.settlement_id).member_balances,
        snapshot.member_balances,
        "确认收款后快照不变",
    )


# ---------------------------------------------------------------- 场景三


def _concurrent_confirm(
    db_path: Path,
    owner_id: str,
    repayment_ids: tuple[str, str],
) -> dict[str, tuple[str, object]]:
    """两个线程各开一个 Database 连同一个文件库，同时确认一笔还款。"""
    outcomes: dict[str, tuple[str, object]] = {}
    outcomes_lock = threading.Lock()
    barrier = threading.Barrier(len(repayment_ids))

    def worker(repayment_id: str) -> None:
        worker_db = Database(str(db_path))
        try:
            worker_service = SettlementService(RepositorySet.build(worker_db))
            barrier.wait(timeout=10)
            try:
                result = worker_service.confirm_repayment(owner_id, repayment_id, 1)
                outcome: tuple[str, object] = ("confirmed", result)
            except BusinessError as exc:
                outcome = ("error", exc)
            except Exception as exc:  # pylint: disable=broad-except
                outcome = ("unexpected", exc)
            with outcomes_lock:
                outcomes[repayment_id] = outcome
        finally:
            worker_db.close()

    threads = [
        threading.Thread(target=worker, args=(repayment_id,), name=f"confirm-{index}")
        for index, repayment_id in enumerate(repayment_ids)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    for thread in threads:
        assert not thread.is_alive(), f"并发线程 {thread.name} 未在 30 秒内结束"
    return outcomes


def test_并发确认(database: Database, db_path: Path) -> None:
    """REQ-021：80 元应付上两笔各 60 元的确认并发，只能一笔生效且不留下半截写入。"""
    repos = RepositorySet.build(database)
    identity = IdentityService(repos)
    owner = identity.register("13800003001", PASSWORD, "甲")
    payer = identity.register("13800003002", PASSWORD, "乙")
    ledgers = LedgerService(repos)
    ledger = ledgers.create(owner.user_id, "两人分摊账本", LedgerType.SHARED)
    invitation = ledgers.invite(owner.user_id, ledger.ledger_id, payer.phone)
    ledgers.accept_invitation(payer.user_id, invitation.token)
    owner_member = repos.members.by_ledger_user(ledger.ledger_id, owner.user_id)
    payer_member = repos.members.by_ledger_user(ledger.ledger_id, payer.user_id)
    assert owner_member is not None and payer_member is not None
    ledger_id = ledger.ledger_id

    # 1. 甲垫付 160 元、两人各承担 80 元，乙因此欠甲 80 元
    entry = EntryService(repos)
    transaction = entry.create(
        owner.user_id,
        ledger_id,
        Direction.EXPENSE,
        16000,
        _expense_category(repos, ledger_id).category_id,
        owner_member.member_id,
        [owner_member.member_id, payer_member.member_id],
        note="共同采购",
    )
    review = ReviewService(repos)
    review.approve(owner.user_id, TargetType.TRANSACTION, transaction.transaction_id, 1)
    settlement = SettlementService(repos)
    plan = settlement.create(owner.user_id, ledger_id)
    settlement.lock(owner.user_id, plan.settlement_id, plan.version)
    locked = repos.settlements.by_id(plan.settlement_id, with_children=True)
    _check(
        [(item.from_member_id, item.to_member_id, item.amount_cents) for item in locked.items],
        [(payer_member.member_id, owner_member.member_id, 8000)],
        "80 元应付的转账建议",
    )
    item = locked.items[0]

    # 2. 第一笔 60 元登记走服务层；第二笔 60 元会被待确认额度拦下，这是当前实现的边界
    first = settlement.register_repayment(payer.user_id, item.item_id, 6000)
    _check(first.status, RepaymentStatus.PENDING, "第一笔 60 元登记状态")
    with pytest.raises(BusinessError) as caught:
        settlement.register_repayment(payer.user_id, item.item_id, 6000)
    _check(caught.value.code, ErrorCode.E_LIMIT, "第二笔 60 元登记被拒绝的错误码")

    # 3. 为复现 REQ-021 的并发确认场景，按仓储补一笔待确认登记；确认动作仍走服务层
    second = Repayment(
        repayment_id=new_id(),
        settlement_id=plan.settlement_id,
        item_id=item.item_id,
        payer_id=payer_member.member_id,
        payee_id=owner_member.member_id,
        amount_cents=6000,
    )
    repos.settlements.add_repayment(second)
    _check(
        len(repos.settlements.list_repayments(plan.settlement_id)),
        2,
        "并发前的待确认登记数",
    )

    # 4. 两个连接并发确认，只有一笔成功
    outcomes = _concurrent_confirm(
        db_path, owner.user_id, (first.repayment_id, second.repayment_id)
    )
    _check(
        sorted(status for status, _ in outcomes.values()),
        ["confirmed", "error"],
        "两个并发确认的结果分布",
    )
    winner_id = next(
        repayment_id
        for repayment_id, (status, _) in outcomes.items()
        if status == "confirmed"
    )
    loser_id = next(
        repayment_id for repayment_id, (status, _) in outcomes.items() if status == "error"
    )
    loser_error = outcomes[loser_id][1]
    assert isinstance(loser_error, BusinessError), f"失败方应抛业务异常，实际 {loser_error!r}"
    assert loser_error.code in (ErrorCode.E_CONFLICT, ErrorCode.E_LIMIT), (
        f"失败方错误码实际 {loser_error.code}，期望 E_CONFLICT 或 E_LIMIT"
    )

    # 5. 欠款不为负：只确认了 6000 分，剩余应付 2000 分
    stored = repos.settlements.by_id(plan.settlement_id, with_children=True)
    confirmed_cents = sum(
        repayment.amount_cents
        for repayment in stored.repayments
        if repayment.status is RepaymentStatus.CONFIRMED
    )
    _check(confirmed_cents, 6000, "已确认还款合计（分）")
    assert confirmed_cents <= item.amount_cents, (
        f"已确认额 {confirmed_cents} 分超过应付额 {item.amount_cents} 分"
    )
    remaining_cents = item.amount_cents - confirmed_cents
    _check(remaining_cents, 2000, "并发确认后的剩余应付（分）")
    _check(stored.status, SettlementStatus.PARTIALLY_PAID, "方案状态推进")
    _check(stored.version, 4, "方案版本只被一次确认推进")

    # 6. 失败方没有留下部分写入：登记、确认、日志都保持未生效
    winner = repos.settlements.repayment(winner_id)
    loser = repos.settlements.repayment(loser_id)
    _check(winner.status, RepaymentStatus.CONFIRMED, "成功方登记状态")
    _check(loser.status, RepaymentStatus.PENDING, "失败方登记状态")
    _check(loser.version, 1, "失败方登记版本")
    assert repos.settlements.confirmation(winner_id) is not None, "成功方应留下收款确认"
    _check(repos.settlements.confirmation(loser_id), None, "失败方不应留下收款确认")
    _check(
        [confirmation.repayment_id for confirmation in repos.settlements.confirmations(plan.settlement_id)],
        [winner_id],
        "确认记录只落一条",
    )
    confirm_logs = [
        log for log in repos.logs.query(ledger_id=ledger_id) if log.action == "CONFIRM"
    ]
    _check(len(confirm_logs), 1, "确认日志只落一条")

    # 7. 往来净额：甲应收 20 元、乙应付 20 元，欠款没有变成负数
    nets = _net_by_name(settlement.balances(owner.user_id, ledger_id))
    _check(nets, {"甲": 2000, "乙": -2000}, "并发确认后的成员往来净额")
    assert nets["乙"] <= 0 and -nets["乙"] == 2000, (
        f"乙的剩余欠款应为 2000 分，实际净额 {nets['乙']} 分"
    )
