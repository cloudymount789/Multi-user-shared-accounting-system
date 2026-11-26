"""数据库备份：复制 sqlite 单文件并保留时间戳。"""

from __future__ import annotations

from ledger.infra.backup import backup_database

if __name__ == "__main__":
    path = backup_database()
    print(f"已备份到 {path}")
