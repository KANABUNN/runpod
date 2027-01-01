"""接続先の差し替え口。

管理ロジック（core）は、ここで決めた読み取り結果と操作だけを使う。
デモでは `simulated` が架空のデータで応え、実モデル用では `gemma` が、Podの中の推論サーバーにつなぐ。
できることの違いは `Abilities` で伝える。core は、どちらにつながっているかを知らない。

決めごと:
- 任意のコマンドやファイルパスを受け取る操作は設けない。指定は決まったIDだけ。
- 状態を取得できないときは `MonitorUnavailable` を送出する。ゼロや停止済みで返さない。
- 操作は「要求」であり、完了したかどうかは次の `observe()` で確かめる。
- 要求が届いたか分からないときも `MonitorUnavailable` を送出する。管理側は状態を「不明」にし、
  再接続後に実際の状態から判断する。同じ要求を自動で送り直すことはない。
- 手元への保存では、画面へ渡した内容の版を覚えておく。結果を反映するのは、
  いまも同じ版のファイルだけにする。渡した後に更新された内容を「保存済み」にしない。
- `observe()` を含め、どの操作も待たされない。時間のかかることは別に進め、次の `observe()` で伝える。
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from ..core.forms import InputFile, JobRequest, SettingLine


class MonitorUnavailable(Exception):
    """Podとやり取りできない。`raw` は記録に残す原文。"""

    def __init__(self, raw: str) -> None:
        super().__init__("Podから状態を取得できません。")
        self.raw = raw


class NotFound(Exception):
    """指定されたIDの対象がない。"""


class Clock(Protocol):
    """実機では3つとも同じ速さで進む。試作版では料金・アイドルの計測だけを止められる。"""

    def ops_now(self) -> float:
        """操作の待ち時間とタイムアウトに使う経過秒数。"""

    def session_now(self) -> float:
        """料金とアイドル判定に使う経過秒数。"""

    def wall_now(self) -> datetime:
        """記録と画面に出す時刻。"""


class PodPhase(StrEnum):
    RUNNING = "running"
    STOPPING = "stopping"
    STOPPED = "stopped"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    # 始まる前に取り消した
    CANCELLED = "cancelled"
    # 始まった後に中断した
    INTERRUPTED = "interrupted"


class Area(StrEnum):
    TEMP = "temp"
    PERSISTENT = "persistent"


class Evacuation(StrEnum):
    """持ち出し状況。いまの内容（いまの版）について表す。"""

    UNSAVED = "unsaved"
    # ブラウザーへ渡したが、保存先に書き終えたかどうかを確かめられない
    UNCONFIRMED = "unconfirmed"
    # 保存先に書き終えたことを確かめた
    SAVED = "saved"
    NOT_NEEDED = "not_needed"
    LOCAL_ORIGINAL = "local_original"
    PERSISTENT = "persistent"

    @property
    def at_risk(self) -> bool:
        """停止すると失うおそれがある。停止前の警告と、自動停止の保留の対象にする。"""
        return self in (Evacuation.UNSAVED, Evacuation.UNCONFIRMED)


class SaveResult(StrEnum):
    """画面が知らせる、手元への保存の結果。"""

    # 保存先に書き終えたことを確かめた
    WRITTEN = "written"
    # ブラウザーのダウンロードに渡した。書き終えたかどうかは確かめられない
    UNCONFIRMED = "unconfirmed"
    # 受け取れなかった、または書き込めなかった
    FAILED = "failed"


@dataclass(frozen=True)
class Abilities:
    """接続先にできること。できない操作は、画面に出さず、要求が届いても行わない。"""

    # つないであるAI。ほかは「未接続」と示す
    services: frozenset[str]
    # Podの停止、予約、自動停止と、料金の計算
    pod: bool
    # 成果物のファイルと、手元への保存
    files: bool
    # 生成中の処理の中断
    interrupt: bool
    # 処理中と待ちを合わせて、受け付ける数
    max_active_jobs: int


@dataclass(frozen=True)
class PodReading:
    phase: PodPhase
    # 取得できないときは None
    uptime_seconds: float | None


@dataclass(frozen=True)
class GpuReading:
    """取得できない項目は None。"""

    utilization_percent: float | None
    vram_used_mib: int
    vram_total_mib: int
    temperature_c: float | None
    power_w: float | None
    power_limit_w: float | None


@dataclass(frozen=True)
class HostReading:
    ram_used_gb: float
    ram_total_gb: float


@dataclass(frozen=True)
class ServiceProblem:
    """接続先が確かめた事実。日本語の説明と次の操作は、core/failures.py が組み立てる。"""

    code: str
    facts: Mapping[str, Any] = field(default_factory=dict)
    raw: str | None = None


@dataclass(frozen=True)
class ServiceReading:
    id: str
    installed: bool
    process_running: bool
    loaded: bool
    responding: bool
    crashed: bool
    raw: str | None = None
    # 未導入の理由
    missing: ServiceProblem | None = None
    # 起動できない理由、または使えなくなった理由。片付けると None に戻る
    problem: ServiceProblem | None = None
    # 起動前の点検を終えたか（点検のある接続先だけ）
    prepared: bool = False
    # VRAMを、起動前の量まで空けたか。None なら、使用量の絶対値で判断する
    vram_released: bool | None = None
    # 起動と終了で測った値。記録に残す
    report: str | None = None


@dataclass(frozen=True)
class JobReading:
    id: str
    service: str
    title: str
    log_label: str
    status: JobStatus
    progress: float
    created_at: datetime
    finished_at: datetime | None = None
    code: str | None = None
    raw: str | None = None
    # 受け付けた時点の設定。待っている間に画面で何を変えても変わらない
    settings: tuple[SettingLine, ...] = ()
    # 結果についての補足
    note: str | None = None
    # 中断を頼み、止まったことを確かめている途中
    stopping: bool = False
    # 処理で測った値。記録に残す
    report: str | None = None


@dataclass(frozen=True)
class TransferReading:
    """手元への持ち出し。`ready` になったら画面が受け取り、保存の結果を知らせる。"""

    id: str
    file_ids: tuple[str, ...]
    ready: bool
    progress: float
    # 中身を画面へ渡したか。渡す前に届いた「保存できた」という知らせは受け付けない
    fetched: bool = False


@dataclass(frozen=True)
class FileReading:
    id: str
    area: Area
    kind: str
    name: str
    path: str
    size_bytes: int | None
    created_at: datetime | None
    evacuation: Evacuation
    service: str | None = None
    title: str | None = None
    media: str | None = None
    preview: dict[str, Any] | None = None
    # どの依頼の結果か
    job: str | None = None
    # 内容の版。中身が変わるたびに進む
    version: int = 1


@dataclass(frozen=True)
class StorageReading:
    temp_total_gb: float | None
    temp_used_gb: float | None
    volume_name: str
    volume_mount: str
    # 取得できないとき、または全件走査を避けて調べないときは None（「不明」になる）
    volume_used_gb: float | None
    account_free_quota_gb: float | None
    # アカウント全体の合計使用量。取得できないときは None（無料枠の残りも「不明」になる）
    account_used_gb: float | None


@dataclass(frozen=True)
class Observation:
    taken_at: datetime
    session_at: float
    pod: PodReading
    gpu: GpuReading | None
    host: HostReading | None
    services: dict[str, ServiceReading]
    jobs: tuple[JobReading, ...]
    transfers: tuple[TransferReading, ...]
    files: tuple[FileReading, ...]
    storage: StorageReading
    # 会話の画面に出す内容
    workspace: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class FileContent:
    name: str
    mime: str
    data: bytes


@dataclass(frozen=True)
class OperationTimings:
    """各段階を待つ上限（秒）。接続先ごとに決める。"""

    shutdown: float
    vram_release: float
    launch: float
    respond: float
    pod_stop: float
    # これ以下になればVRAMが空いたとみなす
    vram_released_mib: int
    # 起動前の点検。None なら、点検の段階を設けない
    prepare: float | None = None
    # 終了する前に、生成の中断を待つ時間。過ぎても、終了へは進む
    interrupt: float | None = None


@dataclass(frozen=True)
class PodInfo:
    """画面に出すPodの名前と構成。"""

    name: str
    # 取得できないときは None
    gpu: str | None
    # 本物の推論サーバーにつなぐか。架空のデータなら False
    live: bool = False


class PodBackend(Protocol):
    timings: OperationTimings
    abilities: Abilities

    @property
    def info(self) -> PodInfo: ...

    # 状態の取得
    def observe(self) -> Observation: ...
    def reconnect(self) -> None: ...

    # AIの起動と終了。点検は、timings.prepare があるときだけ頼まれる
    def prepare_service(self, service_id: str) -> None: ...
    def start_service(self, service_id: str) -> None: ...
    def stop_service(self, service_id: str) -> None: ...

    # 処理
    def submit_job(self, request: JobRequest) -> str: ...
    def cancel_job(self, job_id: str) -> None: ...

    # Pod
    def request_pod_stop(self) -> None: ...
    def recheck_pod(self) -> None: ...

    # ファイル
    def register_input(self, file: InputFile) -> str: ...
    def begin_export(self, file_ids: tuple[str, ...]) -> str: ...
    # 返すのは、渡した内容がいまも変わっていないファイルのID。結果はそのファイルにだけ反映する
    def finish_export(self, transfer_id: str, result: SaveResult) -> tuple[str, ...]: ...
    # 「保存不要」（needed=False）は、いまの版が version と同じときだけ反映する。返すのは、反映したかどうか。
    # 比べてから変えるまでの間に、中身の更新が割り込まないようにする
    def set_evacuation_needed(self, file_id: str, needed: bool, version: int | None) -> bool: ...
    def read_file(self, file_id: str) -> FileContent: ...
    def read_export(self, transfer_id: str) -> FileContent: ...
