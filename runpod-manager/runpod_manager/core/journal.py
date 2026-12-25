"""操作と障害の記録。秘密情報は、保存する前に伏せる。"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from .redact import redact


class LogResult(StrEnum):
    STARTED = "started"
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    HELD = "held"
    INFO = "info"


RESULT_LABELS = {
    LogResult.STARTED: "開始",
    LogResult.SUCCESS: "成功",
    LogResult.FAILED: "失敗",
    LogResult.CANCELLED: "取消",
    LogResult.HELD: "保留",
    LogResult.INFO: "記録",
}


@dataclass(frozen=True)
class LogEntry:
    id: int
    at: datetime
    target: str
    operation: str
    result: LogResult
    message: str
    remedy: str | None
    code: str | None
    raw: str | None
    masked: int
    notify: bool


class Journal:
    """直近の記録だけをメモリーに持つ。ファイルには書き出さない。"""

    def __init__(self, wall_now: Callable[[], datetime], limit: int = 500) -> None:
        self._wall_now = wall_now
        self._entries: deque[LogEntry] = deque(maxlen=limit)
        self._last_id = 0

    @property
    def last_id(self) -> int:
        return self._last_id

    def add(
        self,
        target: str,
        operation: str,
        result: LogResult,
        message: str,
        *,
        remedy: str | None = None,
        code: str | None = None,
        raw: str | None = None,
        notify: bool = False,
    ) -> LogEntry:
        masked = 0
        cleaned: list[str | None] = []
        for text in (target, operation, message, remedy, code, raw):
            if text is None:
                cleaned.append(None)
                continue
            result_text = redact(text)
            masked += result_text.count
            cleaned.append(result_text.text)

        self._last_id += 1
        entry = LogEntry(
            id=self._last_id,
            at=self._wall_now(),
            target=cleaned[0] or "",
            operation=cleaned[1] or "",
            result=result,
            message=cleaned[2] or "",
            remedy=cleaned[3],
            code=cleaned[4],
            raw=cleaned[5],
            masked=masked,
            notify=notify,
        )
        self._entries.append(entry)
        return entry

    def entries(self) -> list[LogEntry]:
        """新しい順。"""
        return list(reversed(self._entries))
