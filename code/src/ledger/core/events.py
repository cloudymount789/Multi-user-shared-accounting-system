"""领域事件与内存事件总线。"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import clock
from .errors import BusinessError, ErrorCode
from .ids import new_id

logger = logging.getLogger(__name__)

EventHandler = Callable[["DomainEvent"], None]


@dataclass(frozen=True, slots=True, kw_only=True)
class DomainEvent:
    """领域事件，事件编号与发生时间默认自动生成。"""

    event_id: str = field(default_factory=new_id)
    type: str  # pylint: disable=redefined-builtin
    occurred_at: datetime = field(default_factory=lambda: clock.now())
    payload: dict[str, Any] = field(default_factory=dict)
    version: int = 1


class EventBus:
    """同步事件总线，处理失败只记录日志，不影响主流程。"""

    def __init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        """注册事件处理器。"""
        if not event_type:
            raise BusinessError(ErrorCode.E_VALIDATION, "事件类型不能为空", "event_type")
        if not callable(handler):
            raise BusinessError(ErrorCode.E_VALIDATION, "事件处理器必须可调用", "handler")
        self._handlers[event_type].append(handler)

    def publish(self, event: DomainEvent) -> None:
        """发布事件，逐个调用处理器并隔离异常。"""
        for handler in tuple(self._handlers.get(event.type, ())):
            try:
                handler(event)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception(
                    "事件处理器执行失败：event=%s handler=%s",
                    event.type,
                    getattr(handler, "__name__", repr(handler)),
                )
