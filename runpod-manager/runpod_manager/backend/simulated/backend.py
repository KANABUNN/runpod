"""模擬Pod。架空の状態・計測値・処理結果を、時計に合わせて変化させる。

通信、外部コマンド、ディスクへの書き込みは行わない。
計測値や所要時間は画面を確かめるための値で、実機の実測ではない。
"""

import io
import math
import secrets
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from ...core.catalog import CATALOG, SPECS, AiSpec
from ...core.forms import InputFile, JobRequest
from ..base import (
    Abilities,
    Area,
    Clock,
    Evacuation,
    FileContent,
    FileReading,
    GpuReading,
    HostReading,
    JobReading,
    JobStatus,
    MonitorUnavailable,
    NotFound,
    Observation,
    OperationTimings,
    PodInfo,
    PodPhase,
    PodReading,
    SaveResult,
    ServiceReading,
    StorageReading,
    TransferReading,
)
from .content import (
    MIME,
    ChatMessage,
    chat_reply,
    conversation_markdown,
    no_sample_note,
    read_asset,
    sample_for,
)

_EPS = 1e-6
_HELD_AT = 0.1  # 「完了させない」の間は、残り1割で待たせる

VRAM_TOTAL_MIB = 46_068
VRAM_IDLE_MIB = 4
RAM_TOTAL_GB = 50.0
RAM_BASE_GB = 5.8
TEMP_TOTAL_GB = 70.0
TEMP_BASE_GB = 21.4
FREE_QUOTA_GB = 100.0
OTHER_VOLUMES_GB = 3.1
POD_STOP_SECONDS = 3.0
TRANSFER_SECONDS = 1.6
# 保存の結果が届かない転送は取り下げる。ファイルは「保存済み」にしない
TRANSFER_EXPIRES_SECONDS = 30.0


@dataclass(frozen=True)
class Profile:
    """1つのAIの動き方（デモ値）。"""

    vram_mib: int
    ram_gb: float
    load: float
    warm: float
    stop: float
    release: float
    job: float
    job_vram_mib: int
    job_power_w: int


PROFILES = {
    "chat": Profile(37_240, 9.5, 2.8, 0.9, 1.2, 1.3, 3.2, 1_900, 262),
    "tts": Profile(6_880, 4.1, 1.8, 0.7, 0.9, 0.9, 5.0, 900, 148),
    "image": Profile(35_410, 12.3, 3.0, 0.9, 1.2, 1.5, 14.0, 4_300, 288),
    "music": Profile(13_720, 6.7, 2.2, 0.8, 1.0, 1.0, 12.0, 2_600, 241),
    "score": Profile(4_960, 3.8, 1.6, 0.6, 0.8, 0.9, 8.0, 1_100, 132),
}


class Phase(StrEnum):
    STOPPED = "stopped"
    LOADING = "loading"
    WARMING = "warming"
    READY = "ready"
    STOPPING = "stopping"
    RELEASING = "releasing"
    LEAKING = "leaking"
    CRASHING = "crashing"
    CRASHED = "crashed"
    HUNG = "hung"


class Fault(StrEnum):
    """次の1回だけ起こす障害。"""

    VRAM_RELEASE = "vram_release"
    START_CRASH = "start_crash"
    START_TIMEOUT = "start_timeout"
    JOB = "job"
    POD_STOP = "pod_stop"


@dataclass
class _Service:
    spec: AiSpec
    profile: Profile
    installed: bool = True
    phase: Phase = Phase.STOPPED
    since: float = 0.0
    until: float | None = None
    starts: int = 0

    def enter(self, phase: Phase, now: float, seconds: float | None = None) -> None:
        self.phase = phase
        self.since = now
        self.until = None if seconds is None else now + seconds

    def fraction(self, now: float) -> float:
        if self.until is None or self.until <= self.since:
            return 1.0
        return min(1.0, max(0.0, (now - self.since) / (self.until - self.since)))

    @property
    def process_running(self) -> bool:
        return self.phase in (
            Phase.LOADING,
            Phase.WARMING,
            Phase.READY,
            Phase.STOPPING,
            Phase.CRASHING,
            Phase.HUNG,
        )

    def memory_share(self, now: float) -> float:
        """モデルがメモリーに載っている割合。"""
        match self.phase:
            case Phase.LOADING | Phase.CRASHING:
                return self.fraction(now)
            case Phase.WARMING | Phase.READY | Phase.HUNG | Phase.STOPPING | Phase.LEAKING:
                return 1.0
            case Phase.RELEASING:
                return 1.0 - self.fraction(now)
        return 0.0


@dataclass
class _Job:
    id: str
    request: JobRequest
    created_at: datetime
    duration: float
    remaining: float
    status: JobStatus = JobStatus.QUEUED
    finished_at: datetime | None = None
    code: str | None = None
    raw: str | None = None
    note: str | None = None

    @property
    def progress(self) -> float:
        if self.status is JobStatus.DONE:
            return 1.0
        return 1.0 - self.remaining / self.duration


@dataclass
class _Transfer:
    id: str
    file_ids: tuple[str, ...]
    remaining: float
    expires_in: float = TRANSFER_EXPIRES_SECONDS
    # 画面へ渡した中身と、そのときの各ファイルの版。渡すまでは空
    content: FileContent | None = field(default=None, repr=False)
    versions: dict[str, int] = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        return self.remaining <= _EPS


@dataclass
class _File:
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
    job: str | None = None
    data: bytes | None = field(default=None, repr=False)
    version: int = 1


class SimulatedBackend:
    info = PodInfo(name="kanabun-ai", gpu="NVIDIA A40 48GB × 1")
    timings = OperationTimings(
        shutdown=20.0,
        vram_release=6.0,
        launch=20.0,
        respond=8.0,
        pod_stop=10.0,
        vram_released_mib=600,
    )
    abilities = Abilities(
        services=frozenset(SPECS), pod=True, files=True, interrupt=False, max_active_jobs=20
    )

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._last = clock.ops_now()
        self._services = {
            spec.id: _Service(spec, PROFILES[spec.id]) for spec in CATALOG
        }
        self._jobs: list[_Job] = []
        self._transfers: dict[str, _Transfer] = {}
        self._files: dict[str, _File] = {}
        self._messages: list[ChatMessage] = []
        self._numbers: dict[str, int] = {}
        self._pod = PodPhase.RUNNING
        self._pod_started = clock.session_now()
        self._pod_uptime_final = 0.0
        self._pod_stops_at: float | None = None
        self._pod_stop_lost = False
        self._hang_next: str | None = None
        self._temperature = 33.0
        self._power = 31.0

        # 試験ツールから変える条件
        self.connected = True
        self.armed: set[Fault] = set()
        self.hold_jobs = False
        self.hold_transfers = False
        self.account_usage_known = False

    # ------------------------------------------------------------------
    # 状態の取得
    # ------------------------------------------------------------------

    def observe(self) -> Observation:
        if not self.connected:
            raise MonitorUnavailable(self._disconnect_log())
        now = self._clock.ops_now()
        up = self._pod is not PodPhase.STOPPED
        return Observation(
            taken_at=self._clock.wall_now(),
            session_at=self._clock.session_now(),
            pod=PodReading(self._pod, self._uptime()),
            gpu=self._read_gpu(now) if up else None,
            host=self._read_host(now) if up else None,
            services={sid: self._read_service(s) for sid, s in self._services.items()},
            jobs=tuple(self._read_job(job) for job in self._jobs),
            transfers=tuple(
                TransferReading(
                    id=t.id,
                    file_ids=t.file_ids,
                    ready=t.ready,
                    progress=1.0 - t.remaining / TRANSFER_SECONDS,
                    fetched=t.content is not None,
                )
                for t in self._transfers.values()
            ),
            files=tuple(self._read_file(f) for f in self._files.values())
            + self._persistent_files(),
            storage=self._read_storage(),
            workspace={"messages": self._read_messages()},
        )

    def reconnect(self) -> None:
        self.connected = True

    def _uptime(self) -> float:
        if self._pod is PodPhase.STOPPED:
            return self._pod_uptime_final
        return self._clock.session_now() - self._pod_started

    def _read_gpu(self, now: float) -> GpuReading:
        used = VRAM_IDLE_MIB + sum(
            s.profile.vram_mib * s.memory_share(now) for s in self._services.values()
        )
        job = self._running_job()
        if job is not None:
            used += self._services[job.request.service].profile.job_vram_mib
        return GpuReading(
            utilization_percent=self._utilization(now),
            vram_used_mib=round(used),
            vram_total_mib=VRAM_TOTAL_MIB,
            temperature_c=round(self._temperature, 1),
            power_w=round(self._power, 1),
            power_limit_w=300.0,
        )

    def _read_host(self, now: float) -> HostReading:
        used = RAM_BASE_GB + sum(
            s.profile.ram_gb * s.memory_share(now) for s in self._services.values()
        )
        return HostReading(round(used + 0.15 * math.sin(now / 7), 1), RAM_TOTAL_GB)

    def _read_service(self, service: _Service) -> ServiceReading:
        return ServiceReading(
            id=service.spec.id,
            installed=service.installed,
            process_running=service.process_running,
            loaded=service.phase in (Phase.WARMING, Phase.READY, Phase.HUNG),
            responding=service.phase is Phase.READY,
            crashed=service.phase is Phase.CRASHED,
            raw=self._service_log(service),
        )

    def _read_job(self, job: _Job) -> JobReading:
        return JobReading(
            id=job.id,
            service=job.request.service,
            title=job.request.title,
            log_label=job.request.log_label,
            status=job.status,
            progress=round(job.progress, 3),
            created_at=job.created_at,
            finished_at=job.finished_at,
            code=job.code,
            raw=job.raw,
            settings=job.request.settings,
            note=job.note,
        )

    @staticmethod
    def _read_file(f: _File) -> FileReading:
        return FileReading(
            id=f.id,
            area=f.area,
            kind=f.kind,
            name=f.name,
            path=f.path,
            size_bytes=f.size_bytes,
            created_at=f.created_at,
            evacuation=f.evacuation,
            service=f.service,
            title=f.title,
            media=f.media,
            preview=f.preview,
            job=f.job,
            version=f.version,
        )

    def _persistent_files(self) -> tuple[FileReading, ...]:
        """永続領域の中身。大きさは依頼書の概算で、実ファイルはない。"""
        entries = [
            (f"model-{s.spec.id}", "model", s.spec.model_id.split("/")[-1] + "/",
             "/workspace/models/", int(s.spec.storage_gb * 1e9), s.spec.id)
            for s in self._services.values()
            if s.installed
        ]
        entries += [
            ("setup-restore", "setup", "restore.sh", "/workspace/setup/", 6_144, None),
            ("setup-lock", "setup", "requirements.lock", "/workspace/setup/", 14_336, None),
            ("setup-workflow", "setup", "workflows/", "/workspace/setup/", 81_920, None),
        ]
        return tuple(
            FileReading(
                id=file_id,
                area=Area.PERSISTENT,
                kind=kind,
                name=name,
                path=folder + name,
                size_bytes=size,
                created_at=None,
                evacuation=Evacuation.PERSISTENT,
                service=service,
            )
            for file_id, kind, name, folder, size, service in entries
        )

    def _read_storage(self) -> StorageReading:
        outputs = sum(f.size_bytes or 0 for f in self._files.values() if f.kind != "input")
        volume = sum(s.spec.storage_gb for s in self._services.values() if s.installed)
        return StorageReading(
            temp_total_gb=TEMP_TOTAL_GB,
            temp_used_gb=(
                None if self._pod is PodPhase.STOPPED else round(TEMP_BASE_GB + outputs / 1e9, 1)
            ),
            volume_name="kanabun-ai-models",
            volume_mount="/workspace",
            volume_used_gb=round(volume, 1),
            account_free_quota_gb=FREE_QUOTA_GB,
            account_used_gb=(
                round(volume + OTHER_VOLUMES_GB, 1) if self.account_usage_known else None
            ),
        )

    def _read_messages(self) -> list[dict[str, Any]]:
        progress = {job.id: job.progress for job in self._jobs}
        result = []
        for m in self._messages:
            text = m.text
            if m.state == "writing":
                # 実機のストリーミング表示を模して、進み具合に応じた長さだけ見せる
                share = max(0.0, (progress.get(m.job or "", 0.0) - 0.25) / 0.75)
                text = text[: round(len(text) * share)]
            result.append(
                {
                    "id": m.id,
                    "job": m.job,
                    "role": m.role,
                    "text": text,
                    "at": m.at,
                    "state": m.state,
                    "attachments": [{"name": a.name, "size": a.size} for a in m.attachments],
                }
            )
        return result

    # ------------------------------------------------------------------
    # AIの起動と終了
    # ------------------------------------------------------------------

    def prepare_service(self, service_id: str) -> None:
        """点検の段階を設けていないため、呼ばれない。"""
        raise NotImplementedError

    def start_service(self, service_id: str) -> None:
        service = self._find_service(service_id)
        if service.process_running or not service.installed:
            return
        now = self._clock.ops_now()
        service.starts += 1
        if self._take(Fault.START_CRASH):
            service.enter(Phase.CRASHING, now, service.profile.load * 0.7)
        elif self._take(Fault.START_TIMEOUT):
            service.enter(Phase.LOADING, now, service.profile.load)
            self._hang_next = service_id
        else:
            service.enter(Phase.LOADING, now, service.profile.load)

    def stop_service(self, service_id: str) -> None:
        service = self._find_service(service_id)
        now = self._clock.ops_now()
        if service.phase is Phase.LEAKING:
            service.enter(Phase.RELEASING, now, service.profile.release)
        elif service.phase is Phase.CRASHED:
            service.enter(Phase.STOPPED, now)
        elif service.process_running and service.phase is not Phase.STOPPING:
            service.enter(Phase.STOPPING, now, service.profile.stop)

    def start_count(self, service_id: str) -> int:
        """これまでに実際に起動した回数。二重起動していないことの確認に使う。"""
        return self._find_service(service_id).starts

    def set_installed(self, service_id: str, installed: bool) -> None:
        self._find_service(service_id).installed = installed

    def is_running(self, service_id: str) -> bool:
        return self._find_service(service_id).phase is not Phase.STOPPED

    def _find_service(self, service_id: str) -> _Service:
        if service_id not in self._services:
            raise NotFound(service_id)
        return self._services[service_id]

    # ------------------------------------------------------------------
    # 処理
    # ------------------------------------------------------------------

    def submit_job(self, request: JobRequest) -> str:
        duration = self._services[request.service].profile.job
        job = _Job(
            id=self._next_id("job"),
            request=request,
            created_at=self._clock.wall_now(),
            duration=duration,
            remaining=duration,
        )
        self._jobs.append(job)
        if request.service == "chat":
            self._messages.append(
                ChatMessage(
                    id=self._next_id("message"),
                    role="user",
                    text=request.params["message"],
                    at=self._clock.wall_now(),
                    attachments=tuple(request.params["images"]),
                    job=job.id,
                )
            )
        self._start_next_job()
        return job.id

    def cancel_job(self, job_id: str) -> None:
        job = next((j for j in self._jobs if j.id == job_id), None)
        if job is None:
            raise NotFound(job_id)
        if job.status is JobStatus.QUEUED:
            job.status = JobStatus.CANCELLED
            job.finished_at = self._clock.wall_now()
            self._messages = [m for m in self._messages if m.job != job_id]

    def _running_job(self) -> _Job | None:
        return next((j for j in self._jobs if j.status is JobStatus.RUNNING), None)

    def _start_next_job(self) -> None:
        if self._running_job() is not None:
            return
        job = next((j for j in self._jobs if j.status is JobStatus.QUEUED), None)
        if job is None:
            return
        job.status = JobStatus.RUNNING
        if job.request.service == "chat":
            params = job.request.params
            turn = sum(m.role == "assistant" for m in self._messages)
            self._messages.append(
                ChatMessage(
                    id=self._next_id("message"),
                    role="assistant",
                    text=chat_reply(params["message"], tuple(params["images"]), turn),
                    at=self._clock.wall_now(),
                    job=job.id,
                    state="writing",
                )
            )

    def _finish_job(self, job: _Job) -> None:
        job.finished_at = self._clock.wall_now()
        service = job.request.service
        reply = next((m for m in self._messages if m.job == job.id and m.role == "assistant"), None)
        if self._take(Fault.JOB):
            job.status = JobStatus.FAILED
            job.code = "JOB_FAILED"
            job.raw = (
                f"[demo] {SPECS[service].runtime}\n"
                "HTTP 500 Internal Server Error\n"
                "RuntimeError: CUDA error: out of memory (requested 3.12 GiB)"
            )
            if reply is not None:
                reply.state = "failed"
                reply.text = ""
        else:
            job.status = JobStatus.DONE
            if reply is not None:
                reply.state = "done"
            else:
                self._add_output(job)
        if service == "chat":
            self._update_conversation()
        self._start_next_job()

    # ------------------------------------------------------------------
    # ファイル
    # ------------------------------------------------------------------

    def register_input(self, file: InputFile) -> str:
        file_id = self._next_id("file")
        self._files[file_id] = _File(
            id=file_id,
            area=Area.TEMP,
            kind="input",
            name=file.name,
            path=f"/opt/ai/inputs/{file.name}",
            size_bytes=file.size,
            created_at=self._clock.wall_now(),
            evacuation=Evacuation.LOCAL_ORIGINAL,
        )
        return file_id

    def begin_export(self, file_ids: tuple[str, ...]) -> str:
        for file_id in file_ids:
            if file_id not in self._files:
                raise NotFound(file_id)
        for file_id in file_ids:
            # 前と同じ場所を選ぶと、ブラウザーは新しい中身を書く前に、古い控えを空にする。
            # 前の「保存済み」はもう当てにできないので、書き終えるまでは未保存として扱う
            self._files[file_id].evacuation = Evacuation.UNSAVED
        # 連番にすると、デモを初期化した後に同じ番号が現れ、前の保存の知らせを取り違える
        transfer_id = f"transfer-{secrets.token_hex(8)}"
        self._transfers[transfer_id] = _Transfer(transfer_id, file_ids, TRANSFER_SECONDS)
        return transfer_id

    def finish_export(self, transfer_id: str, result: SaveResult) -> tuple[str, ...]:
        transfer = self._find_transfer(transfer_id)
        del self._transfers[transfer_id]
        same = tuple(
            file_id
            for file_id, version in transfer.versions.items()
            if file_id in self._files and self._files[file_id].version == version
        )
        for file_id in same:
            file = self._files[file_id]
            if result is SaveResult.WRITTEN:
                file.evacuation = Evacuation.SAVED
            elif result is SaveResult.UNCONFIRMED and file.evacuation is Evacuation.UNSAVED:
                # 保存の途中で「保存不要」にしたものは、その選択を残す
                file.evacuation = Evacuation.UNCONFIRMED
        return same

    def set_evacuation_needed(self, file_id: str, needed: bool, version: int | None) -> bool:
        if file_id not in self._files:
            raise NotFound(file_id)
        file = self._files[file_id]
        if not needed and file.version != version:
            return False
        file.evacuation = Evacuation.UNSAVED if needed else Evacuation.NOT_NEEDED
        return True

    def read_file(self, file_id: str) -> FileContent:
        f = self._files.get(file_id)
        if f is None or f.data is None:
            raise NotFound(file_id)
        return FileContent(f.name, MIME["." + f.name.rsplit(".", 1)[-1]], f.data)

    def read_export(self, transfer_id: str) -> FileContent:
        """画面へ渡す中身。初めて渡すときに版と一緒に固定し、読み直しにも同じものを返す。"""
        transfer = self._find_transfer(transfer_id)
        if not transfer.ready:
            raise NotFound(transfer_id)
        if transfer.content is None:
            transfer.content = self._pack(transfer.file_ids)
            transfer.versions = {
                file_id: self._files[file_id].version for file_id in transfer.file_ids
            }
        return transfer.content

    def _pack(self, file_ids: tuple[str, ...]) -> FileContent:
        """1件ならそのまま、複数なら1つのZIPにする。"""
        if len(file_ids) == 1:
            return self.read_file(file_ids[0])
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for file_id in file_ids:
                content = self.read_file(file_id)
                archive.writestr(content.name, content.data)
        name = f"デモ結果_まとめ_{self._clock.wall_now():%Y%m%d-%H%M%S}.zip"
        return FileContent(name, MIME[".zip"], buffer.getvalue())

    def _find_transfer(self, transfer_id: str) -> _Transfer:
        if transfer_id not in self._transfers:
            raise NotFound(transfer_id)
        return self._transfers[transfer_id]

    def _add_output(self, job: _Job) -> None:
        sample = sample_for(job.request)
        if sample is None:
            job.note = no_sample_note(job.request)
            return
        data = read_asset(sample.asset)
        file_id = self._next_id("file")
        stamp = f"{self._clock.wall_now():%Y%m%d-%H%M%S}"
        number = file_id.rsplit("-", 1)[-1]
        name = f"デモ結果_{sample.label}_{stamp}_{int(number):02d}{sample.asset.suffix}"
        service = job.request.service
        self._files[file_id] = _File(
            id=file_id,
            area=Area.TEMP,
            kind="output",
            name=name,
            path=f"/opt/ai/outputs/{service}/{name}",
            size_bytes=len(data),
            created_at=self._clock.wall_now(),
            evacuation=Evacuation.UNSAVED,
            service=service,
            title=job.request.title,
            media=sample.media,
            preview=sample.preview,
            job=job.id,
            data=data,
        )

    def _update_conversation(self) -> None:
        """会話履歴も一時領域のファイルとして扱い、増えるたびに版を進めて未保存へ戻す。"""
        data = conversation_markdown(self._messages).encode("utf-8")
        existing = next((f for f in self._files.values() if f.kind == "conversation"), None)
        if existing is not None:
            existing.data = data
            existing.size_bytes = len(data)
            existing.version += 1
            existing.evacuation = Evacuation.UNSAVED
            return
        file_id = self._next_id("file")
        name = f"デモ結果_会話履歴_{self._clock.wall_now():%Y%m%d-%H%M%S}.md"
        self._files[file_id] = _File(
            id=file_id,
            area=Area.TEMP,
            kind="conversation",
            name=name,
            path=f"/opt/ai/outputs/chat/{name}",
            size_bytes=len(data),
            created_at=self._clock.wall_now(),
            evacuation=Evacuation.UNSAVED,
            service="chat",
            title="会話履歴",
            media="text",
            data=data,
        )

    # ------------------------------------------------------------------
    # Pod
    # ------------------------------------------------------------------

    def request_pod_stop(self) -> None:
        if self._pod is not PodPhase.RUNNING:
            return
        self._pod = PodPhase.STOPPING
        if self._take(Fault.POD_STOP):
            self._pod_stop_lost = True
        else:
            self._pod_stops_at = self._clock.ops_now() + POD_STOP_SECONDS

    def recheck_pod(self) -> None:
        if self._pod_stop_lost:
            self._pod_stop_lost = False
            self._pod = PodPhase.RUNNING

    def _finish_pod_stop(self) -> None:
        self._pod_uptime_final = self._uptime()
        self._pod = PodPhase.STOPPED
        self._pod_stops_at = None
        now = self._clock.ops_now()
        for service in self._services.values():
            service.enter(Phase.STOPPED, now)
        # 一時領域は停止で消える
        self._files.clear()
        self._transfers.clear()
        self._messages.clear()
        self._jobs.clear()

    # ------------------------------------------------------------------
    # 時間の進行（試作版だけの仕組み）
    # ------------------------------------------------------------------

    def next_event_in(self) -> float | None:
        """次に中の状態が変わるまでの秒数。"""
        now = self._clock.ops_now()
        candidates = [s.until - now for s in self._services.values() if s.until is not None]
        if self._pod_stops_at is not None:
            candidates.append(self._pod_stops_at - now)
        job = self._running_job()
        if job is not None:
            left = job.remaining - (job.duration * _HELD_AT if self.hold_jobs else 0.0)
            if left > _EPS:
                candidates.append(left)
        for transfer in self._transfers.values():
            if transfer.ready:
                candidates.append(transfer.expires_in)
            else:
                held = TRANSFER_SECONDS * _HELD_AT if self.hold_transfers else 0.0
                if transfer.remaining - held > _EPS:
                    candidates.append(transfer.remaining - held)
        return max(0.0, min(candidates)) if candidates else None

    def advance(self) -> None:
        """時計の現在時刻まで進める。"""
        now = self._clock.ops_now()
        elapsed, self._last = now - self._last, now
        for service in self._services.values():
            if service.until is not None and now + _EPS >= service.until:
                self._next_phase(service, now)
        self._advance_job(elapsed)
        self._advance_transfers(elapsed)
        if self._pod_stops_at is not None and now + _EPS >= self._pod_stops_at:
            self._finish_pod_stop()
        self._advance_sensors(now, elapsed)

    def _next_phase(self, service: _Service, now: float) -> None:
        profile = service.profile
        match service.phase:
            case Phase.LOADING if self._hang_next == service.spec.id:
                self._hang_next = None
                service.enter(Phase.HUNG, now)
            case Phase.LOADING:
                service.enter(Phase.WARMING, now, profile.warm)
            case Phase.WARMING:
                service.enter(Phase.READY, now)
            case Phase.CRASHING:
                service.enter(Phase.CRASHED, now)
            case Phase.STOPPING if self._take(Fault.VRAM_RELEASE):
                service.enter(Phase.LEAKING, now)
            case Phase.STOPPING:
                service.enter(Phase.RELEASING, now, profile.release)
            case Phase.RELEASING:
                service.enter(Phase.STOPPED, now)

    def _advance_job(self, elapsed: float) -> None:
        job = self._running_job()
        if job is None:
            return
        job.remaining = _reduce(job.remaining, elapsed, job.duration, self.hold_jobs)
        if job.remaining <= _EPS:
            self._finish_job(job)

    def _advance_transfers(self, elapsed: float) -> None:
        for transfer in list(self._transfers.values()):
            if transfer.ready:
                transfer.expires_in -= elapsed
                if transfer.expires_in <= _EPS:
                    # 渡した後に知らせが途絶えたものは、書き終えたかどうかが分からない
                    self.finish_export(transfer.id, SaveResult.UNCONFIRMED)
            else:
                transfer.remaining = _reduce(
                    transfer.remaining, elapsed, TRANSFER_SECONDS, self.hold_transfers
                )

    def _advance_sensors(self, now: float, elapsed: float) -> None:
        job = self._running_job()
        loaded = any(s.memory_share(now) > 0.05 for s in self._services.values())
        if job is not None:
            power = self._services[job.request.service].profile.job_power_w
        else:
            power = 72 if loaded else 31
        temperature = 30 + power * 0.145
        # 実際の機器と同じように、目標値へ少しずつ近づける
        self._power += (power - self._power) * (1 - math.exp(-elapsed / 1.5))
        self._temperature += (temperature - self._temperature) * (1 - math.exp(-elapsed / 18))

    def _utilization(self, now: float) -> float:
        wobble = 0.5 + 0.5 * math.sin(now * 1.7) * math.cos(now * 0.6)
        if self._running_job() is not None:
            return round(90 + 9 * wobble)
        if any(s.phase in (Phase.LOADING, Phase.CRASHING) for s in self._services.values()):
            return round(12 + 22 * wobble)
        return 0.0

    # ------------------------------------------------------------------
    # 補助
    # ------------------------------------------------------------------

    def _take(self, fault: Fault) -> bool:
        """仕込まれた障害を1回分使う。"""
        if fault in self.armed:
            self.armed.discard(fault)
            return True
        return False

    def _next_id(self, kind: str) -> str:
        self._numbers[kind] = self._numbers.get(kind, 0) + 1
        return f"{kind}-{self._numbers[kind]}"

    def _disconnect_log(self) -> str:
        return (
            "[demo] GET http://127.0.0.1:8790/internal/pod/status\n"
            "ConnectionResetError: [Errno 104] Connection reset by peer\n"
            "monitor: retry 3/3 failed"
        )

    def _service_log(self, service: _Service) -> str | None:
        runtime = service.spec.runtime
        used = VRAM_IDLE_MIB + service.profile.vram_mib
        match service.phase:
            case Phase.LEAKING:
                return (
                    "[demo] nvidia-smi --query-compute-apps=pid,used_memory --format=csv\n"
                    "pid, used_gpu_memory [MiB]\n"
                    f"4182, {service.profile.vram_mib} MiB\n"
                    f"vram check: used={used}MiB limit={self.timings.vram_released_mib}MiB -> not released"
                )
            case Phase.CRASHED:
                return (
                    f"[demo] {runtime}\n"
                    "torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.50 GiB.\n"
                    "GPU 0 has a total capacity of 44.99 GiB of which 1.87 GiB is free.\n"
                    "process exited with code 1"
                )
            case Phase.HUNG:
                return (
                    f"[demo] {runtime}\n"
                    "GET /health -> HTTP 503 Service Unavailable\n"
                    '{"error": {"message": "Loading model", "type": "unavailable_error", "code": 503}}'
                )
        return None


def _reduce(remaining: float, elapsed: float, duration: float, held: bool) -> float:
    if not held:
        return max(0.0, remaining - elapsed)
    floor = duration * _HELD_AT
    return remaining if remaining <= floor else max(floor, remaining - elapsed)
