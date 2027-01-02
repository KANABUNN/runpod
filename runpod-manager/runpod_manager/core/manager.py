"""AIの切替、Podの停止、料金、アイドル停止を調停する。

接続先からの読み取り（Observation）だけを根拠に判断する。操作を要求しても、
読み取りで確かめられるまでは完了とみなさない。読み取れない間は「不明」とし、
手順も自動停止も先へ進めない。

できることは接続先によって違う（`backend.abilities`）。できない操作は、画面に出ていなくても
要求が届けばここで断る。
"""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from ..backend.base import (
    Area,
    Clock,
    Evacuation,
    FileReading,
    JobReading,
    JobStatus,
    MonitorUnavailable,
    NotFound,
    Observation,
    PodBackend,
    PodPhase,
    SaveResult,
    ServiceReading,
    TransferReading,
)
from . import failures
from .billing import DEFAULT_RATE, accrued_cost, format_usd
from .catalog import SPECS, ai_name
from .failures import Failure
from .forms import InvalidInput, JobRequest, parse_file, parse_job
from .idle import Hold, IdleEvent, IdleRules, IdleStatus, IdleWatcher
from .journal import Journal, LogResult
from .operations import (
    Operation,
    OpKind,
    Stage,
    StageKey,
    StageStatus,
    build_stages,
)
from .states import AiState, PodState

MAX_REMEMBERED_REQUESTS = 500

NOT_CONNECTED = "実モデル用の画面では、まだ接続していません。デモで画面を確かめられます。"
NO_POD_CONTROL = (
    "実モデル用の画面では、Podの停止、予約、自動停止を行いません。"
    "利用後はRunpodでPodを停止してください。"
)


class CommandError(Exception):
    """受け付けられない操作。`message` は画面にそのまま表示する。"""

    def __init__(
        self, code: str, message: str, *, status: int = 409, field: str | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        # 直す入力項目。画面は、この項目の欄へ案内する
        self.field = field


@dataclass(frozen=True)
class Outcome:
    status: str
    message: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Settings:
    rate: Decimal = DEFAULT_RATE
    idle: IdleRules = field(default_factory=IdleRules)


@dataclass(frozen=True)
class Reservation:
    source: str
    target: str
    created_at: datetime


@dataclass(frozen=True)
class Billing:
    # True: 加算中、False: 停止済み、None: 確認できない（加算が続くものとして推定）
    active: bool | None
    seconds: float
    rate: Decimal
    amount: Decimal


@dataclass(frozen=True)
class _Request:
    """受け付けた依頼。同じ番号の再送に、元のジョブを返すために覚えておく。"""

    job: str
    content: str


def fingerprint(*content: Any) -> str:
    """依頼の内容を見分ける値。入力文そのものは残さない。"""
    text = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _whole_number(value: Any, label: str, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise InvalidInput(f"{label}は{low}〜{high}の整数で入力してください。")
    return value


def parse_settings(payload: dict[str, Any]) -> Settings:
    expected = {"rate", "idle_enabled", "idle_minutes", "notice_minutes", "extend_minutes"}
    if set(payload) != expected:
        raise InvalidInput("設定項目が正しくありません。")
    try:
        rate = Decimal(str(payload["rate"]))
    except InvalidOperation:
        raise InvalidInput("単価は数字で入力してください。") from None
    if not rate.is_finite() or not Decimal("0.01") <= rate <= Decimal("100"):
        raise InvalidInput("単価は0.01〜100の範囲で入力してください。")
    if rate != rate.quantize(Decimal("0.0001")):
        raise InvalidInput("単価は小数第4位までで入力してください。")
    if not isinstance(payload["idle_enabled"], bool):
        raise InvalidInput("アイドル停止の有効・無効を選んでください。")
    return Settings(
        rate=rate,
        idle=IdleRules(
            enabled=payload["idle_enabled"],
            idle_minutes=_whole_number(payload["idle_minutes"], "予告までの時間", 1, 720),
            notice_minutes=_whole_number(payload["notice_minutes"], "予告から停止まで", 1, 60),
            extend_minutes=_whole_number(payload["extend_minutes"], "延長1回の時間", 5, 240),
        ),
    )


class Manager:
    def __init__(
        self, backend: PodBackend, clock: Clock, settings: Settings | None = None
    ) -> None:
        self.backend = backend
        self.clock = clock
        self.settings = settings or Settings()
        self.journal = Journal(clock.wall_now)
        self.idle = IdleWatcher(clock.session_now())
        self.op: Operation | None = None
        self.last_op: Operation | None = None
        self.reservation: Reservation | None = None
        self.ai_failure: Failure | None = None
        self.monitor_failure: Failure | None = None
        self.pod_failure: Failure | None = None
        self._op_count = 0
        self._last_tick = clock.ops_now()
        self._job_status: dict[str, JobStatus] = {}
        self._requests: dict[str, _Request] = {}
        # 結果の知らせを待っている、手元への保存
        self._exports: dict[str, TransferReading] = {}
        self.obs: Observation = backend.observe()
        self._pod_phase = self.obs.pod.phase

    # ------------------------------------------------------------------
    # いまの状態
    # ------------------------------------------------------------------

    @property
    def known(self) -> bool:
        return self.monitor_failure is None

    @property
    def pod_state(self) -> PodState:
        if self.monitor_failure is not None or self.pod_failure is not None:
            return PodState.UNKNOWN
        return PodState(self.obs.pod.phase.value)

    def service(self, service_id: str) -> ServiceReading:
        return self.obs.services[service_id]

    def active_jobs(self, service_id: str | None = None) -> list[JobReading]:
        return [
            job
            for job in self.obs.jobs
            if job.status in (JobStatus.RUNNING, JobStatus.QUEUED)
            and (service_id is None or job.service == service_id)
        ]

    def unsaved_files(self) -> list[FileReading]:
        """いまの内容を手元に保存できたと、確かめられていないファイル。保存未確認も含める。"""
        return [f for f in self.obs.files if f.evacuation.at_risk]

    def _unsaved_counts(self) -> tuple[int, int]:
        """未保存と、保存未確認の件数。"""
        files = self.unsaved_files()
        unconfirmed = sum(f.evacuation is Evacuation.UNCONFIRMED for f in files)
        return len(files) - unconfirmed, unconfirmed

    def connected(self, service_id: str) -> bool:
        """この画面から使えるようにつないであるAIか。"""
        return service_id in self.backend.abilities.services

    def ai_state(self, service_id: str) -> AiState:
        """最後に確認できた状態。監視が切れている間の「不明」は表示側で重ねる。"""
        if not self.connected(service_id):
            return AiState.NOT_CONNECTED
        reading = self.service(service_id)
        # 起動の点検で見つかった問題は、「未導入」に隠さずに伝える
        if self.ai_failure is not None and self.ai_failure.service == service_id:
            return AiState.ERROR
        if not reading.installed:
            return AiState.NOT_INSTALLED
        op = self.op
        if op is not None:
            if op.source == service_id and op.closing:
                return AiState.ENDING
            if op.target == service_id and (op.launching or op.kind is OpKind.START):
                return AiState.STARTING
        if reading.responding:
            return AiState.BUSY if self.active_jobs(service_id) else AiState.READY
        if reading.process_running:
            return AiState.STARTING
        return AiState.STOPPED

    def occupant(self) -> str | None:
        """GPUを使っているAI。エラーで片付けが済んでいないものも含む。"""
        for reading in self.obs.services.values():
            if reading.process_running:
                return reading.id
        return self.ai_failure.service if self.ai_failure is not None else None

    def billing(self) -> Billing | None:
        """料金の推定。Podの稼働時間を取得できない接続先では、0円とはせず None にする。"""
        seconds = self.obs.pod.uptime_seconds
        if seconds is None:
            return None
        state = self.pod_state
        if self.monitor_failure is not None and self.obs.pod.phase is not PodPhase.STOPPED:
            seconds += self.clock.session_now() - self.obs.session_at
        active = {PodState.UNKNOWN: None, PodState.STOPPED: False}.get(state, True)
        return Billing(
            active=active,
            seconds=seconds,
            rate=self.settings.rate,
            amount=accrued_cost(seconds, self.settings.rate),
        )

    def idle_holds(self) -> tuple[Hold, ...]:
        """1つでもあれば自動停止を保留する条件。"""
        holds: list[Hold] = []
        if self.pod_state is PodState.UNKNOWN:
            holds.append(Hold("unknown", "Podの状態を確認できません"))
        if self.op is not None:
            holds.append(Hold("operation", "AIの起動・終了の途中です"))
        jobs = self.active_jobs()
        running = sum(job.status is JobStatus.RUNNING for job in jobs)
        if running:
            holds.append(Hold("running", f"処理中の作業が{running}件あります"))
        if len(jobs) > running:
            holds.append(Hold("queued", f"待ち行列に{len(jobs) - running}件あります"))
        if self.obs.transfers:
            holds.append(Hold("transfer", "転送中のファイルがあります"))
        unsaved, unconfirmed = self._unsaved_counts()
        if unsaved:
            holds.append(Hold("unsaved", f"未保存の成果物が{unsaved}件あります"))
        if unconfirmed:
            holds.append(Hold("unconfirmed", f"保存未確認の成果物が{unconfirmed}件あります"))
        return tuple(holds)

    def idle_status(self) -> IdleStatus:
        return self.idle.status(
            self.clock.session_now(), self.settings.idle, self.idle_holds(), self._idle_applies()
        )

    def _idle_applies(self) -> bool:
        return self.pod_state in (PodState.RUNNING, PodState.UNKNOWN)

    # ------------------------------------------------------------------
    # 操作できない理由（画面のボタンとAPIの検査で同じものを使う）
    # ------------------------------------------------------------------

    def blocked_reason(self) -> str | None:
        if self.monitor_failure is not None:
            return "監視が切れて状態を確認できないため、操作できません。先に再接続してください。"
        state = self.pod_state
        if state is PodState.UNKNOWN:
            return "Podの状態を確認できないため、操作できません。先に状態を再確認してください。"
        if state is PodState.STOPPED:
            return "Podが停止しています。起動はRunpodコンソールで行います。"
        if state is PodState.STOPPING or (self.op and self.op.kind is OpKind.POD_STOP):
            return "Podの停止処理中のため、操作できません。"
        return None

    def _operation_reason(self) -> str | None:
        if self.op is None:
            return None
        if self.op.target is not None:
            return f"「{ai_name(self.op.target)}」の起動処理中です。完了までお待ちください。"
        return "AIの終了処理中です。完了までお待ちください。"

    def start_reason(self, service_id: str) -> str | None:
        if not self.connected(service_id):
            return NOT_CONNECTED
        reason = self.blocked_reason() or self._operation_reason()
        if reason:
            return reason
        reading = self.service(service_id)
        if not reading.installed:
            return failures.missing_reason(reading.missing)
        return None

    def end_reason(self, service_id: str) -> str | None:
        if not self.connected(service_id):
            return NOT_CONNECTED
        reason = self.blocked_reason()
        # 読み込みには時間がかかるため、中断できる接続先では、起動の途中でもやめられる
        if reason is None and not self._starting(service_id):
            reason = self._operation_reason()
        if reason:
            return reason
        if self.active_jobs(service_id) and not self.backend.abilities.interrupt:
            return "処理が終わるまで終了できません。強制終了はこの試作版の対象外です。"
        return None

    def _starting(self, service_id: str) -> bool:
        """中断できる起動の途中か。"""
        op = self.op
        return (
            self.backend.abilities.interrupt
            and op is not None
            and op.target == service_id
            and op.launching
        )

    def job_reason(self, service_id: str) -> str | None:
        if not self.connected(service_id):
            return NOT_CONNECTED
        reason = self.blocked_reason() or self._operation_reason()
        if reason:
            return reason
        if self.ai_state(service_id) not in (AiState.READY, AiState.BUSY):
            return f"「{ai_name(service_id)}」を起動すると実行できます。"
        if self.reservation is not None:
            return (
                f"「{ai_name(self.reservation.target)}」への切替を予約中のため、"
                "新しい処理は受け付けません。予約を取り消すと再開できます。"
            )
        return None

    def pod_stop_blockers(self) -> list[str]:
        """停止へ進めない理由。未保存の成果物は確認のうえ停止できるため含めない。"""
        if not self.backend.abilities.pod:
            return [NO_POD_CONTROL]
        reason = self.blocked_reason()
        if reason:
            return [reason]
        blockers: list[str] = []
        operation = self._operation_reason()
        if operation:
            blockers.append(operation)
        jobs = self.active_jobs()
        running = sum(job.status is JobStatus.RUNNING for job in jobs)
        if running:
            blockers.append(f"処理中の作業が{running}件あります。完了を待ってください。")
        if len(jobs) > running:
            blockers.append(
                f"待ち行列に{len(jobs) - running}件あります。完了を待つか、待ちを取り消してください。"
            )
        if self.obs.transfers:
            blockers.append("ファイルの転送中です。完了を待ってください。")
        return blockers

    # ------------------------------------------------------------------
    # AIの操作
    # ------------------------------------------------------------------

    def start_ai(
        self, service_id: str, *, confirm_stop: str | None = None, wait: bool = False
    ) -> Outcome:
        """AIを起動する。別のAIが動いているときは、確認済みの内容と一致する場合だけ切り替える。"""
        self._require_service(service_id)
        name = ai_name(service_id)
        op = self.op
        if op is not None and op.target == service_id and self.blocked_reason() is None:
            return Outcome("already", f"「{name}」は起動処理中です。")
        if self.reservation is not None and self.reservation.target == service_id:
            return Outcome("already", f"「{name}」への切替は予約済みです。")
        self._refuse(self.start_reason(service_id))

        if self.ai_failure is not None:
            self._touch()
            self._begin(OpKind.RECOVER, self.ai_failure.service, service_id)
            return Outcome("accepted", f"残った処理を片付けてから「{name}」を起動します。")

        current = self.occupant()
        if current == service_id:
            return Outcome("already", f"「{name}」はすでに起動しています。")
        if current is None:
            self._touch()
            self._begin(OpKind.START, None, service_id)
            return Outcome("accepted", f"「{name}」を起動しています。")

        if self.active_jobs(current):
            if not wait or confirm_stop != current:
                raise CommandError(
                    "BUSY",
                    f"「{ai_name(current)}」が処理中です。完了を待って切り替えるか選んでください。",
                )
            self._touch()
            self._reserve(current, service_id)
            return Outcome("reserved", f"処理が終わったら「{name}」へ切り替えます。")

        if confirm_stop != current:
            raise CommandError(
                "CONFIRM_REQUIRED",
                f"「{ai_name(current)}」を終了して切り替えることを確認してください。",
            )
        self._touch()
        self._begin(OpKind.SWITCH, current, service_id)
        return Outcome("accepted", f"「{name}」へ切り替えています。")

    def end_ai(self, service_id: str, *, interrupt: bool = False) -> Outcome:
        """AIを終了する。処理中なら、中断してよいと確かめた場合（interrupt）だけ進む。"""
        self._require_service(service_id)
        op = self.op
        if op is not None and op.kind is OpKind.END and op.source == service_id:
            return Outcome("already", f"「{ai_name(service_id)}」は終了処理中です。")
        self._refuse(self.end_reason(service_id))
        starting = self._starting(service_id)
        if not starting and self.ai_state(service_id) not in (
            AiState.READY,
            AiState.BUSY,
            AiState.ERROR,
        ):
            raise CommandError("NOT_RUNNING", f"「{ai_name(service_id)}」は起動していません。")
        jobs = self.active_jobs(service_id)
        if jobs and not interrupt:
            raise CommandError(
                "BUSY", "返答を生成しています。中断して終了するか、終わるのを待つかを選んでください。"
            )
        self._touch()
        for job in jobs:
            self.backend.cancel_job(job.id)
        if starting:
            self._abandon_start()
        kind = OpKind.END if self.ai_failure is None else OpKind.RECOVER
        self._begin(kind, service_id, None)
        return Outcome("accepted", f"「{ai_name(service_id)}」を終了しています。")

    def _abandon_start(self) -> None:
        """起動の途中でやめる。始めたものは、この後の終了の手順で片付ける。"""
        op = self.op
        assert op is not None
        self.op, self.last_op = None, op
        self.journal.add(
            self._op_target(op),
            self._op_name(op),
            LogResult.CANCELLED,
            f"起動を途中でやめました（{op.index + 1}/{len(op.stages)} {op.current.label}）。",
        )

    def cancel_reservation(self) -> Outcome:
        if self.reservation is None:
            return Outcome("already", "切替の予約はありません。")
        reservation, self.reservation = self.reservation, None
        self._touch()
        self.journal.add(
            ai_name(reservation.source),
            "切替予約",
            LogResult.CANCELLED,
            f"「{ai_name(reservation.target)}」への切替予約を取り消しました。"
            f"「{ai_name(reservation.source)}」と実行中の処理はそのまま続きます。",
            notify=True,
        )
        return Outcome("accepted", "切替の予約を取り消しました。")

    def recover_ai(self, action: str) -> Outcome:
        """失敗した手順のやり直し。`retry` は起動まで、`release` は片付けだけを行う。"""
        if self.ai_failure is None:
            raise CommandError("NO_FAILURE", "対処が必要なAIのエラーはありません。")
        self._refuse(self.blocked_reason() or self._operation_reason())
        target = self.ai_failure.target if action == "retry" else None
        if action == "retry" and target is not None:
            self._refuse(self.start_reason(target))
        self._touch()
        self._begin(OpKind.RECOVER, self.ai_failure.service, target)
        return Outcome("accepted", "復旧の手順を始めました。")

    # ------------------------------------------------------------------
    # 処理
    # ------------------------------------------------------------------

    def submit_job(self, service_id: str, params: Any, request_id: str) -> Outcome:
        self._require_service(service_id)
        content = fingerprint(service_id, params)
        if accepted := self.accepted(request_id, content):
            return accepted
        self._refuse(self.job_reason(service_id))
        return self.add_job(parse_job(service_id, params), request_id, content)

    def accepted(self, request_id: str, content: str) -> Outcome | None:
        """受付済みの番号なら、元のジョブを返す。同じ番号で内容が違えば、どちらも動かさずに断る。"""
        known = self._requests.get(request_id)
        if known is None:
            return None
        if known.content != content:
            raise CommandError(
                "REQUEST_CHANGED",
                "同じ受付番号で、内容の違う依頼が届いたため、受け付けませんでした。"
                "先に受け付けた依頼は、そのまま続きます。",
            )
        return Outcome("already", "この処理は受付済みです。", {"job": known.job})

    def check_job(self, service_id: str) -> None:
        """いま依頼を受け付けられなければ、理由を付けて断る。"""
        self._refuse(self.job_reason(service_id))
        limit = self.backend.abilities.max_active_jobs
        if len(self.active_jobs()) >= limit:
            raise CommandError(
                "QUEUE_FULL",
                "待ち行列がいっぱいです。完了を待ってください。"
                if limit > 2
                else "先に送った依頼が待っています。始まるのを待つか、待ちを取り消してください。",
            )

    def add_job(self, request: JobRequest, request_id: str, content: str) -> Outcome:
        """確かめ終えた依頼を、接続先へ渡す。"""
        self.check_job(request.service)
        active = len(self.active_jobs())
        self._touch()
        job_id = self.backend.submit_job(request)
        self._requests[request_id] = _Request(job_id, content)
        if len(self._requests) > MAX_REMEMBERED_REQUESTS:
            self._requests.pop(next(iter(self._requests)))
        if active:
            message = f"受け付けました。先の処理が終わりしだい始めます：{request.log_label}"
            self.journal.add(ai_name(request.service), "処理の受付", LogResult.INFO, message)
        return Outcome("accepted", "受け付けました。", {"job": job_id})

    def cancel_job(self, job_id: str) -> Outcome:
        """待っている処理を取り消す。実行中の処理は、中断できる接続先でだけ止める。"""
        self._refuse(self.blocked_reason())
        job = next((j for j in self.obs.jobs if j.id == job_id), None)
        if job is None:
            raise CommandError("NOT_FOUND", "対象の処理が見つかりません。", status=404)
        if job.status is JobStatus.QUEUED:
            self._touch()
            self.backend.cancel_job(job_id)
            return Outcome("accepted", "待ち行列から取り消しました。")
        if not self.backend.abilities.interrupt or job.status is not JobStatus.RUNNING:
            raise CommandError("NOT_QUEUED", "すでに始まった処理は取り消せません。")
        if job.stopping:
            return Outcome("already", "中断しています。止まったことを確かめるまでお待ちください。")
        self._touch()
        self.backend.cancel_job(job_id)
        return Outcome("accepted", "中断しています。")

    # ------------------------------------------------------------------
    # Pod
    # ------------------------------------------------------------------

    def stop_pod(self, acknowledged: list[tuple[str, int]]) -> Outcome:
        """Podを停止する。未保存の成果物は、確認した一覧といまの一覧が、版まで同じときだけ進む。

        `acknowledged` は、消えてもよいと確認したファイルのIDと版の組。確認した後に
        同じファイルが更新された場合も、もう一度確認を求める。
        """
        self._require_pod_control()
        if self.op is not None and self.op.kind is OpKind.POD_STOP:
            return Outcome("already", "Podの停止処理中です。")
        blockers = self.pod_stop_blockers()
        if blockers:
            raise CommandError("STOP_BLOCKED", " ".join(blockers))
        if set(acknowledged) != {(f.id, f.version) for f in self.unsaved_files()}:
            raise CommandError(
                "UNSAVED_CHANGED",
                "確認した後に、未保存の成果物が変わりました。いまの一覧を、もう一度確認してください。"
                if acknowledged
                else "未保存の成果物があります。一覧を確認し、消えてもよいことを確かめてください。",
            )
        self._touch()
        self._begin_pod_stop("user")
        return Outcome("accepted", "Podの停止処理を始めました。")

    def recheck_pod(self) -> Outcome:
        self._require_pod_control()
        if self.pod_failure is None:
            return Outcome("already", "再確認が必要な状態ではありません。")
        if self.monitor_failure is not None:
            raise CommandError("MONITOR_LOST", "先に監視を再接続してください。")
        self._touch()
        self.backend.recheck_pod()
        self.pod_failure = None
        self._observe()
        if self.obs.pod.phase is PodPhase.RUNNING:
            self.journal.add(
                "Pod",
                "状態の再確認",
                LogResult.SUCCESS,
                "Podは稼働中です。停止の要求は届いていませんでした。利用料金は続いています。",
                remedy="停止する場合は、もう一度「Podの停止」を行ってください。",
                notify=True,
            )
        return Outcome("accepted", "Podの状態を取り直しました。")

    def reconnect(self) -> Outcome:
        if self.monitor_failure is None:
            return Outcome("already", "監視は接続されています。")
        self._touch()
        try:
            self.backend.reconnect()
        except MonitorUnavailable as exc:
            self.journal.add(
                "監視",
                "再接続",
                LogResult.FAILED,
                "再接続できませんでした。Podの状態は不明のままです。",
                remedy="少し待ってからもう一度試すか、RunpodコンソールでPodの状態を確認してください。",
                code="MONITOR_LOST",
                raw=exc.raw,
                notify=True,
            )
            raise CommandError("MONITOR_LOST", "再接続できませんでした。") from None
        self._observe()
        return Outcome("accepted", "再接続しました。")

    # ------------------------------------------------------------------
    # アイドル停止と設定
    # ------------------------------------------------------------------

    def note_activity(self) -> None:
        """画面での入力やクリック。監視用の定期通信からは呼ばない。

        予告の表示中は数えない。止めるか続けるかを、予告のボタンで選んでもらうため。
        """
        if not self.idle.in_notice:
            self.idle.restart(self.clock.session_now())

    def extend_idle(self) -> Outcome:
        self._require_pod_control()
        if not self.idle.in_notice:
            raise CommandError("NO_NOTICE", "停止の予告は出ていません。")
        minutes = self.settings.idle.extend_minutes
        self.idle.extend(self.clock.session_now(), self.settings.idle)
        self.journal.add(
            "Pod",
            "アイドル停止",
            LogResult.INFO,
            f"自動停止を{minutes}分延長しました。その間も利用料金は続きます。",
            notify=True,
        )
        return Outcome("accepted", f"{minutes}分延長しました。")

    def cancel_idle(self) -> Outcome:
        self._require_pod_control()
        if not self.idle.in_notice:
            raise CommandError("NO_NOTICE", "停止の予告は出ていません。")
        self.idle.cancel(self.clock.session_now())
        self.journal.add(
            "Pod",
            "アイドル停止",
            LogResult.CANCELLED,
            "自動停止を取り消しました。操作のない時間を0分から数え直します。",
            notify=True,
        )
        return Outcome("accepted", "自動停止を取り消しました。")

    def update_settings(self, payload: dict[str, Any]) -> Outcome:
        self._require_pod_control()
        new = parse_settings(payload)
        self._touch()
        self.settings = new
        idle = new.idle
        idle_text = (
            f"アイドル停止 有効（{idle.idle_minutes}分で予告、"
            f"予告から{idle.notice_minutes}分で停止、延長 {idle.extend_minutes}分）"
            if idle.enabled
            else "アイドル停止 無効"
        )
        self.journal.add(
            "設定",
            "変更",
            LogResult.SUCCESS,
            f"参考単価 {new.rate}米ドル／時、{idle_text}に変更しました。",
        )
        return Outcome("accepted", "設定を保存しました。")

    # ------------------------------------------------------------------
    # ファイル
    # ------------------------------------------------------------------

    def register_input(self, payload: Any) -> Outcome:
        self._refuse(self.blocked_reason())
        chosen = parse_file(payload, "ファイル")
        self._touch()
        file_id = self.backend.register_input(chosen)
        self.journal.add(
            "ファイル",
            "選択",
            LogResult.SUCCESS,
            f"{chosen.name}（{chosen.size:,}バイト）を選びました。"
            "名前とサイズだけを使い、中身は送信していません。",
        )
        return Outcome("accepted", "ファイルを一覧に追加しました。", {"file": file_id})

    def begin_export(self, file_ids: list[str]) -> Outcome:
        self._refuse(self.blocked_reason())
        targets = [self._temp_output(file_id) for file_id in dict.fromkeys(file_ids)]
        if not targets:
            raise CommandError("NOTHING_SELECTED", "保存するファイルを選んでください。", status=400)
        moving = {file_id for t in self.obs.transfers for file_id in t.file_ids}
        if any(f.id in moving for f in targets):
            raise CommandError("TRANSFERRING", "転送中のファイルが含まれています。")
        self._touch()
        transfer_id = self.backend.begin_export(tuple(f.id for f in targets))
        return Outcome("accepted", "転送を始めました。", {"transfer": transfer_id})

    def finish_export(self, transfer_id: str, result: SaveResult) -> Outcome:
        """画面からの、保存の結果の知らせ。

        書き終えたことを確かめた、という知らせで初めて保存済みにする。
        渡した後に更新されたファイルは、手元にあるのが古い内容なので、未保存のまま残す。
        """
        self._refuse(self.blocked_reason())
        transfer = next((t for t in self.obs.transfers if t.id == transfer_id), None)
        if transfer is None or not (transfer.fetched or result is SaveResult.FAILED):
            raise CommandError("NOT_READY", "転送が完了していません。")
        self._touch()
        same = self.backend.finish_export(transfer_id, result)
        self._exports.pop(transfer_id, None)
        if result is SaveResult.FAILED:
            self.journal.add(
                "ファイル",
                "手元に保存",
                LogResult.FAILED,
                f"{self._names(transfer.file_ids)} を保存できませんでした。未保存のまま残しています。",
                remedy="もう一度保存してください。繰り返すときは、保存先の空き容量を確かめるか、"
                "別のフォルダーを選んでください。",
            )
            return Outcome("accepted", "未保存のまま残しました。")
        # 書き終えたことのお知らせは、保存先で付けた名前を知っている画面が出す
        written = result is SaveResult.WRITTEN
        if same and written:
            self.journal.add(
                "ファイル",
                "手元に保存",
                LogResult.SUCCESS,
                f"{self._names(same)} を手元に保存しました。"
                "名前を変えて保存した場合も、ここには元の名前を記録します。",
            )
        elif same:
            self.journal.add(
                "ファイル",
                "手元に保存",
                LogResult.INFO,
                f"{self._names(same)} をブラウザーのダウンロードに渡しました。"
                "保存できたかどうかは、この画面では確認できません。保存先で中身を確かめてください。",
                remedy="保存できていれば、「ファイル」の画面で「保存不要にする」を選ぶと、"
                "停止前の警告と自動停止の保留から外れます。",
                notify=True,
            )
        updated = [file_id for file_id in transfer.file_ids if file_id not in same]
        if updated:
            self.journal.add(
                "ファイル",
                "手元に保存",
                LogResult.INFO,
                f"{self._names(updated)} は、保存している間に更新されました。手元へ渡したのは更新前の"
                "内容です。いまの内容は未保存なので、残す場合はもう一度保存してください。",
                notify=not written,
            )
        return Outcome("accepted", "保存の結果を反映しました。", {"updated": updated})

    def set_evacuation_needed(
        self, file_id: str, needed: bool, version: int | None = None
    ) -> Outcome:
        """「保存不要」にする、または「未保存」に戻す。

        「保存不要」は、利用者が見た版についての選択。その後に更新されていれば、何も変えずに断る。
        「未保存」に戻すのは守る向きの操作なので、版は問わない。
        """
        self._refuse(self.blocked_reason())
        target = self._temp_output(file_id)
        if not self.backend.set_evacuation_needed(file_id, needed, version):
            subject = "会話履歴" if target.kind == "conversation" else f"「{target.name}」"
            raise CommandError(
                "FILE_CHANGED",
                f"{subject}が更新されました。内容を確認して、"
                "必要ならもう一度「保存不要にする」を選んでください。",
            )
        self._touch()
        self.journal.add(
            "ファイル",
            "保存要否の変更",
            LogResult.INFO,
            f"{target.name} を「{'未保存' if needed else '保存不要'}」にしました。",
        )
        return Outcome("accepted", "変更しました。")

    def _names(self, file_ids: Iterable[str]) -> str:
        return "、".join(f.name for f in self.obs.files if f.id in file_ids)

    def _temp_output(self, file_id: str) -> FileReading:
        found = next((f for f in self.obs.files if f.id == file_id), None)
        if found is None:
            raise CommandError("NOT_FOUND", "ファイルが見つかりません。", status=404)
        if found.area is not Area.TEMP or found.evacuation is Evacuation.LOCAL_ORIGINAL:
            raise CommandError("NOT_EXPORTABLE", "このファイルは手元への保存の対象外です。")
        return found

    # ------------------------------------------------------------------
    # 時間の進行
    # ------------------------------------------------------------------

    def tick(self) -> None:
        """読み取り直し、進められる手順と判定をすべて進める。"""
        now = self.clock.ops_now()
        elapsed, self._last_tick = now - self._last_tick, now
        self._observe()
        # 確認できない間は、手順の待ち時間も数えない
        if self.op is not None and self.known and self.op.current.status is StageStatus.ACTIVE:
            self.op.current.elapsed += elapsed
        try:
            while self._step_operation() or self._start_reserved_switch() or self._step_idle():
                self._observe()
        except MonitorUnavailable as exc:
            # 要求が届いたか分からない。送り直さず、再接続後に実際の状態から判断する
            self.lose_monitor(exc.raw)

    def next_event_in(self, *, session_moving: bool) -> float | None:
        """管理側の期限までの秒数。試作版の時計を、期限の時刻で正確に止めるために使う。"""
        candidates: list[float] = []
        if self.op is not None and self.known and self.op.current.timeout is not None:
            candidates.append(max(0.0, self.op.current.timeout - self.op.current.elapsed))
        if session_moving:
            idle = self.idle.next_in(
                self.clock.session_now(),
                self.settings.idle,
                self.idle_holds(),
                self._idle_applies(),
            )
            if idle is not None:
                candidates.append(idle)
        return min(candidates, default=None)

    def _observe(self) -> None:
        try:
            obs = self.backend.observe()
        except MonitorUnavailable as exc:
            self.lose_monitor(exc.raw)
            return
        self.obs = obs
        if self.monitor_failure is not None:
            self.monitor_failure = None
            self.journal.add(
                "監視",
                "再接続",
                LogResult.SUCCESS,
                "再接続しました。表示を最新の状態に更新しました。",
                notify=True,
            )
        self._note_pod_change()
        self._note_job_changes()
        self._note_service_changes()
        self._note_unanswered_exports()

    def lose_monitor(self, raw: str) -> None:
        """Podとやり取りできなくなった。再接続できるまで、状態を「不明」とする。"""
        if self.monitor_failure is None:
            self.monitor_failure = failures.monitor_lost(self.clock.wall_now(), raw)
            self._log_failure("監視", "状態の取得", self.monitor_failure)

    def _note_pod_change(self) -> None:
        before, self._pod_phase = self._pod_phase, self.obs.pod.phase
        if self.obs.pod.phase is not PodPhase.STOPPED or before is PodPhase.STOPPED:
            return
        self.reservation = None
        self.ai_failure = None
        if self.op is None or self.op.kind is not OpKind.POD_STOP:
            # コンソールなど、この画面の外で止められた、または停止の確認が遅れて取れた
            self.op = None
            self.pod_failure = None
            self.journal.add(
                "Pod",
                "停止の検出",
                LogResult.SUCCESS,
                f"Podが停止済みになったことを確認しました。{self._final_cost_text()}",
                notify=True,
            )

    def _note_job_changes(self) -> None:
        for job in self.obs.jobs:
            before = self._job_status.get(job.id)
            if before is job.status:
                continue
            self._job_status[job.id] = job.status
            target = ai_name(job.service)
            if job.status is JobStatus.RUNNING:
                self.journal.add(target, "処理", LogResult.STARTED, f"始めました：{job.log_label}")
            elif job.status is JobStatus.DONE:
                self.journal.add(
                    target,
                    "処理",
                    LogResult.SUCCESS,
                    f"完了しました：{job.log_label}{'。' if job.report else ''}{job.report or ''}",
                    notify=job.service != "chat",
                )
            elif job.status is JobStatus.CANCELLED:
                self.journal.add(
                    target, "処理", LogResult.CANCELLED, f"待ち行列から取り消しました：{job.log_label}"
                )
            elif job.status is JobStatus.INTERRUPTED:
                self.journal.add(
                    target,
                    "処理",
                    LogResult.CANCELLED,
                    f"生成を中断し、推論サーバーの処理が止まったことを確かめました：{job.log_label}",
                )
            elif job.status is JobStatus.FAILED:
                cause, remedy = failures.job_failure(job.code)
                self.journal.add(
                    target,
                    "処理",
                    LogResult.FAILED,
                    f"処理が途中で失敗しました：{job.log_label}{'。' if cause else ''}{cause}",
                    remedy=remedy,
                    code=job.code,
                    raw=job.raw,
                    notify=True,
                )

    def _note_service_changes(self) -> None:
        """利用できるようになった後で、使えなくなったAIを見つける。起動と終了の途中は、手順の側で扱う。"""
        if self.op is not None or self.ai_failure is not None:
            return
        for reading in self.obs.services.values():
            if reading.problem is not None:
                self.ai_failure = failures.service_problem(
                    self.clock.wall_now(), reading.id, reading.problem
                )
                self._log_failure(ai_name(reading.id), "稼働の確認", self.ai_failure)
                return

    def _note_unanswered_exports(self) -> None:
        """結果の知らせがないまま取り下げられた保存。途中で画面を閉じた場合などに起きる。"""
        current = {t.id: t for t in self.obs.transfers}
        lost = [t for key, t in self._exports.items() if key not in current]
        self._exports = current
        if self.obs.pod.phase is PodPhase.STOPPED:
            return
        for transfer in lost:
            self.journal.add(
                "ファイル",
                "手元に保存",
                LogResult.INFO,
                f"{self._names(transfer.file_ids)} の保存が終わったことを確認できませんでした。"
                "保存の途中で画面を閉じた場合などに起きます。",
                remedy="いまの状態を「ファイル」の画面で確かめ、残す場合はもう一度保存してください。",
            )

    # --- 手順 ---------------------------------------------------------

    def _begin(
        self, kind: OpKind, source: str | None, target: str | None, reason: str = "user"
    ) -> None:
        self._op_count += 1
        self.ai_failure = None
        self.op = Operation(
            id=self._op_count,
            kind=kind,
            source=source,
            target=target,
            started_at=self.clock.wall_now(),
            stages=build_stages(kind, source, target, self.backend.timings),
            reason=reason,
        )
        self.journal.add(
            self._op_target(self.op),
            self._op_name(self.op),
            LogResult.STARTED,
            self._op_start_message(self.op),
        )

    def _reserve(self, source: str, target: str) -> None:
        previous = self.reservation
        self.reservation = Reservation(source, target, self.clock.wall_now())
        changed = (
            f"予約先を「{ai_name(previous.target)}」から変更しました。" if previous else ""
        )
        self.journal.add(
            ai_name(source),
            "切替予約",
            LogResult.STARTED,
            f"{changed}実行中の処理がすべて終わったら「{ai_name(target)}」へ切り替えます。",
        )

    def _start_reserved_switch(self) -> bool:
        reservation = self.reservation
        if reservation is None or self.op is not None or self.blocked_reason() is not None:
            return False
        if self.active_jobs(reservation.source):
            return False
        self.reservation = None
        self._begin(OpKind.SWITCH, reservation.source, reservation.target)
        return True

    def _begin_pod_stop(self, reason: str) -> None:
        self._require_pod_control()
        self._begin(OpKind.POD_STOP, self.occupant(), None, reason)
        assert self.op is not None
        temp_files = [f for f in self.obs.files if f.area is Area.TEMP]
        unsaved, unconfirmed = self._unsaved_counts()
        self.op.notes = {
            "temp_files": len(temp_files),
            "unsaved": unsaved,
            "unconfirmed": unconfirmed,
        }

    def _step_operation(self) -> bool:
        op = self.op
        if op is None or not self.known:
            return False
        stage = op.current
        if stage.status is StageStatus.PENDING:
            stage.status = StageStatus.ACTIVE
            self._enter(op, stage)
            return True

        if self._stage_done(op, stage):
            stage.status = StageStatus.DONE
        elif self._stage_expired(stage) and self._may_skip(op, stage):
            stage.status = StageStatus.FAILED
        else:
            failure = self._stage_failure(op, stage)
            if failure is None:
                return False
            self._fail_operation(op, stage, failure)
            return True
        op.index += 1
        if op.finished:
            self._finish_operation(op)
        return True

    def _enter(self, op: Operation, stage: Stage) -> None:
        if stage.key is StageKey.SHUTDOWN and op.source is not None:
            self.backend.stop_service(op.source)
        elif stage.key is StageKey.PREPARE and op.target is not None:
            self.backend.prepare_service(op.target)
        elif stage.key is StageKey.LAUNCH and op.target is not None:
            self.backend.start_service(op.target)
        elif stage.key is StageKey.POD_REQUEST:
            self.backend.request_pod_stop()

    def _stage_done(self, op: Operation, stage: Stage) -> bool:
        match stage.key:
            case StageKey.CHECK:
                return not self.active_jobs(op.source)
            case StageKey.SHUTDOWN:
                return op.source is None or not self.service(op.source).process_running
            case StageKey.VRAM:
                return self._vram_released(op)
            case StageKey.PREPARE:
                return op.target is not None and self.service(op.target).prepared
            case StageKey.LAUNCH:
                return op.target is not None and self.service(op.target).loaded
            case StageKey.RESPOND:
                return op.target is not None and self.service(op.target).responding
            case StageKey.POD_REQUEST:
                return self.obs.pod.phase is not PodPhase.RUNNING
            case StageKey.POD_CONFIRM:
                return self.obs.pod.phase is PodPhase.STOPPED

    def _vram_released(self, op: Operation) -> bool:
        if op.source is not None:
            # 起動前の量と比べられる接続先では、その結果を使う
            released = self.service(op.source).vram_released
            if released is not None:
                return released
        gpu = self.obs.gpu
        return gpu is not None and gpu.vram_used_mib <= self.backend.timings.vram_released_mib

    @staticmethod
    def _stage_expired(stage: Stage) -> bool:
        return stage.timeout is not None and stage.elapsed + 1e-6 >= stage.timeout

    @staticmethod
    def _may_skip(op: Operation, stage: Stage) -> bool:
        """確かめられなくても、先へ進んでよい段階。

        Podを止めればAIも終わり、AIを終了すれば生成も終わる。
        """
        return (op.kind is OpKind.POD_STOP and stage.key is StageKey.SHUTDOWN) or (
            op.kind is OpKind.END and stage.key is StageKey.CHECK
        )

    def _stage_failure(self, op: Operation, stage: Stage) -> Failure | None:
        """まだ終わっていない段階について、失敗と判断できるなら説明を返す。"""
        now = self.clock.wall_now()
        if op.target is not None and op.launching:
            reading = self.service(op.target)
            if reading.problem is not None:
                return failures.service_problem(now, op.target, reading.problem)
            if reading.crashed:
                return failures.start_crashed(now, op.target, reading.raw or "")
        if not self._stage_expired(stage):
            return None

        # サービス側に記録がなければ、確かめた値と待った秒数を記録として残す
        waited = stage.timeout or 0.0
        after = f"(waited {waited:g}s)"
        source_raw = self.service(op.source).raw if op.source else None
        match stage.key:
            case StageKey.SHUTDOWN if op.source is not None:
                raw = source_raw or f"service process: running {after}"
                return failures.shutdown_timeout(now, op.source, op.target, waited, raw)
            case StageKey.VRAM:
                used = self.obs.gpu.vram_used_mib if self.obs.gpu else None
                reading = "unavailable" if used is None else f"{used} MiB"
                raw = source_raw or f"gpu memory used: {reading} {after}"
                return failures.vram_not_released(now, op.source, op.target, used, waited, raw)
            case StageKey.PREPARE | StageKey.LAUNCH | StageKey.RESPOND if op.target is not None:
                target = self.service(op.target)
                running = target.process_running
                raw = target.raw or f"service process: {'' if running else 'not '}running {after}"
                return failures.start_timeout(now, op.target, waited, raw, running=running)
            case StageKey.POD_REQUEST | StageKey.POD_CONFIRM:
                raw = f"pod status: {self.obs.pod.phase.value} {after}"
                return failures.pod_stop_unconfirmed(now, waited, raw)
        return None

    def _fail_operation(self, op: Operation, stage: Stage, failure: Failure) -> None:
        stage.status = StageStatus.FAILED
        failure = failure.at_stage(stage.label, op.index + 1, len(op.stages))
        if failure.scope == "pod":
            self.pod_failure = failure
        else:
            self.ai_failure = failure
        self.op, self.last_op = None, op
        self._log_failure(self._op_target(op), self._op_name(op), failure)

    def _finish_operation(self, op: Operation) -> None:
        self.op, self.last_op = None, op
        if op.kind is OpKind.POD_STOP:
            lost = op.notes.get("temp_files", 0)
            unsaved = f"未保存 {op.notes.get('unsaved', 0)}件"
            if op.notes.get("unconfirmed"):
                unsaved += f"、保存未確認 {op.notes['unconfirmed']}件"
            files = f"一時領域のファイル{lost}件は消えました（うち{unsaved}）。" if lost else ""
            message = f"Podは停止済みです。{self._final_cost_text()}{files}"
        elif op.target is not None:
            message = f"「{ai_name(op.target)}」を利用できます。応答も確認しました。"
            message += self.service(op.target).report or ""
        else:
            source = op.source or ""
            message = f"「{ai_name(source)}」を終了し、VRAMの解放を確認しました。"
            message += self.service(source).report or ""
            message += (
                "Podは稼働中です。利用料金は続きます。"
                if self.backend.abilities.pod
                else failures.STOP_POD_YOURSELF
            )
        self.journal.add(
            self._op_target(op), self._op_name(op), LogResult.SUCCESS, message, notify=True
        )

    # --- アイドル停止 -------------------------------------------------

    def _step_idle(self) -> bool:
        # Podを止められない接続先では、予告も停止もしない
        if not self.backend.abilities.pod:
            return False
        holds = self.idle_holds()
        event = self.idle.evaluate(
            self.clock.session_now(), self.settings.idle, holds, self._idle_applies()
        )
        if event is None:
            return False
        rules = self.settings.idle
        reasons = "、".join(hold.label for hold in holds)
        if event is IdleEvent.NOTICE:
            self.journal.add(
                "Pod",
                "アイドル停止",
                LogResult.STARTED,
                f"操作のない時間が期限に達しました。{rules.notice_minutes}分後にPodを停止します。",
                remedy="続けて使う場合は「延長」か「停止を取り消す」を選んでください。",
            )
        elif event is IdleEvent.NOTICE_WITHDRAWN:
            self.journal.add(
                "Pod",
                "アイドル停止",
                LogResult.HELD,
                f"停止の予告を取り下げました。理由：{reasons}。",
                notify=True,
            )
        elif event is IdleEvent.OVERDUE_HELD:
            self.journal.add(
                "Pod",
                "アイドル停止",
                LogResult.HELD,
                f"期限に達しましたが、停止を保留しています。理由：{reasons}。",
                notify=True,
            )
        elif event is IdleEvent.STOP:
            self.idle.restart(self.clock.session_now())
            self._begin_pod_stop("idle")
        return True

    # ------------------------------------------------------------------
    # 補助
    # ------------------------------------------------------------------

    def _require_service(self, service_id: str) -> None:
        if service_id not in SPECS:
            raise CommandError("NOT_FOUND", "用途の指定が正しくありません。", status=404)

    def _require_pod_control(self) -> None:
        if not self.backend.abilities.pod:
            raise CommandError("NOT_AVAILABLE", NO_POD_CONTROL)

    @staticmethod
    def _refuse(reason: str | None) -> None:
        if reason is not None:
            raise CommandError("NOT_ALLOWED", reason)

    def _touch(self) -> None:
        """ボタンなどの明示的な操作。予告が出ていれば取り下げて数え直す。"""
        if self.idle.in_notice:
            self.journal.add(
                "Pod",
                "アイドル停止",
                LogResult.CANCELLED,
                "操作があったため、停止の予告を取り下げました。",
            )
        self.idle.restart(self.clock.session_now())

    def _final_cost_text(self) -> str:
        amount = format_usd(accrued_cost(self.obs.pod.uptime_seconds or 0.0, self.settings.rate))
        return f"今回の推定稼働料金は{amount}米ドルで止まりました。"

    def _log_failure(self, target: str, operation: str, failure: Failure) -> None:
        stage = (
            f"失敗した段階：{failure.stage_number}/{failure.stage_total} {failure.stage_label}。"
            if failure.stage_label
            else ""
        )
        self.journal.add(
            target,
            operation,
            LogResult.FAILED,
            f"{stage}{failure.cause}{failure.effect}",
            remedy=" ".join(failure.remedies),
            code=failure.code,
            raw=failure.raw,
            notify=True,
        )

    @staticmethod
    def _op_target(op: Operation) -> str:
        if op.kind is OpKind.POD_STOP:
            return "Pod"
        return ai_name(op.target or op.source or "")

    @staticmethod
    def _op_name(op: Operation) -> str:
        if op.kind is OpKind.POD_STOP:
            return "停止（アイドル停止）" if op.reason == "idle" else "停止"
        if op.kind is OpKind.RECOVER:
            return "復旧と起動" if op.target else "復旧"
        return {OpKind.START: "起動", OpKind.SWITCH: "切替", OpKind.END: "終了"}[op.kind]

    @staticmethod
    def _op_start_message(op: Operation) -> str:
        match op.kind:
            case OpKind.START:
                return f"「{ai_name(op.target or '')}」の起動を始めました。"
            case OpKind.SWITCH:
                return (
                    f"「{ai_name(op.source or '')}」を終了し、"
                    f"「{ai_name(op.target or '')}」へ切り替えます。"
                )
            case OpKind.END:
                return f"「{ai_name(op.source or '')}」の終了を始めました。"
            case OpKind.RECOVER if op.target:
                return f"残った処理を片付けてから「{ai_name(op.target)}」を起動します。"
            case OpKind.RECOVER:
                return "残った処理の片付けとVRAMの確認をやり直します。"
            case OpKind.POD_STOP if op.reason == "idle":
                return "予告の時間が過ぎたため、Podの停止を始めました。"
            case _:
                return "Podの停止を始めました。停止を確認するまで利用料金は続きます。"
