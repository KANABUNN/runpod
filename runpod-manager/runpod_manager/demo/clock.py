"""試作版の時計。操作の待ち時間は常に進み、料金とアイドルの計測だけを止められる。"""

from datetime import datetime, timedelta


class DemoClock:
    def __init__(self, wall_start: datetime) -> None:
        self._wall_start = wall_start
        self._ops = 0.0
        self._session = 0.0

    def ops_now(self) -> float:
        return self._ops

    def session_now(self) -> float:
        return self._session

    def wall_now(self) -> datetime:
        return self._wall_start + timedelta(seconds=self._ops)

    def step(self, seconds: float, *, session: bool) -> None:
        self._ops += seconds
        if session:
            self._session += seconds
