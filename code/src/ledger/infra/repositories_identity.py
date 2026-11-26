"""身份与账本相关仓储：用户、会话、账本、成员、邀请、账主转让。"""

from __future__ import annotations

from datetime import datetime

from ..core.clock import now
from ..core.enums import (
    InvitationStatus,
    LedgerStatus,
    LedgerType,
    MemberStatus,
    Role,
    TransferStatus,
    UserStatus,
)
from ..core.errors import BusinessError, ErrorCode
from ..domain.identity import Invitation, Ledger, LedgerMember, OwnershipTransfer, Session, User
from .db import from_iso, to_iso
from .repositories_base import Repository, as_int, as_text


def _user_from_row(row: object) -> User:
    return User(
        user_id=row["id"],
        phone=row["phone"],
        nickname=row["nickname"],
        password_hash=row["password_hash"],
        salt=row["salt"],
        status=UserStatus(row["status"]),
        created_at=from_iso(row["created_at"]),
    )


def _session_from_row(row: object) -> Session:
    return Session(
        session_id=row["id"],
        user_id=row["user_id"],
        token=row["token"],
        issued_at=from_iso(row["issued_at"]),
        expires_at=from_iso(row["expires_at"]),
        revoked_at=from_iso(row["revoked_at"]),
        client_info=as_text(row["client_info"]),
    )


def _ledger_from_row(row: object) -> Ledger:
    return Ledger(
        ledger_id=row["id"],
        name=row["name"],
        type=LedgerType(row["type"]),
        owner_id=row["owner_id"],
        currency=row["currency"],
        status=LedgerStatus(row["status"]),
        version=as_int(row["version"], 1),
        created_at=from_iso(row["created_at"]),
    )


def _member_from_row(row: object) -> LedgerMember:
    return LedgerMember(
        member_id=row["id"],
        ledger_id=row["ledger_id"],
        user_id=row["user_id"],
        role=Role(row["role"]),
        status=MemberStatus(row["status"]),
        display_name=as_text(row["display_name"]),
        join_seq=as_int(row["join_seq"]),
        joined_at=from_iso(row["joined_at"]) if row["joined_at"] else None,
        exited_at=from_iso(row["exited_at"]),
    )


def _invitation_from_row(row: object) -> Invitation:
    return Invitation(
        invitation_id=row["id"],
        ledger_id=row["ledger_id"],
        inviter_id=row["inviter_id"],
        invitee_id=row["invitee_id"],
        phone=as_text(row["phone"]),
        channel=as_text(row["channel"]),
        token=row["token"],
        expires_at=from_iso(row["expires_at"]),
        status=InvitationStatus(row["status"]),
        created_at=from_iso(row["created_at"]),
    )


def _transfer_from_row(row: object) -> OwnershipTransfer:
    return OwnershipTransfer(
        transfer_id=row["id"],
        ledger_id=row["ledger_id"],
        from_user_id=row["from_user_id"],
        to_user_id=row["to_user_id"],
        status=TransferStatus(row["status"]),
        requested_at=from_iso(row["requested_at"]),
        accepted_at=from_iso(row["accepted_at"]),
    )


class UserRepository(Repository):
    """用户仓储，手机号唯一。"""

    def add(self, user: User) -> None:
        with self.guard("手机号已注册", "phone"):
            self.insert(
                "users",
                {
                    "id": user.user_id,
                    "phone": user.phone,
                    "password_hash": user.password_hash,
                    "salt": user.salt,
                    "nickname": user.nickname,
                    "status": str(user.status),
                    "created_at": to_iso(user.created_at),
                },
            )

    def by_id(self, user_id: str) -> User | None:
        row = self.db.fetchone("SELECT * FROM users WHERE id = ?", (user_id,))
        return _user_from_row(row) if row else None

    def by_phone(self, phone: str) -> User | None:
        row = self.db.fetchone("SELECT * FROM users WHERE phone = ?", (phone,))
        return _user_from_row(row) if row else None

    def update(self, user: User) -> None:
        self.update_plain(
            "users",
            user.user_id,
            {
                "nickname": user.nickname,
                "status": str(user.status),
                "password_hash": user.password_hash,
                "salt": user.salt,
            },
        )


class SessionRepository(Repository):
    """会话仓储，token 唯一。"""

    def add(self, session: Session) -> None:
        with self.guard("会话 token 重复", "token"):
            self.insert(
                "sessions",
                {
                    "id": session.session_id,
                    "user_id": session.user_id,
                    "token": session.token,
                    "issued_at": to_iso(session.issued_at),
                    "expires_at": to_iso(session.expires_at),
                    "revoked_at": to_iso(session.revoked_at),
                    "client_info": session.client_info,
                },
            )

    def by_token(self, token: str) -> Session | None:
        row = self.db.fetchone("SELECT * FROM sessions WHERE token = ?", (token,))
        return _session_from_row(row) if row else None

    def by_id(self, session_id: str) -> Session | None:
        row = self.db.fetchone("SELECT * FROM sessions WHERE id = ?", (session_id,))
        return _session_from_row(row) if row else None

    def revoke(self, session_id: str, at: datetime | None = None) -> None:
        moment = to_iso(at or now())
        cursor = self.db.execute(
            "UPDATE sessions SET revoked_at = COALESCE(revoked_at, ?) WHERE id = ?",
            (moment, session_id),
        )
        if cursor.rowcount == 0:
            raise BusinessError(ErrorCode.E_NOT_FOUND, "会话不存在", "session_id")


class LedgerRepository(Repository):
    """账本仓储，带版本冲突检测。"""

    def add(self, ledger: Ledger) -> None:
        with self.guard("账本标识重复或账主不存在", "owner_id"):
            self.insert(
                "ledgers",
                {
                    "id": ledger.ledger_id,
                    "name": ledger.name,
                    "type": str(ledger.type),
                    "owner_id": ledger.owner_id,
                    "currency": ledger.currency,
                    "status": str(ledger.status),
                    "version": ledger.version,
                    "created_at": to_iso(ledger.created_at),
                },
            )

    def by_id(self, ledger_id: str) -> Ledger | None:
        row = self.db.fetchone("SELECT * FROM ledgers WHERE id = ?", (ledger_id,))
        return _ledger_from_row(row) if row else None

    def list_for_user(self, user_id: str) -> list[Ledger]:
        rows = self.db.fetchall(
            "SELECT l.* FROM ledgers l JOIN ledger_members m ON m.ledger_id = l.id "
            "WHERE m.user_id = ? AND m.status IN ('ACTIVE', 'INVITED', 'EXITED', 'REMOVED') "
            "ORDER BY l.created_at, l.id",
            (user_id,),
        )
        return [_ledger_from_row(row) for row in rows]

    def update(self, ledger: Ledger, expected_version: int) -> None:
        new_version = self.update_versioned(
            "ledgers",
            ledger.ledger_id,
            expected_version,
            {
                "name": ledger.name,
                "owner_id": ledger.owner_id,
                "currency": ledger.currency,
                "status": str(ledger.status),
            },
        )
        ledger.version = new_version


class MemberRepository(Repository):
    """成员关系仓储，(ledger_id, user_id) 唯一。"""

    def add(self, member: LedgerMember) -> None:
        with self.guard("该用户已经是账本成员", "user_id"):
            self.insert(
                "ledger_members",
                {
                    "id": member.member_id,
                    "ledger_id": member.ledger_id,
                    "user_id": member.user_id,
                    "role": str(member.role),
                    "status": str(member.status),
                    "display_name": member.display_name,
                    "join_seq": member.join_seq,
                    "joined_at": to_iso(member.joined_at),
                    "exited_at": to_iso(member.exited_at),
                },
            )

    def by_id(self, member_id: str) -> LedgerMember | None:
        row = self.db.fetchone("SELECT * FROM ledger_members WHERE id = ?", (member_id,))
        return _member_from_row(row) if row else None

    def by_ledger_user(self, ledger_id: str, user_id: str) -> LedgerMember | None:
        row = self.db.fetchone(
            "SELECT * FROM ledger_members WHERE ledger_id = ? AND user_id = ?",
            (ledger_id, user_id),
        )
        return _member_from_row(row) if row else None

    def list_by_ledger(
        self, ledger_id: str, status: MemberStatus | str | None = None
    ) -> list[LedgerMember]:
        sql = "SELECT * FROM ledger_members WHERE ledger_id = ?"
        params: list[object] = [ledger_id]
        if status is not None:
            sql += " AND status = ?"
            params.append(str(status))
        sql += " ORDER BY join_seq, joined_at, id"
        return [_member_from_row(row) for row in self.db.fetchall(sql, params)]

    def update(self, member: LedgerMember) -> None:
        self.update_plain(
            "ledger_members",
            member.member_id,
            {
                "role": str(member.role),
                "status": str(member.status),
                "display_name": member.display_name,
                "exited_at": to_iso(member.exited_at),
            },
        )


class InvitationRepository(Repository):
    """邀请仓储，token 唯一。"""

    def add(self, invitation: Invitation) -> None:
        with self.guard("邀请 token 重复", "token"):
            self.insert(
                "invitations",
                {
                    "id": invitation.invitation_id,
                    "ledger_id": invitation.ledger_id,
                    "inviter_id": invitation.inviter_id,
                    "invitee_id": invitation.invitee_id,
                    "phone": invitation.phone,
                    "channel": invitation.channel,
                    "token": invitation.token,
                    "expires_at": to_iso(invitation.expires_at),
                    "status": str(invitation.status),
                    "created_at": to_iso(invitation.created_at),
                },
            )

    def by_token(self, token: str) -> Invitation | None:
        row = self.db.fetchone("SELECT * FROM invitations WHERE token = ?", (token,))
        return _invitation_from_row(row) if row else None

    def by_ledger(self, ledger_id: str) -> list[Invitation]:
        rows = self.db.fetchall(
            "SELECT * FROM invitations WHERE ledger_id = ? ORDER BY created_at DESC, id",
            (ledger_id,),
        )
        return [_invitation_from_row(row) for row in rows]

    def update(self, invitation: Invitation) -> None:
        self.update_plain(
            "invitations",
            invitation.invitation_id,
            {
                "invitee_id": invitation.invitee_id,
                "phone": invitation.phone,
                "status": str(invitation.status),
                "expires_at": to_iso(invitation.expires_at),
            },
        )


class TransferRepository(Repository):
    """账主转让仓储。"""

    def add(self, transfer: OwnershipTransfer) -> None:
        with self.guard("转让记录标识重复", "transfer_id"):
            self.insert(
                "ownership_transfers",
                {
                    "id": transfer.transfer_id,
                    "ledger_id": transfer.ledger_id,
                    "from_user_id": transfer.from_user_id,
                    "to_user_id": transfer.to_user_id,
                    "status": str(transfer.status),
                    "requested_at": to_iso(transfer.requested_at),
                    "accepted_at": to_iso(transfer.accepted_at),
                },
            )

    def by_id(self, transfer_id: str) -> OwnershipTransfer | None:
        row = self.db.fetchone(
            "SELECT * FROM ownership_transfers WHERE id = ?", (transfer_id,)
        )
        return _transfer_from_row(row) if row else None

    def pending_for(self, user_id: str) -> list[OwnershipTransfer]:
        rows = self.db.fetchall(
            "SELECT * FROM ownership_transfers WHERE to_user_id = ? AND status = 'PENDING' "
            "ORDER BY requested_at",
            (user_id,),
        )
        return [_transfer_from_row(row) for row in rows]

    def update(self, transfer: OwnershipTransfer) -> None:
        self.update_plain(
            "ownership_transfers",
            transfer.transfer_id,
            {"status": str(transfer.status), "accepted_at": to_iso(transfer.accepted_at)},
        )
