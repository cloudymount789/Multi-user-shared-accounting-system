"""业务错误码与异常。"""

from __future__ import annotations

from typing import Any


class ErrorCode:
    """业务错误码常量，与架构文档第 10 节保持一致。"""

    E_VALIDATION = "E_VALIDATION"
    E_NOT_FOUND = "E_NOT_FOUND"
    E_FORBIDDEN = "E_FORBIDDEN"
    E_CONFLICT = "E_CONFLICT"
    E_STATE = "E_STATE"
    E_LIMIT = "E_LIMIT"
    E_IDEMPOTENT = "E_IDEMPOTENT"
    E_AUTH = "E_AUTH"


class BusinessError(Exception):
    """业务失败异常，供服务层统一捕获并转换为提示。"""

    def __init__(self, code: str, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field

    def __str__(self) -> str:
        """输出中文提示，附带错误码与出错字段。"""
        text = f"{self.message}（{self.code}）"
        if self.field:
            return f"{text}，字段：{self.field}"
        return text

    def to_dict(self) -> dict[str, Any]:
        """转换为界面层可直接使用的结构。"""
        return {"code": self.code, "message": self.message, "field": self.field}
