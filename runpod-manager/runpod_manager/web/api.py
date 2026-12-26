"""画面から呼べる操作の一覧。

受け付けるのは決めた操作と決めた項目だけ。コマンドやファイルパスを渡す口はない。
"""

import secrets
from collections.abc import Callable
from typing import Any

from .. import __version__
from ..backend.base import FileContent, MonitorUnavailable, NotFound, SaveResult
from ..backend.simulated.backend import Fault
from ..core.catalog import SPECS
from ..core.forms import InvalidInput
from ..core.manager import CommandError, Manager, Outcome
from ..core.view import log_entry, snapshot, static_info
from ..demo.runtime import DemoRuntime
from ..demo.tools import FAULT_LABELS, MAX_ADVANCE_SECONDS, PRESET_LABELS, SCENARIOS, DemoTools
from .appearance import THEMES, Appearance

Payload = dict[str, Any]


class Api:
    def __init__(self, runtime: DemoRuntime, appearance: Appearance | None = None) -> None:
        self.runtime = runtime
        self.appearance = appearance or Appearance()
        self.tools = DemoTools(runtime)
        # サーバーが再起動したことを見分けるための番号
        self._started = secrets.token_hex(4)
        self._sequence = 0
        self._commands: dict[str, Callable[[Payload], Outcome]] = {
            "ai/start": self._ai_start,
            "ai/end": self._ai_end,
            "ai/recover": self._ai_recover,
            "reservation/cancel": self._reservation_cancel,
            "jobs/submit": self._job_submit,
            "jobs/cancel": self._job_cancel,
            "pod/stop": self._pod_stop,
            "pod/recheck": self._pod_recheck,
            "monitor/reconnect": self._reconnect,
            "files/register": self._file_register,
            "files/export": self._file_export,
            "files/saved": self._file_saved,
            "files/unconfirmed": self._file_unconfirmed,
            "files/failed": self._file_failed,
            "files/evacuation": self._file_evacuation,
            "idle/extend": self._idle_extend,
            "idle/cancel": self._idle_cancel,
            "settings": self._settings,
            "appearance": self._appearance,
            "activity": self._activity,
            "demo/reset": self._demo_reset,
            "demo/prepare": self._demo_prepare,
            "demo/scenario": self._demo_scenario,
            "demo/clock": self._demo_clock,
            "demo/advance": self._demo_advance,
            "demo/advance-idle": self._demo_advance_idle,
            "demo/fault": self._demo_fault,
            "demo/disconnect": self._demo_disconnect,
            "demo/hold": self._demo_hold,
            "demo/installed": self._demo_installed,
            "demo/account-usage": self._demo_account_usage,
            "demo/log": self._demo_log,
        }

    @property
    def manager(self) -> Manager:
        return self.runtime.manager

    @property
    def instance(self) -> str:
        """いまのデモの識別番号。サーバーを再起動したときと、デモを初期化したときに変わる。"""
        return f"{self._started}-{self.runtime.epoch}"

    @property
    def command_names(self) -> frozenset[str]:
        return frozenset(self._commands)

    # --- 読み取り -----------------------------------------------------

    def meta(self) -> Payload:
        return {
            "version": __version__,
            **static_info(),
            "faults": [{"id": f.value, "label": label} for f, label in FAULT_LABELS.items()],
            "presets": [{"id": key, "label": label} for key, label in PRESET_LABELS.items()],
        }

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

    def file(self, file_id: str) -> FileContent:
        with self.runtime.lock:
            self.runtime.sync()
            return self._readable(self.runtime.backend.read_file, file_id)

    def export(self, transfer_id: str) -> FileContent:
        with self.runtime.lock:
            self.runtime.sync()
            return self._readable(self.runtime.backend.read_export, transfer_id)

    def _readable(self, read: Callable[[str], FileContent], key: str) -> FileContent:
        if self.manager.monitor_failure is not None:
            raise CommandError("MONITOR_LOST", "監視が切れているため、ファイルを読み取れません。")
        try:
            return read(key)
        except NotFound:
            raise CommandError("NOT_FOUND", "ファイルが見つかりません。", status=404) from None
        except MonitorUnavailable as exc:
            raise self._lost(exc) from None

    def _lost(self, exc: MonitorUnavailable) -> CommandError:
        """操作の途中で接続が切れた。できたとも、できなかったとも言わない。"""
        self.manager.lose_monitor(exc.raw)
        return CommandError(
            "MONITOR_LOST",
            "操作の途中で監視が切れ、結果を確認できません。再接続してから、いまの状態を確かめてください。",
        )

    def _state(self) -> Payload:
        self._sequence += 1
        backend = self.runtime.backend
        return {
            "instance": self.instance,
            "sequence": self._sequence,
            "appearance": self.appearance.view(),
            **snapshot(self.manager),
            "demo": {
                "auto_clock": self.runtime.auto_clock,
                "armed": sorted(fault.value for fault in backend.armed),
                "connected": backend.connected,
                "hold_jobs": backend.hold_jobs,
                "hold_transfers": backend.hold_transfers,
                "account_usage_known": backend.account_usage_known,
            },
        }

    # --- 操作 ---------------------------------------------------------

    def command(self, name: str, payload: Any) -> Payload:
        """操作を1つ実行し、結果と最新の状態を返す。"""
        if name not in self._commands:
            raise CommandError("NOT_FOUND", "対応していない操作です。", status=404)
        if not isinstance(payload, dict):
            raise CommandError("BAD_REQUEST", "送信内容の形式が正しくありません。", status=400)
        with self.runtime.lock:
            self.runtime.sync()
            try:
                outcome = self._commands[name](payload)
            except InvalidInput as exc:
                raise CommandError(
                    "INVALID_INPUT", str(exc), status=400, field=exc.field
                ) from None
            except MonitorUnavailable as exc:
                raise self._lost(exc) from None
            # 受け付けた操作の最初の段階までを反映してから返す
            self.manager.tick()
            return {
                "status": outcome.status,
                "message": outcome.message,
                "data": outcome.data,
                "state": self._state(),
            }

    def _same_instance(self, p: Payload) -> None:
        """初期化や再起動の前に表示した画面で選んだことを、いまのデモに当てはめない。

        ファイルの番号と版は1から振り直されるので、IDと版だけでは、前のデモのものと見分けられない。
        """
        if "instance" not in p:  # 前の版の画面は、この項目を送らない
            raise InvalidInput(
                "instance の指定がありません。前の版で開いたままの画面なら、"
                "再読み込み（F5）してから、もう一度操作してください。"
            )
        if _text(p, "instance", 64) != self.instance:
            raise CommandError(
                "RESET",
                "管理画面が最初の状態に戻ったため、この操作は行いませんでした。"
                "いまの内容を確認して、必要ならもう一度操作してください。",
            )

    def _ai_start(self, p: Payload) -> Outcome:
        _only(p, "service", "confirm_stop", "wait")
        confirm = p.get("confirm_stop")
        if confirm is not None:
            confirm = _choice(p, "confirm_stop", SPECS)
        return self.manager.start_ai(
            _choice(p, "service", SPECS),
            confirm_stop=confirm,
            wait=_flag(p, "wait") if "wait" in p else False,
        )

    def _ai_end(self, p: Payload) -> Outcome:
        _only(p, "service")
        return self.manager.end_ai(_choice(p, "service", SPECS))

    def _ai_recover(self, p: Payload) -> Outcome:
        _only(p, "action")
        return self.manager.recover_ai(_choice(p, "action", ("retry", "release")))

    def _reservation_cancel(self, p: Payload) -> Outcome:
        _only(p)
        return self.manager.cancel_reservation()

    def _job_submit(self, p: Payload) -> Outcome:
        _only(p, "service", "params", "request_id")
        return self.manager.submit_job(
            _choice(p, "service", SPECS), p.get("params"), _text(p, "request_id", 64)
        )

    def _job_cancel(self, p: Payload) -> Outcome:
        _only(p, "job")
        return self.manager.cancel_job(_text(p, "job", 64))

    def _pod_stop(self, p: Payload) -> Outcome:
        _only(p, "instance", "acknowledged")
        self._same_instance(p)
        return self.manager.stop_pod(_versions(p, "acknowledged"))

    def _pod_recheck(self, p: Payload) -> Outcome:
        _only(p)
        return self.manager.recheck_pod()

    def _reconnect(self, p: Payload) -> Outcome:
        _only(p)
        return self.manager.reconnect()

    def _file_register(self, p: Payload) -> Outcome:
        return self.manager.register_input(p)

    def _file_export(self, p: Payload) -> Outcome:
        _only(p, "instance", "files")
        self._same_instance(p)
        return self.manager.begin_export(_ids(p, "files"))

    def _file_saved(self, p: Payload) -> Outcome:
        """保存先に書き終えたことを、画面が確かめた。"""
        return self._file_result(p, SaveResult.WRITTEN)

    def _file_unconfirmed(self, p: Payload) -> Outcome:
        """ブラウザーのダウンロードに渡した。書き終えたかどうかは、画面からは分からない。"""
        return self._file_result(p, SaveResult.UNCONFIRMED)

    def _file_failed(self, p: Payload) -> Outcome:
        return self._file_result(p, SaveResult.FAILED)

    def _file_result(self, p: Payload, result: SaveResult) -> Outcome:
        _only(p, "transfer")
        return self.manager.finish_export(_text(p, "transfer", 64), result)

    def _file_evacuation(self, p: Payload) -> Outcome:
        """「保存不要」にするときは、画面に表示していた版も必ず受け取る。"""
        _only(p, "instance", "file", "version", "needed")
        self._same_instance(p)
        needed = _flag(p, "needed")
        version = None if needed else _version(p, "version")
        return self.manager.set_evacuation_needed(_text(p, "file", 64), needed, version)

    def _idle_extend(self, p: Payload) -> Outcome:
        _only(p)
        return self.manager.extend_idle()

    def _idle_cancel(self, p: Payload) -> Outcome:
        _only(p)
        return self.manager.cancel_idle()

    def _settings(self, p: Payload) -> Outcome:
        return self.manager.update_settings(p)

    def _appearance(self, p: Payload) -> Outcome:
        """画面の配色。見た目だけの設定なので、アイドル停止の判定では操作に数えない。"""
        _only(p, "theme")
        self.appearance.choose(_choice(p, "theme", THEMES))
        if self.appearance.saved:
            return Outcome("accepted", "配色を変更しました。")
        return Outcome("accepted", "配色を変更しました。保存できないため、次回の起動には引き継げません。")

    def _activity(self, p: Payload) -> Outcome:
        _only(p)
        self.manager.note_activity()
        return Outcome("accepted", "")

    # --- 試験ツール（試作版だけ） ---------------------------------------

    def _demo_reset(self, p: Payload) -> Outcome:
        _only(p)
        return self.tools.reset()

    def _demo_prepare(self, p: Payload) -> Outcome:
        _only(p, "preset")
        return self.tools.prepare(_choice(p, "preset", PRESET_LABELS))

    def _demo_scenario(self, p: Payload) -> Outcome:
        _only(p, "scenario")
        return self.tools.prepare_scenario(_choice(p, "scenario", SCENARIOS))

    def _demo_clock(self, p: Payload) -> Outcome:
        _only(p, "auto")
        return self.tools.set_auto_clock(_flag(p, "auto"))

    def _demo_advance(self, p: Payload) -> Outcome:
        _only(p, "seconds")
        seconds = p.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise InvalidInput("進める時間の指定が正しくありません。")
        if not 1 <= seconds <= MAX_ADVANCE_SECONDS:
            raise InvalidInput("一度に進められるのは24時間までです。")
        return self.tools.advance(seconds)

    def _demo_advance_idle(self, p: Payload) -> Outcome:
        _only(p, "to")
        return self.tools.advance_idle(_choice(p, "to", ("notice", "stop")))

    def _demo_fault(self, p: Payload) -> Outcome:
        _only(p, "fault", "armed")
        fault = Fault(_choice(p, "fault", [f.value for f in Fault]))
        return self.tools.set_fault(fault, _flag(p, "armed"))

    def _demo_disconnect(self, p: Payload) -> Outcome:
        _only(p)
        return self.tools.disconnect()

    def _demo_hold(self, p: Payload) -> Outcome:
        _only(p, "target", "held")
        return self.tools.set_hold(
            _choice(p, "target", ("jobs", "transfers")), _flag(p, "held")
        )

    def _demo_installed(self, p: Payload) -> Outcome:
        _only(p, "service", "installed")
        return self.tools.set_installed(_choice(p, "service", SPECS), _flag(p, "installed"))

    def _demo_account_usage(self, p: Payload) -> Outcome:
        _only(p, "known")
        return self.tools.set_account_usage(_flag(p, "known"))

    def _demo_log(self, p: Payload) -> Outcome:
        _only(p, "text")
        return self.tools.write_log(_text(p, "text", 4000))


# --- 送信内容の検査 ----------------------------------------------------


def _only(payload: Payload, *allowed: str) -> None:
    if set(payload) - set(allowed):
        raise InvalidInput("対応していない項目が含まれています。")


def _choice(payload: Payload, key: str, choices: Any) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or value not in choices:
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def _flag(payload: Payload, key: str) -> bool:
    value = payload.get(key)
    if not isinstance(value, bool):
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def _text(payload: Payload, key: str, limit: int) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value or len(value) > limit:
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def _version(payload: Payload, key: str) -> int:
    value = payload.get(key)
    if type(value) is not int:  # True と False も、数として扱わない
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value


def _versions(payload: Payload, key: str) -> list[tuple[str, int]]:
    """ファイルのIDと版の組の一覧。"""
    value = payload.get(key)
    if (
        not isinstance(value, list)
        or len(value) > 500
        or not all(isinstance(item, dict) and set(item) == {"id", "version"} for item in value)
        or not all(isinstance(item["id"], str) and len(item["id"]) <= 64 for item in value)
        or not all(type(item["version"]) is int for item in value)
    ):
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return [(item["id"], item["version"]) for item in value]


def _ids(payload: Payload, key: str) -> list[str]:
    value = payload.get(key)
    if (
        not isinstance(value, list)
        or len(value) > 500
        or not all(isinstance(item, str) and len(item) <= 64 for item in value)
    ):
        raise InvalidInput(f"{key} の指定が正しくありません。")
    return value
