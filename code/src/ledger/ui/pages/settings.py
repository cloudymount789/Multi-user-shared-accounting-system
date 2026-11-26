"""设置页：昵称修改、CSV 导出、备份状态与退出登录。"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QVBoxLayout

from ledger.app import AppContext
from ledger.core.errors import BusinessError
from ledger.domain.readmodel import QueryCondition
from ledger.infra.backup import list_backups
from ledger.ui.main_window import time_text
from ledger.ui.pages.base import Page
from ledger.ui.theme import PALETTE
from ledger.ui.widgets import (
    Card,
    DangerButton,
    Field,
    PrimaryButton,
    SectionTitle,
    confirm,
    muted,
    show_error,
    show_toast,
)

if TYPE_CHECKING:
    from ledger.ui.main_window import MainWindow

CARD_WIDTH = 760


def _size_text(size: int) -> str:
    """文件大小转可读文本。"""
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size} B"


class SettingsPage(Page):
    """账号资料、导出、备份与登录态设置。"""

    title = ""

    def __init__(self, context: AppContext, window: MainWindow) -> None:
        super().__init__(context, window)
        self.last_export = ""
        self.outer.addWidget(self._build_account_card(), 0, Qt.AlignmentFlag.AlignLeft)
        self.outer.addWidget(self._build_export_card(), 0, Qt.AlignmentFlag.AlignLeft)
        self.outer.addWidget(self._build_backup_card(), 0, Qt.AlignmentFlag.AlignLeft)
        self.outer.addWidget(self._build_logout_card(), 0, Qt.AlignmentFlag.AlignLeft)
        self.outer.addStretch(1)

    # ------------------------------------------------------------------ 账号资料

    def _build_account_card(self) -> Card:
        card = Card()
        card.setFixedWidth(CARD_WIDTH)
        card.body.addWidget(SectionTitle("账号资料"))
        card.body.addWidget(muted("昵称会显示在成员列表与记录里"))
        self.nickname_input = QLineEdit()
        self.nickname_input.setMinimumHeight(38)
        self.nickname_input.setMaximumWidth(320)
        card.body.addWidget(self.nickname_input)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.save_nickname_button = PrimaryButton("保存昵称")
        self.save_nickname_button.clicked.connect(self._save_nickname)
        row.addWidget(self.save_nickname_button)
        self.nickname_hint = muted("")
        row.addWidget(self.nickname_hint)
        row.addStretch(1)
        card.body.addLayout(row)
        return card

    def _save_nickname(self) -> None:
        nickname = self.nickname_input.text().strip()
        if not nickname:
            show_error(self, "昵称不能为空")
            self.nickname_input.setFocus()
            return
        self.save_nickname_button.setEnabled(False)
        self.save_nickname_button.setText("保存中…")
        try:
            user = self.context.identity.update_nickname(self.user_id, nickname)
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        finally:
            self.save_nickname_button.setEnabled(True)
            self.save_nickname_button.setText("保存昵称")
        if self.window.user is not None:
            self.window.user = user
        self.nickname_hint.setText("已保存")
        self.window.refresh_nav()
        show_toast(self.window, "昵称已更新")

    # ------------------------------------------------------------------ 导出

    def _build_export_card(self) -> Card:
        card = Card()
        card.setFixedWidth(CARD_WIDTH)
        card.body.addWidget(SectionTitle("导出数据"))
        card.body.addWidget(
            muted("导出当前账本本人可见的收支与退款明细，默认写入 exports/ 目录")
        )
        self.path_input = QLineEdit()
        self.path_input.setMinimumHeight(38)
        card.body.addWidget(Field("CSV 文件路径", self.path_input))

        row = QHBoxLayout()
        row.setSpacing(12)
        self.export_button = PrimaryButton("导出 CSV")
        self.export_button.clicked.connect(self._export)
        row.addWidget(self.export_button)
        self.export_hint = muted("")
        row.addWidget(self.export_hint, 1)
        card.body.addLayout(row)
        return card

    def _default_export_path(self) -> str:
        name = self.window.ledger_name or "ledger"
        safe = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_") or "ledger"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return str(Path("exports") / f"{safe}-{stamp}.csv")

    def _export(self) -> None:
        if not self.ledger_id:
            show_error(self, "当前没有可导出的账本")
            return
        path = self.path_input.text().strip()
        if not path:
            show_error(self, "请填写导出路径")
            return
        self.export_button.setEnabled(False)
        self.export_button.setText("导出中…")
        try:
            result = self.context.export.export_csv(
                self.user_id, self.ledger_id, QueryCondition(), path
            )
        except BusinessError as exc:
            show_error(self, exc.message)
            return
        finally:
            self.export_button.setEnabled(True)
            self.export_button.setText("导出 CSV")
        self.last_export = result.path
        self.export_hint.setText(f"已导出 {result.rows} 行 · {result.path}")
        show_toast(self.window, f"已导出 {result.rows} 行")

    # ------------------------------------------------------------------ 备份状态

    def _build_backup_card(self) -> Card:
        card = Card()
        card.setFixedWidth(CARD_WIDTH)
        card.body.addWidget(SectionTitle("备份状态"))
        card.body.addWidget(muted("每天运行一次 python scripts/backup.py；恢复用 scripts/restore.py"))

        self.backup_label = QLabel("尚无备份")
        self.backup_label.setWordWrap(True)
        self.backup_label.setStyleSheet(f"color:{PALETTE.text_secondary}; font-size:13px;")
        card.body.addWidget(self.backup_label)

        self.db_path_label = QLabel("—")
        self.db_path_label.setWordWrap(True)
        self.db_path_label.setStyleSheet(
            f"color:{PALETTE.text_secondary}; font-size:13px;"
        )
        self.db_path_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        card.body.addWidget(muted("数据库文件"))
        card.body.addWidget(self.db_path_label)

        row = QHBoxLayout()
        row.setSpacing(28)
        self.db_size_label = muted("大小 —")
        self.db_time_label = muted("最近写入 —")
        row.addWidget(self.db_size_label)
        row.addWidget(self.db_time_label)
        row.addStretch(1)
        card.body.addLayout(row)
        return card

    def _refresh_backup(self) -> None:
        database = self.context.db
        backups = list_backups()
        if backups:
            latest = backups[0]
            age = latest.age_hours
            state = "正常" if age <= 24 else "已超过 24 小时"
            self.backup_label.setText(
                f"最近备份 {latest.created_at:%Y-%m-%d %H:%M}（{age:.1f} 小时前，{state}），"
                f"共 {len(backups)} 份"
            )
        else:
            self.backup_label.setText("尚无备份，建议运行 scripts/backup.py 建立第一份备份")
        if database.is_memory:
            self.db_path_label.setText("内存数据库（:memory:），不写入磁盘")
            self.db_size_label.setText("大小 —")
            self.db_time_label.setText("最近写入 —")
            return
        target = Path(database.path)
        self.db_path_label.setText(str(target.resolve()))
        if not target.exists():
            self.db_size_label.setText("文件尚未创建")
            self.db_time_label.setText("")
            return
        stat = target.stat()
        self.db_size_label.setText(f"文件大小 {_size_text(stat.st_size)}")
        self.db_time_label.setText(
            f"最近写入 {time_text(datetime.fromtimestamp(stat.st_mtime))}"
        )

    # ------------------------------------------------------------------ 退出登录

    def _build_logout_card(self) -> Card:
        card = Card()
        card.setFixedWidth(CARD_WIDTH)
        row = QHBoxLayout()
        row.setSpacing(12)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(SectionTitle("退出登录"))
        titles.addWidget(muted("退出后需要重新输入手机号与密码"))
        row.addLayout(titles)
        row.addStretch(1)
        self.logout_button = DangerButton("退出登录")
        self.logout_button.clicked.connect(self._logout)
        row.addWidget(self.logout_button, 0, Qt.AlignmentFlag.AlignVCenter)
        card.body.addLayout(row)
        return card

    def _logout(self) -> None:
        if not confirm(self, "退出登录", "退出后需要重新输入手机号与密码，确定退出？"):
            return
        self.window.logout()

    # ------------------------------------------------------------------ 刷新

    def refresh(self, **kwargs: Any) -> None:
        if self.window.user is not None:
            self.nickname_input.setText(self.window.user.nickname)
        self.nickname_hint.setText("")
        self.path_input.setText(self._default_export_path())
        if self.last_export:
            self.export_hint.setText(f"上次导出 · {self.last_export}")
        self._refresh_backup()


__all__ = ["SettingsPage"]
