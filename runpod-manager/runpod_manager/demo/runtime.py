"""模擬Podと管理ロジックを、1つの時計に合わせて動かす。

経過時間は「次に何かが起きる時刻」で区切りながら進める。30分をまとめて進めても、
起動の完了・予告・停止は本来の時刻に起きたものとして処理される。
"""

import threading
import time
from collections.abc import Callable
from datetime import datetime

from ..backend.simulated import SimulatedBackend
from ..core.manager import Manager
from ..modes import Mode
from .clock import DemoClock

# 予定の時刻がちょうど今のときに、必ず少しは進めるための幅（秒）
_MIN_STEP = 0.05


class DemoRuntime:
    mode = Mode.DEMO

    def __init__(
        self,
        *,
        real_time: Callable[[], float] = time.monotonic,
        wall_now: Callable[[], datetime] = lambda: datetime.now().astimezone(),
    ) -> None:
        # 画面からの要求と定期処理が同時に触らないようにする
        self.lock = threading.RLock()
        self.epoch = 0
        self._real_time = real_time
        self._wall_now = wall_now
        self.reset()

    def reset(self) -> None:
        """デモを最初の状態に戻す。設定、記録、成果物、料金もすべて初期化する。"""
        self.epoch += 1
        self.auto_clock = True
        self.clock = DemoClock(self._wall_now())
        self.backend = SimulatedBackend(self.clock)
        self.manager = Manager(self.backend, self.clock)
        self._last_real = self._real_time()

    def close(self) -> None:
        """終わらせるものはない。デモは、ほかのプログラムも接続も持たない。"""

    def sync(self) -> None:
        """前回からの実時間の分だけ進める。"""
        now = self._real_time()
        elapsed, self._last_real = now - self._last_real, now
        self._run(elapsed, session=self.auto_clock)

    def advance(self, seconds: float) -> None:
        """試験用に時計を早送りする。料金とアイドルの計測も進む。"""
        self._run(seconds, session=True)

    def advance_operations(self, seconds: float) -> None:
        """起動などの待ち時間だけを進める。料金とアイドルの計測は進めない。"""
        self._run(seconds, session=False)

    def _run(self, seconds: float, *, session: bool) -> None:
        self.manager.tick()
        remaining = seconds
        while remaining > 1e-9:
            step = min(remaining, self._next_event_in(session=session) or remaining)
            self.clock.step(step, session=session)
            self.backend.advance()
            self.manager.tick()
            remaining -= step

    def _next_event_in(self, *, session: bool) -> float | None:
        candidates = [
            seconds
            for seconds in (
                self.backend.next_event_in(),
                self.manager.next_event_in(session_moving=session),
            )
            if seconds is not None
        ]
        if not candidates:
            return None
        nearest = min(candidates)
        return nearest if nearest > 1e-6 else _MIN_STEP
