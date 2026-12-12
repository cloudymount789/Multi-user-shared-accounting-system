"""无界面演示：在终端跑一遍登录、记账、审核、统计与结算。"""

from __future__ import annotations

from datetime import date, datetime

from ledger.app import AppContext
from ledger.core.enums import Direction, Role
from ledger.core.money import format_money


def _line(title: str) -> None:
    print(f"\n== {title} ==")


def run_demo(context: AppContext) -> int:
    """用演示账号走一遍核心流程，输出关键数字，便于回归与截图说明。"""
    _line("登录")
    session, user = context.identity.login("13800000001", "Passw0rd!")
    print(f"当前用户：{user.nickname}，会话到期 {session.expires_at:%Y-%m-%d %H:%M}")

    cards = context.ledger.list_for_user(user.user_id)
    if not cards:
        print("没有可用账本，请先执行 ledger seed")
        return 1
    card = cards[0]
    ledger_id = card.ledger.ledger_id
    print(f"账本：{card.ledger.name}，角色 {card.role.value}，成员 {card.member_count}，待办 {card.pending_count}")

    _line("成员")
    members = context.ledger.members(user.user_id, ledger_id)
    for member in members:
        print(f"  {member.nickname:<4} {member.member.role.value:<6} {member.member.status.value}")

    _line("记一笔")
    categories = context.entry.suggest_categories(
        user.user_id, ledger_id, Direction.EXPENSE
    )
    category_id = categories[0].category_id if categories else None
    payer = next(m for m in members if m.member.user_id == user.user_id)
    participants = [m.member.member_id for m in members]
    created = context.entry.create(
        actor_id=user.user_id,
        ledger_id=ledger_id,
        direction=Direction.EXPENSE,
        amount_cents=3000,
        category_id=category_id,
        payer_member_id=payer.member.member_id,
        participant_member_ids=participants,
        occurred_at=datetime.now(),
        note="演示：三人午餐",
    )
    print(f"新增 {format_money(created.amount_cents)}，状态 {created.status.value}，版本 {created.version}")

    _line("待审核")
    pending = context.review.pending(user.user_id, ledger_id)
    for row in pending:
        print(f"  {row.target_type} {format_money(row.amount_cents)} {row.title} {row.status}")
    if pending and card.role in (Role.OWNER, Role.ADMIN):
        first = pending[0]
        context.review.approve(user.user_id, first.target_type, first.target_id, first.version)
        print(f"已通过：{first.title}")

    _line("本月统计")
    today = date.today()
    summary = context.query.personal_summary(user.user_id, ledger_id, today.year, today.month)
    print(f"  消费 {format_money(summary.gross_consumption_cents)}，退款 {format_money(summary.refund_amount_cents)}，净消费 {format_money(summary.net_consumption_cents)}，收入 {format_money(summary.income_cents)}")
    for name, cents in summary.by_category.items():
        print(f"    {name}: {format_money(cents)}")

    _line("成员往来")
    for balance in context.settlement.balances(user.user_id, ledger_id):
        print(
            f"  {balance.name}: 应收 {format_money(balance.balance.receivable_cents)}，"
            f"应付 {format_money(balance.balance.payable_cents)}"
        )

    _line("最近记录")
    for row in context.entry.list(user.user_id, ledger_id)[:5]:
        print(
            f"  {row.transaction.occurred_at:%m-%d} {row.category_name:<4} "
            f"{format_money(row.transaction.amount_cents):>12} {row.payer_name:<4} {row.transaction.status.value}"
        )
    return 0
