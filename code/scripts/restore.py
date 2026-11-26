"""从备份恢复数据库。"""

from __future__ import annotations

import argparse

from ledger.infra.backup import list_backups, restore_database


def main() -> int:
    parser = argparse.ArgumentParser(description="查看或恢复共享账本备份")
    parser.add_argument("--list", action="store_true", help="列出备份")
    parser.add_argument("--restore", metavar="FILE", help="恢复到指定备份")
    parser.add_argument("--target", default="data/ledger.db", help="目标数据库路径")
    args = parser.parse_args()

    if args.list or not args.restore:
        items = list_backups()
        if not items:
            print("还没有备份，先运行 python scripts/backup.py")
            return 0
        for item in items:
            print(f"{item.created_at:%Y-%m-%d %H:%M:%S}  {item.size / 1024:.0f} KB  {item.path}")
        return 0

    path = restore_database(args.restore, args.target)
    print(f"已从备份恢复到 {path}，原库已另存为 .bak")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
