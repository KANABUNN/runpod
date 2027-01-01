"""GPUの状態。`nvidia-smi` の表示だけを使い、読み取れない値は None にする。"""

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from .process import read_once

_FIELDS = (
    "name", "memory.total", "memory.used", "memory.free",
    "utilization.gpu", "temperature.gpu", "power.draw", "power.limit",
)  # fmt: skip
QUERY = (f"--query-gpu={','.join(_FIELDS)}", "--format=csv,noheader,nounits")
_TIMEOUT = 15.0


@dataclass(frozen=True)
class Gpu:
    """複数枚あるときは合計。推論サーバーも、見えているGPUをすべて使う。"""

    name: str
    total_mib: int
    used_mib: int
    free_mib: int
    utilization: float | None = None
    temperature: float | None = None
    power: float | None = None
    power_limit: float | None = None


def _number(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:  # [N/A] など
        return None
    return value if value >= 0 else None


def _total(values: list[float | None]) -> float | None:
    known = [value for value in values if value is not None]
    return round(sum(known), 1) if len(known) == len(values) else None


def parse(text: str | None) -> Gpu | None:
    rows = [[cell.strip() for cell in line.split(",")] for line in (text or "").splitlines() if line.strip()]
    if not rows or any(len(row) != len(_FIELDS) for row in rows):
        return None
    columns = [[_number(row[n]) for row in rows] for n in range(1, len(_FIELDS))]
    total, used, free, utilization, temperature, power, limit = columns
    memory = [_total(total), _total(used), _total(free)]
    if None in memory or not memory[0]:
        return None
    names = [row[0] for row in rows]
    known_heat = [value for value in temperature if value is not None]
    known_use = [value for value in utilization if value is not None]
    return Gpu(
        names[0] if len(rows) == 1 else f"{names[0]} ×{len(rows)}",
        *(round(value or 0) for value in memory),
        utilization=max(known_use, default=None),
        temperature=max(known_heat, default=None),
        power=_total(power),
        power_limit=_total(limit),
    )


class GpuMeter:
    """一定の間隔で測り、最後の値を覚えておく。画面の更新のたびには測らない。"""

    def __init__(
        self,
        command: Sequence[str],
        *,
        every: float,
        slowly: float,
        now: Callable[[], float] = time.monotonic,
        read: Callable[[Sequence[str], float], str | None] = read_once,
    ) -> None:
        self._command = (*command, *QUERY)
        self._every = every
        self._slowly = slowly
        self._now = now
        self._read = read
        self._lock = threading.Lock()
        self._last: tuple[Gpu | None, float] | None = None
        self._peak: int | None = None
        # AIが動いている間だけ、細かく測る
        self.busy = False
        self._wake = threading.Event()
        self._closed = False

    def start(self) -> None:
        threading.Thread(target=self._run, name="gpu-meter", daemon=True).start()

    def close(self) -> None:
        self._closed = True
        self._wake.set()

    def _run(self) -> None:
        while not self._closed:
            self.measure()
            self._wake.wait(self._every if self.busy else self._slowly)
            self._wake.clear()

    def measure(self) -> Gpu | None:
        """いま測る。数十ミリ秒から、長いと数秒かかる。"""
        gpu = parse(self._read(self._command, _TIMEOUT))
        with self._lock:
            self._last = (gpu, self._now())
            if gpu is not None and self._peak is not None:
                self._peak = max(self._peak, gpu.used_mib)
        return gpu

    @property
    def latest(self) -> Gpu | None:
        """最後に測った値。測れていないか、古くなっていれば None。"""
        with self._lock:
            if self._last is None:
                return None
            gpu, at = self._last
        return gpu if self._now() - at <= 3 * self._slowly + _TIMEOUT else None

    def watch_peak(self) -> None:
        """ここからの最大値を測り始める。"""
        with self._lock:
            self._peak = 0
        self.busy = True
        self._wake.set()

    def peak(self) -> int | None:
        with self._lock:
            peak, self._peak = self._peak, None
        return peak or None
