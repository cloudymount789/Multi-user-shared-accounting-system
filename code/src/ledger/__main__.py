"""命令行入口：默认启动桌面界面，另提供建库、演示数据与自检命令。"""

from __future__ import annotations

import argparse
import sys

from ledger import __version__


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ledger", description="多人共享记账系统")
    parser.add_argument("--db", default=None, help="数据库文件路径，默认 data/ledger.db")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("gui", help="启动桌面界面（默认）")
    sub.add_parser("seed", help="写入演示数据")
    sub.add_parser("demo", help="在终端跑一遍核心流程")
    sub.add_parser("version", help="显示版本")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    command = args.command or "gui"

    if command == "version":
        print(f"shared-ledger {__version__}")
        return 0

    from ledger.app import create_context

    context = create_context(args.db)
    try:
        if command == "seed":
            result = context.seed()
            print(f"已写入演示数据：{len(result.users)} 位用户，账本「{result.ledger.name}」，{len(result.transactions)} 笔记录")
            return 0
        if command == "demo":
            from ledger.cli import run_demo

            return run_demo(context)
        from ledger.ui.main_window import run_app

        return run_app(context)
    finally:
        context.close()


if __name__ == "__main__":
    sys.exit(main())
