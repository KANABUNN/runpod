"""AIの切替・終了とPod停止の手順。段階を順に確かめ、確かめられなければ先へ進まない。"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from ..backend.base import OperationTimings
from .catalog import ai_name


class OpKind(StrEnum):
    START = "start"
    SWITCH = "switch"
    END = "end"
    RECOVER = "recover"
    POD_STOP = "pod_stop"


class StageKey(StrEnum):
    CHECK = "check"
    SHUTDOWN = "shutdown"
    VRAM = "vram"
    PREPARE = "prepare"
    LAUNCH = "launch"
    RESPOND = "respond"
    POD_REQUEST = "pod_request"
    POD_CONFIRM = "pod_confirm"


class StageStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    DONE = "done"
    FAILED = "failed"


@dataclass
class Stage:
    key: StageKey
    label: str
    timeout: float | None = None
    status: StageStatus = StageStatus.PENDING
    elapsed: float = 0.0


@dataclass
class Operation:
    id: int
    kind: OpKind
    source: str | None
    target: str | None
    started_at: datetime
    stages: list[Stage]
    index: int = 0
    # Podの停止で使う。"user"（利用者の操作）か "idle"（アイドル停止）
    reason: str = "user"
    notes: dict[str, int] = field(default_factory=dict)

    @property
    def current(self) -> Stage:
        return self.stages[self.index]

    @property
    def finished(self) -> bool:
        return self.index >= len(self.stages)

    @property
    def closing(self) -> bool:
        """旧AIを終わらせている段階か。"""
        return not self.finished and self.current.key in (
            StageKey.CHECK,
            StageKey.SHUTDOWN,
            StageKey.VRAM,
        )

    @property
    def launching(self) -> bool:
        """新AIを起動している段階か。"""
        return not self.finished and self.current.key in (
            StageKey.PREPARE,
            StageKey.LAUNCH,
            StageKey.RESPOND,
        )


def build_stages(
    kind: OpKind, source: str | None, target: str | None, timings: OperationTimings
) -> list[Stage]:
    """手順の並び。旧AIの終了 → VRAMの解放確認 → 新AIの起動 → 応答確認 の順を崩さない。

    点検のある接続先では、起動の前に点検を置く。VRAMの空きは、その中で確かめる。
    """
    stages: list[Stage] = []

    if kind is OpKind.POD_STOP:
        stages.append(Stage(StageKey.CHECK, "処理中の作業がないことを確認"))
        if source is not None:
            stages.append(
                Stage(StageKey.SHUTDOWN, f"「{ai_name(source)}」を終了", timings.shutdown)
            )
        stages.append(Stage(StageKey.POD_REQUEST, "Podへ停止を要求", timings.pod_stop))
        stages.append(Stage(StageKey.POD_CONFIRM, "停止したことを確認", timings.pod_stop))
        return stages

    if source is not None:
        if kind is OpKind.RECOVER:
            label = f"「{ai_name(source)}」の残った処理を片付け"
        else:
            stages.append(
                Stage(StageKey.CHECK, "処理中の作業がないことを確認", timings.interrupt)
            )
            label = f"「{ai_name(source)}」を終了"
        stages.append(Stage(StageKey.SHUTDOWN, label, timings.shutdown))
        stages.append(Stage(StageKey.VRAM, "VRAMの解放を確認", timings.vram_release))
    elif timings.prepare is None:
        stages.append(Stage(StageKey.VRAM, "VRAMの空きを確認", timings.vram_release))

    if target is not None:
        if timings.prepare is not None:
            stages.append(
                Stage(StageKey.PREPARE, "ファイル、空き容量、GPU、ポートを点検", timings.prepare)
            )
        stages.append(
            Stage(StageKey.LAUNCH, f"「{ai_name(target)}」のモデルを読み込み", timings.launch)
        )
        stages.append(Stage(StageKey.RESPOND, "応答を確認", timings.respond))
    return stages
