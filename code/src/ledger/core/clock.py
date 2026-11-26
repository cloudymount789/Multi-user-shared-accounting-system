"""可注入的时钟，测试通过替换模块级函数控制时间。"""

from __future__ import annotations

from datetime import date, datetime


def now() -> datetime:
    """返回当前本地时间，数据库按 ISO 字符串存储。"""
    return datetime.now()


def today() -> date:
    """返回当前业务日期。"""
    return now().date()
