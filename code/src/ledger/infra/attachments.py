"""本地附件存储，实现 AttachmentStoragePort。

对应 M12 基础设施与 REQ-005：数据库只保存对象键，文件按内容寻址落在本地目录。
对象键是 sha256 加上原始扩展名，写盘后只读复用，删除时按对象键定位。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ..core.errors import BusinessError, ErrorCode

_OBJECT_KEY_PATTERN = re.compile(r"^[0-9a-f]{64}(?:\.[a-z0-9]{1,8})?$")
_SAFE_SUFFIX_PATTERN = re.compile(r"^\.[a-z0-9]{1,8}$")


class LocalAttachmentStorage:
    """本地目录附件存储，root 下的文件按前两位分桶。"""

    def __init__(self, root: str | Path = "data/attachments") -> None:
        self.root = Path(root)

    def save(self, filename: str, data: bytes) -> str:
        """保存文件并返回对象键，同内容重复保存直接复用。"""
        if not isinstance(data, bytes):
            raise BusinessError(ErrorCode.E_VALIDATION, "附件内容必须是 bytes", "data")
        suffix = Path(filename or "").suffix.lower()
        if suffix and not _SAFE_SUFFIX_PATTERN.fullmatch(suffix):
            suffix = ""
        object_key = f"{hashlib.sha256(data).hexdigest()}{suffix}"
        path = self.path_for(object_key)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return object_key

    def load(self, object_key: str) -> bytes:
        """按对象键读取文件内容。"""
        path = self.path_for(object_key)
        if not path.is_file():
            raise BusinessError(ErrorCode.E_NOT_FOUND, "附件不存在", "object_key")
        return path.read_bytes()

    def delete(self, object_key: str) -> None:
        """删除对象，已不存在时视为成功。"""
        path = self.path_for(object_key)
        if path.is_file():
            path.unlink()

    def exists(self, object_key: str) -> bool:
        """判断对象是否存在。"""
        return self.path_for(object_key).is_file()

    def path_for(self, object_key: str) -> Path:
        """把对象键解析为绝对路径，拒绝路径穿越。"""
        if not isinstance(object_key, str) or not _OBJECT_KEY_PATTERN.fullmatch(object_key):
            raise BusinessError(ErrorCode.E_VALIDATION, "附件对象键不合法", "object_key")
        return (self.root / object_key[:2] / object_key).resolve()
