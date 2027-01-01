"""実モデルへの接続と管理ロジックを組み合わせて動かす。

デモのような時計の早送りや初期化はない。会話と添付画像は、ここのメモリーにだけある。
"""

import threading
import time
from datetime import datetime

from ..backend.gemma import Config, GemmaBackend
from ..core.limits import IMAGES
from ..core.manager import Manager
from ..modes import Mode
from .attachments import AttachmentStore


class RealClock:
    def ops_now(self) -> float:
        return time.monotonic()

    def session_now(self) -> float:
        return time.monotonic()

    def wall_now(self) -> datetime:
        return datetime.now().astimezone()


class GemmaRuntime:
    mode = Mode.GEMMA
    # 起動し直すまで、最初の状態には戻らない
    epoch = 1

    def __init__(self, config: Config) -> None:
        # 画面からの要求と定期処理が同時に触らないようにする。推論との通信の間は、持ったままにしない
        self.lock = threading.RLock()
        self.clock = RealClock()
        self.backend = GemmaBackend(config, self.clock.wall_now)
        self.attachments = AttachmentStore(
            IMAGES, time.monotonic, self.backend.engine.image_bytes
        )
        self.manager = Manager(self.backend, self.clock)

    @property
    def rehearsal(self) -> bool:
        return self.backend.config.rehearsal

    def sync(self) -> None:
        self.attachments.sweep()
        self.manager.tick()

    def close(self) -> None:
        """会話と画像を手放し、起動した推論サーバーを終わらせる。"""
        self.attachments.clear()
        self.backend.close()
