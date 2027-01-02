"""どのモードの画面にも共通する、読み取りと操作の受け付け方。

受け付けるのは決めた操作と決めた項目だけ。コマンドやファイルパスを渡す口はない。
"""

import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Protocol

from .. import __version__
from ..backend.base import FileContent, MonitorUnavailable
from ..core.forms import InvalidInput
from ..core.manager import CommandError, Manager, Outcome
from ..core.view import log_entry, snapshot, static_info
from ..modes import Mode
from .appearance import THEMES, Appearance
from .payload import Payload, choice, only, text


class Runtime(Protocol):
    """接続先と管理ロジックを組み合わせて動かすもの。デモ用と実モデル用がある。"""

    mode: Mode
    # 画面からの要求と定期処理が同時に触らないようにする
    lock: Any
    # 最初の状態に戻した回数
    epoch: int
    manager: Manager

    def sync(self) -> None: ...
    def close(self) -> None: ...


@contextmanager
def explained() -> Iterator[None]:
    """入力の誤りを、直す欄の付いた説明にする。"""
    try:
        yield
    except InvalidInput as exc:
        raise CommandError("INVALID_INPUT", str(exc), status=400, field=exc.field) from None


class BaseApi:
    # 前の起動で開いたままの画面から届いた操作を、断る理由
    RESTARTED = "管理画面が最初の状態に戻ったため"

    def __init__(self, runtime: Runtime, appearance: Appearance | None = None) -> None:
        self.runtime = runtime
        self.appearance = appearance or Appearance()
        # サーバーが再起動したことを見分けるための番号
        self._started = secrets.token_hex(4)
        self._sequence = 0
        self._commands: dict[str, Callable[[Payload], Outcome]] = {}

    @property
    def manager(self) -> Manager:
        return self.runtime.manager

    @property
    def instance(self) -> str:
        """この起動の識別番号。サーバーを再起動したときと、デモを初期化したときに変わる。"""
        return f"{self._started}-{self.runtime.epoch}"

    @property
    def command_names(self) -> frozenset[str]:
        return frozenset(self._commands)

    # --- 読み取り -----------------------------------------------------

    def meta(self) -> Payload:
        return {"version": __version__, "mode": self.runtime.mode.value, **static_info()}

    def state(self) -> Payload:
        with self.runtime.lock:
            self.runtime.sync()
            return self._state()

    def logs(self) -> Payload:
        with self.runtime.lock:
            self.runtime.sync()
            return {
                "log_id": self.manager.journal.last_id,
                "entries": [log_entry(entry) for entry in self.manager.journal.entries()],
            }

    def page(self, data: bytes) -> bytes:
        """最初のページを、この起動に合わせて返す。"""
        return self.appearance.paint(data)

    def file(self, file_id: str) -> FileContent:
        raise CommandError("NOT_FOUND", "この画面では、ファイルを扱いません。", status=404)

    def export(self, transfer_id: str) -> FileContent:
        raise CommandError("NOT_FOUND", "この画面では、ファイルを扱いません。", status=404)

    def attach(self, about: Payload, size: int, read: Callable[[int], bytes]) -> Payload:
        raise CommandError("NOT_FOUND", "この画面では、画像を受け取りません。", status=404)

    def _lost(self, exc: MonitorUnavailable) -> CommandError:
        """操作の途中で接続が切れた。できたとも、できなかったとも言わない。"""
        self.manager.lose_monitor(exc.raw)
        return CommandError(
            "MONITOR_LOST",
            "操作の途中で監視が切れ、結果を確認できません。再接続してから、いまの状態を確かめてください。",
        )

    def _state(self) -> Payload:
        self._sequence += 1
        return {
            "instance": self.instance,
            "sequence": self._sequence,
            "mode": self.runtime.mode.value,
            "appearance": self.appearance.view(),
            **snapshot(self.manager),
        }

    # --- 操作 ---------------------------------------------------------

    def command(self, name: str, payload: Any) -> Payload:
        """操作を1つ実行し、結果と最新の状態を返す。"""
        if name not in self._commands:
            raise CommandError("NOT_FOUND", "対応していない操作です。", status=404)
        if not isinstance(payload, dict):
            raise CommandError("BAD_REQUEST", "送信内容の形式が正しくありません。", status=400)
        with self._working():
            return self._answer(self._perform(name, payload))

    def _perform(self, name: str, payload: Payload) -> Outcome:
        return self._commands[name](payload)

    @contextmanager
    def _working(self) -> Iterator[None]:
        """状態に触る間は、ほかの要求を待たせる。断る理由は、画面に出せる形にそろえる。"""
        with self.runtime.lock, explained():
            self.runtime.sync()
            try:
                yield
            except MonitorUnavailable as exc:
                raise self._lost(exc) from None

    def _answer(self, outcome: Outcome) -> Payload:
        """結果と、受け付けた操作の最初の段階までを反映した状態。"""
        self.manager.tick()
        return {
            "status": outcome.status,
            "message": outcome.message,
            "data": outcome.data,
            "state": self._state(),
        }

    def _same_instance(self, p: Payload) -> None:
        """初期化や再起動の前に表示した画面で選んだことを、いまの状態に当てはめない。

        ファイルや処理の番号は1から振り直されるので、番号だけでは、前のものと見分けられない。
        """
        if "instance" not in p:  # 前の版の画面は、この項目を送らない
            raise InvalidInput(
                "instance の指定がありません。前の版で開いたままの画面なら、"
                "再読み込み（F5）してから、もう一度操作してください。"
            )
        if text(p, "instance", 64) != self.instance:
            raise CommandError(
                "RESET",
                f"{self.RESTARTED}、この操作は行いませんでした。"
                "いまの内容を確認して、必要ならもう一度操作してください。",
            )

    def _appearance(self, p: Payload) -> Outcome:
        """画面の配色。見た目だけの設定なので、アイドル停止の判定では操作に数えない。"""
        only(p, "theme")
        self.appearance.choose(choice(p, "theme", THEMES))
        if self.appearance.saved:
            return Outcome("accepted", "配色を変更しました。")
        return Outcome("accepted", "配色を変更しました。保存できないため、次回の起動には引き継げません。")
