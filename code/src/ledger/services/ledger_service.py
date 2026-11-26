"""账本服务：创建账本、成员管理、邀请、角色、账主转让、退出与移出。

业务规则对应 REQ-001（个人账与共享账）、REQ-002（邀请及同意加入）、
REQ-003（退出与移出检查）、REQ-004（三类角色与转让）、REQ-024（权限与信息隔离）。
写操作都在事务内完成，权限统一走 AccessGuard，关键动作写操作日志。
"""

from __future__ import annotations

import secrets
from datetime import timedelta

from ledger.core.clock import now
from ledger.core.enums import (
    Direction,
    InvitationStatus,
    LedgerStatus,
    LedgerType,
    MemberStatus,
    RefundStatus,
    RepaymentStatus,
    Role,
    SettlementStatus,
    TargetType,
    TransactionStatus,
    TransferStatus,
)
from ledger.core.errors import BusinessError, ErrorCode
from ledger.core.events import DomainEvent, EventBus
from ledger.core.ids import new_id
from ledger.core.money import format_money
from ledger.core.policy import PermissionAction
from ledger.domain.identity import (
    ExitCheckResult,
    Invitation,
    Ledger,
    LedgerMember,
    OwnershipTransfer,
    User,
)
from ledger.domain.refund import CorrectionRequest, Refund
from ledger.domain.services import SettlementCalculator
from ledger.domain.settlement import Repayment
from ledger.domain.transaction import Category, Transaction
from ledger.infra.repositories import RepositorySet
from ledger.services.views import LedgerCard, MemberCard
from ledger.services.common import AccessGuard, write_log

INVITATION_DAYS = 7

from ledger.services.account import (  # noqa: E402  pylint: disable=wrong-import-position
    DEFAULT_CATEGORIES,
    PHONE_LENGTH,
    add_default_categories,
    create_personal_ledger,
    mask_phone,
    new_member,
    normalize_phone,
)

_OPEN_SETTLEMENT_STATUSES = (
    SettlementStatus.DRAFT,
    SettlementStatus.LOCKED,
    SettlementStatus.PARTIALLY_PAID,
)


def _parse_role(role: Role | str) -> Role:
    """把角色参数转换为枚举，非法值抛 E_VALIDATION。"""
    if isinstance(role, Role):
        return role
    try:
        return Role(str(role))
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.E_VALIDATION, "角色只能是 OWNER、ADMIN 或 MEMBER", "role"
        ) from exc


class LedgerService:
    """账本用例编排（REQ-001、REQ-002、REQ-003、REQ-004、REQ-024）。

    构造时接受 RepositorySet、可选的 AccessGuard 与 EventBus，
    测试可以直接注入共享的事件总线来观察 MemberExited 等事件。
    """

    def __init__(
        self,
        repos: RepositorySet,
        guard: AccessGuard | None = None,
        events: EventBus | None = None,
    ) -> None:
        self.repos = repos
        self.guard = guard or AccessGuard(repos)
        self.events = events

    # ------------------------------------------------------------------ 创建与查询

    def create(self, actor_id: str, name: str, ledger_type: LedgerType | str) -> Ledger:
        """创建账本，创建者自动成为 OWNER 并写入默认类别（REQ-001）。"""
        if not isinstance(name, str) or not name.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "账本名称不能为空", "name")
        try:
            kind = ledger_type if isinstance(ledger_type, LedgerType) else LedgerType(str(ledger_type))
        except ValueError as exc:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "账本类型只能是 PERSONAL 或 SHARED", "ledger_type"
            ) from exc
        user = self.guard.user(actor_id)
        with self.repos.ledgers.db.transaction():
            ledger = Ledger(
                ledger_id=new_id(),
                name=name.strip(),
                type=kind,
                owner_id=actor_id,
                created_at=now(),
            )
            self.repos.ledgers.add(ledger)
            self.repos.members.add(new_member(ledger.ledger_id, user, Role.OWNER, 1))
            add_default_categories(self.repos, ledger.ledger_id)
            write_log(
                self.repos,
                actor_id,
                ledger.ledger_id,
                "CREATE_LEDGER",
                "LEDGER",
                ledger.ledger_id,
                after={"name": ledger.name, "type": str(kind)},
            )
            return ledger

    def list_for_user(self, actor_id: str) -> list[LedgerCard]:
        """列出当前用户可进入的账本，附当前角色、成员数与待办数（REQ-001）。

        已退出成员仍能看到本人参与过的旧账，用于处理本人款项与查看历史（REQ-003、REQ-024）。
        """
        self.guard.user(actor_id)
        cards: list[LedgerCard] = []
        for ledger in self.repos.ledgers.list_for_user(actor_id):
            member = self.repos.members.by_ledger_user(ledger.ledger_id, actor_id)
            if member is None or member.status is MemberStatus.INVITED:
                continue
            cards.append(self._card(ledger, member))
        return cards

    def get(self, actor_id: str, ledger_id: str) -> LedgerCard:
        """按标识取账本卡片，非成员不能打开（REQ-001、REQ-024）。"""
        ledger = self.guard.ledger(ledger_id)
        member = self.repos.members.by_ledger_user(ledger_id, actor_id)
        if member is None or member.status is MemberStatus.INVITED:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "你不是该账本的成员", "ledger_id")
        return self._card(ledger, member)

    def members(self, actor_id: str, ledger_id: str) -> list[MemberCard]:
        """列出账本成员，手机号按 REQ-024 脱敏，退出成员保留历史行。"""
        self.guard.require(actor_id, ledger_id, PermissionAction.VIEW)
        cards: list[MemberCard] = []
        for member in self.repos.members.list_by_ledger(ledger_id):
            if member.status is MemberStatus.INVITED:
                continue
            cards.append(self._member_card(member, actor_id))
        return cards

    def _card(self, ledger: Ledger, member: LedgerMember) -> LedgerCard:
        """组装账本卡片，待办数包含待审核收支、待审核退款与待处理更正。"""
        return LedgerCard(
            ledger=ledger,
            role=member.role,
            member_count=self._member_count(ledger.ledger_id),
            pending_count=self._pending_count(ledger.ledger_id),
        )

    def _member_card(self, member: LedgerMember, actor_id: str) -> MemberCard:
        """组装成员卡片，昵称优先取成员显示名。"""
        user = self.repos.users.by_id(member.user_id)
        nickname = member.display_name or (user.nickname if user else "未知成员")
        return MemberCard(
            member=member,
            nickname=nickname,
            phone_masked=mask_phone(user.phone) if user else "",
            is_self=member.user_id == actor_id,
        )

    def _member_count(self, ledger_id: str) -> int:
        """统计在册成员数。"""
        return len(self.repos.members.list_by_ledger(ledger_id, MemberStatus.ACTIVE))

    def _pending_count(self, ledger_id: str) -> int:
        """统计待办数：待审核收支 + 待审核退款 + 待处理更正（REQ-013）。"""
        transactions = self.repos.transactions.list(ledger_id)
        pending = sum(
            1 for transaction in transactions if transaction.status is TransactionStatus.PENDING_REVIEW
        )
        for transaction in transactions:
            pending += len(
                self.repos.refunds.list_by_original(
                    transaction.transaction_id, RefundStatus.PENDING_REVIEW
                )
            )
        pending += len(self.repos.corrections.list_pending(ledger_id))
        return pending

    def _next_join_seq(self, ledger_id: str) -> int:
        """取下一个成员顺序号，保证只增不减。"""
        members = self.repos.members.list_by_ledger(ledger_id)
        return max((member.join_seq for member in members), default=0) + 1

    # ------------------------------------------------------------------ 邀请

    def invite(self, actor_id: str, ledger_id: str, phone: str) -> Invitation:
        """邀请他人加入共享账本，只有 OWNER 可以邀请（REQ-002、REQ-004）。"""
        ledger = self.guard.ledger(ledger_id)
        if ledger.is_personal():
            raise BusinessError(ErrorCode.E_STATE, "个人账本只有本人，不能邀请成员", "ledger_id")
        self.guard.require(actor_id, ledger_id, PermissionAction.INVITE)
        text = normalize_phone(phone)
        invitee = self.repos.users.by_phone(text)
        if invitee is not None:
            existing = self.repos.members.by_ledger_user(ledger_id, invitee.user_id)
            if existing is not None and existing.status in (
                MemberStatus.ACTIVE,
                MemberStatus.INVITED,
            ):
                raise BusinessError(
                    ErrorCode.E_STATE, "该手机号已是本账本的有效成员", "phone"
                )
        moment = now()
        invitation = Invitation(
            invitation_id=new_id(),
            ledger_id=ledger_id,
            inviter_id=actor_id,
            token=secrets.token_urlsafe(32),
            expires_at=moment + timedelta(days=INVITATION_DAYS),
            phone=text,
            channel="PHONE",
            invitee_id=invitee.user_id if invitee is not None else None,
            created_at=moment,
        )
        with self.repos.ledgers.db.transaction():
            self.repos.invitations.add(invitation)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "INVITE_MEMBER",
                "INVITATION",
                invitation.invitation_id,
                after={"phone": text, "expires_at": invitation.expires_at.isoformat()},
            )
            return invitation

    def accept_invitation(self, actor_id: str, token: str) -> LedgerMember:
        """被邀请人接受邀请后才建立有效成员关系（REQ-002）。

        校验 token、状态、有效期与手机号；退出后重新受邀沿用原 member_id 恢复 ACTIVE。
        """
        if not isinstance(token, str) or not token.strip():
            raise BusinessError(ErrorCode.E_VALIDATION, "邀请凭证不能为空", "token")
        invitation = self.repos.invitations.by_token(token.strip())
        if invitation is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "邀请不存在或已失效", "token")
        user = self.guard.user(actor_id)
        if invitation.phone and invitation.phone != user.phone:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "该邀请不属于当前手机号", "phone")
        if invitation.status is not InvitationStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "邀请已处理，不能重复接受", "status")
        if invitation.is_expired():
            with self.repos.ledgers.db.transaction():
                invitation.status = InvitationStatus.EXPIRED
                self.repos.invitations.update(invitation)
            raise BusinessError(ErrorCode.E_STATE, "邀请已过期", "expires_at")

        ledger = self.guard.ledger(invitation.ledger_id)
        if ledger.status is not LedgerStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_STATE, "账本已归档，不能加入", "ledger_id")
        existing = self.repos.members.by_ledger_user(ledger.ledger_id, actor_id)
        if existing is not None and existing.status is MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_STATE, "你已经是该账本成员", "ledger_id")

        with self.repos.ledgers.db.transaction():
            invitation.accept(actor_id)
            self.repos.invitations.update(invitation)
            if existing is None:
                member = new_member(
                    ledger.ledger_id, user, Role.MEMBER, self._next_join_seq(ledger.ledger_id)
                )
                self.repos.members.add(member)
                before = None
            else:
                member = existing
                before = {"status": str(member.status)}
                member.status = MemberStatus.ACTIVE
                member.exited_at = None
                member.joined_at = now()
                if member.role is Role.OWNER:
                    member.role = Role.MEMBER
                self.repos.members.update(member)
            write_log(
                self.repos,
                actor_id,
                ledger.ledger_id,
                "ACCEPT_INVITATION",
                "MEMBER",
                member.member_id,
                before=before,
                after={"status": str(member.status), "role": str(member.role)},
            )
            return member

    # ------------------------------------------------------------------ 角色与转让

    def set_role(
        self, actor_id: str, ledger_id: str, member_id: str, role: Role | str
    ) -> LedgerMember:
        """设置管理员或普通成员，只有 OWNER 可以调整角色（REQ-004）。"""
        ledger = self.guard.ledger(ledger_id)
        if ledger.is_personal():
            raise BusinessError(ErrorCode.E_STATE, "个人账本没有可管理的角色", "ledger_id")
        self.guard.require_role(actor_id, ledger_id, Role.OWNER)
        target_role = _parse_role(role)
        if target_role is Role.OWNER:
            raise BusinessError(
                ErrorCode.E_VALIDATION, "账主只能通过账主转让产生，不能直接设置", "role"
            )
        target = self.guard.member_by_id(ledger_id, member_id)
        if target.user_id == ledger.owner_id:
            raise BusinessError(ErrorCode.E_STATE, "不能修改账主的角色", "member_id")
        if target.status is not MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_STATE, "只有正常成员可以调整角色", "member_id")
        before = {"role": str(target.role)}
        with self.repos.ledgers.db.transaction():
            target.role = target_role
            self.repos.members.update(target)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "SET_ROLE",
                "MEMBER",
                target.member_id,
                before=before,
                after={"role": str(target.role)},
            )
            return target

    def request_transfer(
        self, actor_id: str, ledger_id: str, to_member_id: str
    ) -> OwnershipTransfer:
        """账主发起转让，接任者接受后才生效（REQ-004）。"""
        ledger = self.guard.ledger(ledger_id)
        if ledger.is_personal():
            raise BusinessError(ErrorCode.E_STATE, "个人账本不能转让账主", "ledger_id")
        self.guard.require(actor_id, ledger_id, PermissionAction.TRANSFER_OWNER)
        target = self.guard.member_by_id(ledger_id, to_member_id)
        if target.user_id == ledger.owner_id:
            raise BusinessError(ErrorCode.E_VALIDATION, "不能把账主转让给自己", "to_member_id")
        if target.status is not MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_STATE, "只能转让给正常成员", "to_member_id")
        for pending in self.repos.transfers.pending_for(target.user_id):
            if pending.ledger_id == ledger_id:
                raise BusinessError(ErrorCode.E_STATE, "该成员已有待接受的转让", "to_member_id")
        transfer = OwnershipTransfer(
            transfer_id=new_id(),
            ledger_id=ledger_id,
            from_user_id=actor_id,
            to_user_id=target.user_id,
            requested_at=now(),
        )
        with self.repos.ledgers.db.transaction():
            self.repos.transfers.add(transfer)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "REQUEST_TRANSFER",
                "TRANSFER",
                transfer.transfer_id,
                after={"to_member_id": to_member_id, "to_user_id": target.user_id},
            )
            return transfer

    def pending_transfers(self, actor_id: str) -> list[OwnershipTransfer]:
        """列出等待当前用户接受的账主转让（REQ-004）。"""
        self.guard.user(actor_id)
        return self.repos.transfers.pending_for(actor_id)

    def accept_transfer(self, actor_id: str, transfer_id: str) -> None:
        """接任者接受转让，更新账主并让原账主降为 ADMIN（REQ-004）。"""
        transfer = self.repos.transfers.by_id(transfer_id)
        if transfer is None:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "转让记录不存在", "transfer_id")
        if transfer.to_user_id != actor_id:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "只有接任者可以接受转让", "transfer_id")
        if transfer.status is not TransferStatus.PENDING:
            raise BusinessError(ErrorCode.E_STATE, "转让已处理，不能重复接受", "status")
        ledger = self.guard.ledger(transfer.ledger_id)
        if ledger.owner_id != transfer.from_user_id:
            raise BusinessError(ErrorCode.E_STATE, "原账主已变化，转让失效", "ledger_id")
        to_member = self.repos.members.by_ledger_user(ledger.ledger_id, actor_id)
        if to_member is None or to_member.status is not MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_STATE, "接任者不是本账本的有效成员", "transfer_id")
        from_member = self.repos.members.by_ledger_user(ledger.ledger_id, transfer.from_user_id)
        if from_member is None or from_member.role is not Role.OWNER:
            raise BusinessError(ErrorCode.E_STATE, "发起人已不是账主，转让失效", "ledger_id")

        with self.repos.ledgers.db.transaction():
            transfer.accept()
            self.repos.transfers.update(transfer)
            ledger.owner_id = actor_id
            self.repos.ledgers.update(ledger, ledger.version)
            from_member.role = Role.ADMIN
            self.repos.members.update(from_member)
            to_member.role = Role.OWNER
            self.repos.members.update(to_member)
            write_log(
                self.repos,
                actor_id,
                ledger.ledger_id,
                "ACCEPT_TRANSFER",
                "TRANSFER",
                transfer.transfer_id,
                before={"owner_id": transfer.from_user_id},
                after={"owner_id": actor_id},
            )

    # ------------------------------------------------------------------ 退出与移出

    def check_exit(self, actor_id: str, ledger_id: str) -> ExitCheckResult:
        """退出前检查：个人账、账主交接、净额与全部本人相关未决事项（REQ-003）。"""
        ledger = self.guard.ledger(ledger_id)
        member = self.guard.member(actor_id, ledger_id)
        if member.status is not MemberStatus.ACTIVE:
            raise BusinessError(
                ErrorCode.E_STATE, "当前成员身份不是正常状态，不需要退出", "status"
            )
        blockers = self._exit_blockers(ledger, member)
        return ExitCheckResult(passed=not blockers, blockers=blockers)

    def exit(self, actor_id: str, ledger_id: str) -> None:
        """检查通过后退出账本，保留 member_id 与全部历史（REQ-003）。"""
        self.guard.ledger(ledger_id)
        with self.repos.ledgers.db.transaction():
            result = self.check_exit(actor_id, ledger_id)
            if not result.passed:
                raise BusinessError(ErrorCode.E_STATE, "；".join(result.blockers), "exit")
            member = self.guard.member(actor_id, ledger_id)
            member.exit()
            self.repos.members.update(member)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "EXIT_LEDGER",
                "MEMBER",
                member.member_id,
                after={"status": str(member.status), "exited_at": str(member.exited_at)},
            )
            self._publish(
                "MemberExited",
                {
                    "ledger_id": ledger_id,
                    "member_id": member.member_id,
                    "user_id": actor_id,
                    "status": str(member.status),
                },
            )

    def remove(self, actor_id: str, ledger_id: str, member_id: str) -> None:
        """账主移出成员，检查规则与退出相同，状态置 REMOVED（REQ-003、REQ-004）。"""
        ledger = self.guard.ledger(ledger_id)
        if ledger.is_personal():
            raise BusinessError(ErrorCode.E_STATE, "个人账本只有本人，没有可移出的成员", "ledger_id")
        self.guard.require(actor_id, ledger_id, PermissionAction.MANAGE_MEMBER)
        target = self.guard.member_by_id(ledger_id, member_id)
        if target.user_id == ledger.owner_id or target.role is Role.OWNER:
            raise BusinessError(ErrorCode.E_STATE, "不能移出账主", "member_id")
        if target.status is not MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_STATE, "只有正常成员可以被移出", "member_id")
        blockers = self._exit_blockers(ledger, target)
        if blockers:
            raise BusinessError(ErrorCode.E_STATE, "；".join(blockers), "member_id")

        with self.repos.ledgers.db.transaction():
            target.remove()
            self.repos.members.update(target)
            write_log(
                self.repos,
                actor_id,
                ledger_id,
                "REMOVE_MEMBER",
                "MEMBER",
                target.member_id,
                after={"status": str(target.status), "user_id": target.user_id},
            )
            self._publish(
                "MemberExited",
                {
                    "ledger_id": ledger_id,
                    "member_id": target.member_id,
                    "user_id": target.user_id,
                    "status": str(target.status),
                },
            )

    # ------------------------------------------------------------------ 供其他服务调用

    def require_member(self, actor_id: str, ledger_id: str) -> LedgerMember:
        """校验成员关系并返回，邀请未接受时按非成员处理（REQ-002、REQ-024）。"""
        member = self.guard.member(actor_id, ledger_id)
        if member.status is MemberStatus.INVITED:
            raise BusinessError(
                ErrorCode.E_FORBIDDEN, "邀请尚未接受，还不是账本成员", "ledger_id"
            )
        return member

    def require_role(self, actor_id: str, ledger_id: str, *roles: Role) -> LedgerMember:
        """按角色校验，已退出或已移除的成员一律拒绝写操作（REQ-004、REQ-024）。"""
        member = self.guard.require_role(actor_id, ledger_id, *roles)
        if member.status is not MemberStatus.ACTIVE:
            raise BusinessError(ErrorCode.E_FORBIDDEN, "成员身份已失效", "ledger_id")
        return member

    # ------------------------------------------------------------------ 内部计算

    def _publish(self, event_type: str, payload: dict[str, object]) -> None:
        """发布领域事件，未装配事件总线时静默跳过。"""
        if self.events is None:
            return
        self.events.publish(DomainEvent(type=event_type, payload=payload))

    def _transactions_with_splits(self, ledger_id: str) -> list[Transaction]:
        """取账本全部收支并补齐分摊，后续净额与待办判断都基于这份数据。"""
        transactions = self.repos.transactions.list(ledger_id)
        for transaction in transactions:
            transaction.splits = self.repos.transactions.splits(transaction.transaction_id)
        return transactions

    def _refunds_with_allocations(self, transactions: list[Transaction]) -> list[Refund]:
        """按原支出逐笔取退款并补齐分配明细。"""
        refunds: list[Refund] = []
        for transaction in transactions:
            for refund in self.repos.refunds.list_by_original(transaction.transaction_id):
                refund.allocations = self.repos.refunds.allocations(refund.refund_id)
                refunds.append(refund)
        return refunds

    def _ledger_repayments(self, ledger_id: str) -> list[Repayment]:
        """取账本下全部结算方案的还款登记，供净额公式使用。"""
        repayments: list[Repayment] = []
        for settlement in self.repos.settlements.list_by_ledger(ledger_id):
            repayments.extend(self.repos.settlements.list_repayments(settlement.settlement_id))
        return repayments

    def _net_cents(self, ledger_id: str, member_id: str) -> int:
        """用 SettlementCalculator 计算该成员当前净额，正数应收负数应付。"""
        transactions = self._transactions_with_splits(ledger_id)
        refunds = self._refunds_with_allocations(transactions)
        balances = SettlementCalculator().net_balances(
            transactions, refunds, self._ledger_repayments(ledger_id)
        )
        return sum(balance.net_cents for balance in balances if balance.member_id == member_id)

    def _unsettled_item_cents(self, ledger_id: str, member_id: str) -> int:
        """统计未结清方案中该成员尚未付清的转账建议金额。"""
        total = 0
        for settlement in self.repos.settlements.list_by_ledger(ledger_id):
            if settlement.status not in _OPEN_SETTLEMENT_STATUSES:
                continue
            confirmed: dict[str, int] = {}
            for repayment in self.repos.settlements.list_repayments(settlement.settlement_id):
                if repayment.status is RepaymentStatus.CONFIRMED:
                    confirmed[repayment.item_id] = (
                        confirmed.get(repayment.item_id, 0) + repayment.amount_cents
                    )
            for item in self.repos.settlements.items(settlement.settlement_id):
                if item.from_member_id != member_id:
                    continue
                total += max(item.amount_cents - confirmed.get(item.item_id, 0), 0)
        return total

    @staticmethod
    def _related_transaction_ids(
        transactions: list[Transaction], member: LedgerMember
    ) -> set[str]:
        """找出与本人相关的收支：本人录入、本人付款或本人参与分摊。"""
        related: set[str] = set()
        for transaction in transactions:
            if transaction.recorder_id == member.user_id or transaction.payer_id == member.user_id:
                related.add(transaction.transaction_id)
                continue
            if any(split.member_id == member.member_id for split in transaction.splits):
                related.add(transaction.transaction_id)
        return related

    @staticmethod
    def _refund_related(
        refund: Refund, member: LedgerMember, related_transaction_ids: set[str]
    ) -> bool:
        """判断退款是否与本人相关：本人登记、本人收款或原支出与本人相关。"""
        if refund.recorder_id == member.user_id:
            return True
        if refund.payer_member_id == member.member_id:
            return True
        if any(allocation.member_id == member.member_id for allocation in refund.allocations):
            return True
        return refund.original_transaction_id in related_transaction_ids

    @staticmethod
    def _correction_related(
        correction: CorrectionRequest,
        member: LedgerMember,
        related_transaction_ids: set[str],
        refunds: list[Refund],
    ) -> bool:
        """判断更正申请是否与本人相关：本人申请，或目标收支与本人相关。"""
        if correction.applicant_id == member.user_id:
            return True
        if correction.target_type is TargetType.TRANSACTION:
            return correction.target_id in related_transaction_ids
        original = {
            refund.refund_id: refund.original_transaction_id for refund in refunds
        }.get(correction.target_id)
        return original is not None and original in related_transaction_ids

    def _exit_blockers(self, ledger: Ledger, member: LedgerMember) -> list[str]:
        """按 REQ-003 汇总全部阻塞项，返回给界面逐条展示。"""
        if ledger.is_personal():
            return ["个人账本只有本人，不能退出"]
        blockers: list[str] = []
        if member.role is Role.OWNER:
            blockers.append("账主需要先完成账主转让并经接任人同意")
        net = self._net_cents(ledger.ledger_id, member.member_id)
        if net > 0:
            blockers.append(f"尚有应收 {format_money(net)}，需要先结清")
        elif net < 0:
            blockers.append(f"尚有应付 {format_money(-net)}，需要先结清")

        transactions = self._transactions_with_splits(ledger.ledger_id)
        related_ids = self._related_transaction_ids(transactions, member)
        pending_transactions = [
            transaction
            for transaction in transactions
            if transaction.status is TransactionStatus.PENDING_REVIEW
            and transaction.transaction_id in related_ids
        ]
        if pending_transactions:
            blockers.append(f"有 {len(pending_transactions)} 笔与本人相关的收支待审核")

        refunds = self._refunds_with_allocations(transactions)
        pending_refunds = [
            refund
            for refund in refunds
            if refund.status is RefundStatus.PENDING_REVIEW
            and self._refund_related(refund, member, related_ids)
        ]
        if pending_refunds:
            blockers.append(f"有 {len(pending_refunds)} 笔与本人相关的退款待审核")

        pending_corrections = [
            correction
            for correction in self.repos.corrections.list_pending(ledger.ledger_id)
            if self._correction_related(correction, member, related_ids, refunds)
        ]
        if pending_corrections:
            blockers.append(f"有 {len(pending_corrections)} 项与本人相关的更正申请待处理")

        unsettled = self._unsettled_item_cents(ledger.ledger_id, member.member_id)
        if unsettled > 0:
            blockers.append(f"未结清方案中本人仍有 {format_money(unsettled)} 未支付")
        return blockers


__all__ = [
    "DEFAULT_CATEGORIES",
    "INVITATION_DAYS",
    "LedgerService",
    "add_default_categories",
    "create_personal_ledger",
    "mask_phone",
    "normalize_phone",
]
