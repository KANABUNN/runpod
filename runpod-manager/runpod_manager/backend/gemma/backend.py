"""会話・画像認識だけをつないだ接続先。ほかのAI、Podの停止、ファイルの操作は行わない。"""

import shutil
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from ...core.catalog import CATALOG
from ...core.forms import InputFile, JobRequest
from ..base import (
    Abilities,
    FileContent,
    GpuReading,
    NotFound,
    Observation,
    OperationTimings,
    PodInfo,
    PodPhase,
    PodReading,
    SaveResult,
    ServiceReading,
    StorageReading,
)
from .config import Config
from .engine import Engine
from .gpu import GpuMeter
from .supervisor import SERVICE, Supervisor

# 確かめていないAIの読み取り結果。起動していないとも、導入済みとも言わない
_UNCONNECTED = {
    spec.id: ServiceReading(
        id=spec.id,
        installed=False,
        process_running=False,
        loaded=False,
        responding=False,
        crashed=False,
    )
    for spec in CATALOG
    if spec.id != SERVICE
}


class NotSupported(Exception):
    """この接続先では行わない操作。core が先に断るので、ふつうは起きない。"""


class GemmaBackend:
    abilities = Abilities(
        services=frozenset({SERVICE}), pod=False, files=False, interrupt=True, max_active_jobs=2
    )

    def __init__(self, config: Config, wall_now: Callable[[], datetime]) -> None:
        waits = config.waits
        self.config = config
        self.timings = OperationTimings(
            shutdown=waits.shutdown,
            vram_release=waits.vram_release,
            launch=waits.launch,
            respond=waits.respond,
            pod_stop=0,
            vram_released_mib=0,
            prepare=waits.prepare,
            # 生成が止まったと確かめる時間より長く待つ
            interrupt=waits.interrupt + 5,
        )
        self._wall_now = wall_now
        self.meter = GpuMeter(config.gpu_command, every=2.0, slowly=10.0)
        self.server = Supervisor(config, self.meter)
        self.engine = Engine(self.server, self.meter, waits, wall_now)
        self.meter.start()

    def close(self) -> None:
        """管理画面を終える。起動した推論サーバーも終わらせる。"""
        self.engine.close()
        self.server.close()
        self.meter.close()

    # --- 状態の取得 -----------------------------------------------------

    @property
    def info(self) -> PodInfo:
        gpu = self.meter.latest
        name = "模擬試験の環境" if self.config.rehearsal else "このPod"
        return PodInfo(name=name, gpu=gpu.name if gpu is not None else None, live=True)

    def observe(self) -> Observation:
        # 処理を先に読む。終わった処理が残っているのに、AIだけ終了済みに見えることを防ぐ
        jobs, workspace = self.engine.snapshot()
        return Observation(
            taken_at=self._wall_now(),
            session_at=time.monotonic(),
            # この画面はPodの中で動いているので、応えられる間は稼働している
            pod=PodReading(PodPhase.RUNNING, None),
            gpu=self._read_gpu(),
            host=None,
            services={
                spec.id: self.server.reading() if spec.id == SERVICE else _UNCONNECTED[spec.id]
                for spec in CATALOG
            },
            jobs=jobs,
            transfers=(),
            files=(),
            storage=self._read_storage(),
            workspace=workspace,
        )

    def _read_gpu(self) -> GpuReading | None:
        gpu = self.meter.latest
        if gpu is None:
            return None
        return GpuReading(
            utilization_percent=gpu.utilization,
            vram_used_mib=gpu.used_mib,
            vram_total_mib=gpu.total_mib,
            temperature_c=gpu.temperature,
            power_w=gpu.power,
            power_limit_w=gpu.power_limit,
        )

    def _read_storage(self) -> StorageReading:
        """一時領域だけを測る。永続領域は、調べるのに通信が要るので、画面の更新のたびには調べない。"""
        config = self.config
        try:
            usage = shutil.disk_usage(_existing(config.work))
            total, used = round(usage.total / 1e9, 1), round((usage.total - usage.free) / 1e9, 1)
        except OSError:
            total = used = None
        place = config.models.parent if config.models is not None else None
        return StorageReading(
            temp_total_gb=total,
            temp_used_gb=used,
            volume_name="永続領域",
            volume_mount="試験用の場所" if config.rehearsal else str(place or "未指定"),
            volume_used_gb=None,
            account_free_quota_gb=None,
            account_used_gb=None,
        )

    def reconnect(self) -> None:
        """同じPodの中で動いているので、つなぎ直すものはない。"""

    # --- AI ------------------------------------------------------------

    def prepare_service(self, service_id: str) -> None:
        self._only_chat(service_id)
        self.server.prepare()

    def start_service(self, service_id: str) -> None:
        self._only_chat(service_id)
        self.server.launch()

    def stop_service(self, service_id: str) -> None:
        self._only_chat(service_id)
        self.server.stop()

    @staticmethod
    def _only_chat(service_id: str) -> None:
        if service_id != SERVICE:
            raise NotSupported

    # --- 処理 -----------------------------------------------------------

    def submit_job(self, request: JobRequest) -> str:
        self._only_chat(request.service)
        return self.engine.submit(request)

    def cancel_job(self, job_id: str) -> None:
        self.engine.cancel(job_id)

    # --- この接続先では行わない操作 ---------------------------------------

    def request_pod_stop(self) -> None:
        raise NotSupported

    def recheck_pod(self) -> None:
        raise NotSupported

    def register_input(self, file: InputFile) -> str:
        raise NotSupported

    def begin_export(self, file_ids: tuple[str, ...]) -> str:
        raise NotSupported

    def finish_export(self, transfer_id: str, result: SaveResult) -> tuple[str, ...]:
        raise NotSupported

    def set_evacuation_needed(self, file_id: str, needed: bool, version: int | None) -> bool:
        raise NotSupported

    def read_file(self, file_id: str) -> FileContent:
        raise NotFound(file_id)

    def read_export(self, transfer_id: str) -> FileContent:
        raise NotFound(transfer_id)


def _existing(path: Path) -> Path:
    """まだ作っていない場所なら、その上のフォルダーで空き容量を測る。"""
    while not path.exists() and path != path.parent:
        path = path.parent
    return path
