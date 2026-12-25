"""PodとAIの状態。画面・API・ログで同じ名前を使う。"""

from enum import StrEnum


class PodState(StrEnum):
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"
    UNKNOWN = "unknown"


class AiState(StrEnum):
    NOT_INSTALLED = "not_installed"
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    BUSY = "busy"
    ENDING = "ending"
    ERROR = "error"


POD_LABELS = {
    PodState.RUNNING: "稼働中",
    PodState.STOPPING: "停止処理中",
    PodState.STOPPED: "停止済み",
    PodState.UNKNOWN: "状態不明",
}

AI_LABELS = {
    AiState.NOT_INSTALLED: "未導入",
    AiState.STOPPED: "停止中",
    AiState.STARTING: "起動中",
    AiState.READY: "利用可能",
    AiState.BUSY: "処理中",
    AiState.ENDING: "終了中",
    AiState.ERROR: "エラー",
}
