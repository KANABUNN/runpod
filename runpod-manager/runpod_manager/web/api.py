"""デモの画面から呼べる操作の一覧。

受け付けるのは決めた操作と決めた項目だけ。コマンドやファイルパスを渡す口はない。
"""

from collections.abc import Callable

from ..backend.base import FileContent, MonitorUnavailable, NotFound, SaveResult
from ..backend.simulated.backend import Fault
from ..core.catalog import SPECS
from ..core.forms import InvalidInput
from ..core.manager import CommandError, Outcome
from ..demo.runtime import DemoRuntime
from ..demo.tools import FAULT_LABELS, MAX_ADVANCE_SECONDS, PRESET_LABELS, SCENARIOS, DemoTools
from .appearance import Appearance
from .base import BaseApi
from .payload import (
    Payload,
    choice,
    file_ids,
    file_versions,
    flag,
    only,
    text,
    whole_number,
)


class Api(BaseApi):
    def __init__(self, runtime: DemoRuntime, appearance: Appearance | None = None) -> None:
        super().__init__(runtime, appearance)
        self.runtime: DemoRuntime = runtime
        self.tools = DemoTools(runtime)
        self._commands = {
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

    # --- 読み取り -----------------------------------------------------

    def meta(self) -> Payload:
        return {
            **super().meta(),
            "faults": [{"id": f.value, "label": label} for f, label in FAULT_LABELS.items()],
            "presets": [{"id": key, "label": label} for key, label in PRESET_LABELS.items()],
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

    def _state(self) -> Payload:
        backend = self.runtime.backend
        return {
            **super()._state(),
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

    def _ai_start(self, p: Payload) -> Outcome:
        only(p, "service", "confirm_stop", "wait")
        confirm = p.get("confirm_stop")
        if confirm is not None:
            confirm = choice(p, "confirm_stop", SPECS)
        return self.manager.start_ai(
            choice(p, "service", SPECS),
            confirm_stop=confirm,
            wait=flag(p, "wait") if "wait" in p else False,
        )

    def _ai_end(self, p: Payload) -> Outcome:
        only(p, "service")
        return self.manager.end_ai(choice(p, "service", SPECS))

    def _ai_recover(self, p: Payload) -> Outcome:
        only(p, "action")
        return self.manager.recover_ai(choice(p, "action", ("retry", "release")))

    def _reservation_cancel(self, p: Payload) -> Outcome:
        only(p)
        return self.manager.cancel_reservation()

    def _job_submit(self, p: Payload) -> Outcome:
        only(p, "service", "params", "request_id")
        return self.manager.submit_job(
            choice(p, "service", SPECS), p.get("params"), text(p, "request_id", 64)
        )

    def _job_cancel(self, p: Payload) -> Outcome:
        only(p, "job")
        return self.manager.cancel_job(text(p, "job", 64))

    def _pod_stop(self, p: Payload) -> Outcome:
        only(p, "instance", "acknowledged")
        self._same_instance(p)
        return self.manager.stop_pod(file_versions(p, "acknowledged"))

    def _pod_recheck(self, p: Payload) -> Outcome:
        only(p)
        return self.manager.recheck_pod()

    def _reconnect(self, p: Payload) -> Outcome:
        only(p)
        return self.manager.reconnect()

    def _file_register(self, p: Payload) -> Outcome:
        return self.manager.register_input(p)

    def _file_export(self, p: Payload) -> Outcome:
        only(p, "instance", "files")
        self._same_instance(p)
        return self.manager.begin_export(file_ids(p, "files"))

    def _file_saved(self, p: Payload) -> Outcome:
        """保存先に書き終えたことを、画面が確かめた。"""
        return self._file_result(p, SaveResult.WRITTEN)

    def _file_unconfirmed(self, p: Payload) -> Outcome:
        """ブラウザーのダウンロードに渡した。書き終えたかどうかは、画面からは分からない。"""
        return self._file_result(p, SaveResult.UNCONFIRMED)

    def _file_failed(self, p: Payload) -> Outcome:
        return self._file_result(p, SaveResult.FAILED)

    def _file_result(self, p: Payload, result: SaveResult) -> Outcome:
        only(p, "transfer")
        return self.manager.finish_export(text(p, "transfer", 64), result)

    def _file_evacuation(self, p: Payload) -> Outcome:
        """「保存不要」にするときは、画面に表示していた版も必ず受け取る。"""
        only(p, "instance", "file", "version", "needed")
        self._same_instance(p)
        needed = flag(p, "needed")
        version = None if needed else whole_number(p, "version")
        return self.manager.set_evacuation_needed(text(p, "file", 64), needed, version)

    def _idle_extend(self, p: Payload) -> Outcome:
        only(p)
        return self.manager.extend_idle()

    def _idle_cancel(self, p: Payload) -> Outcome:
        only(p)
        return self.manager.cancel_idle()

    def _settings(self, p: Payload) -> Outcome:
        return self.manager.update_settings(p)

    def _activity(self, p: Payload) -> Outcome:
        only(p)
        self.manager.note_activity()
        return Outcome("accepted", "")

    # --- 試験ツール（試作版だけ） ---------------------------------------

    def _demo_reset(self, p: Payload) -> Outcome:
        only(p)
        return self.tools.reset()

    def _demo_prepare(self, p: Payload) -> Outcome:
        only(p, "preset")
        return self.tools.prepare(choice(p, "preset", PRESET_LABELS))

    def _demo_scenario(self, p: Payload) -> Outcome:
        only(p, "scenario")
        return self.tools.prepare_scenario(choice(p, "scenario", SCENARIOS))

    def _demo_clock(self, p: Payload) -> Outcome:
        only(p, "auto")
        return self.tools.set_auto_clock(flag(p, "auto"))

    def _demo_advance(self, p: Payload) -> Outcome:
        only(p, "seconds")
        seconds = p.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            raise InvalidInput("進める時間の指定が正しくありません。")
        if not 1 <= seconds <= MAX_ADVANCE_SECONDS:
            raise InvalidInput("一度に進められるのは24時間までです。")
        return self.tools.advance(seconds)

    def _demo_advance_idle(self, p: Payload) -> Outcome:
        only(p, "to")
        return self.tools.advance_idle(choice(p, "to", ("notice", "stop")))

    def _demo_fault(self, p: Payload) -> Outcome:
        only(p, "fault", "armed")
        fault = Fault(choice(p, "fault", [f.value for f in Fault]))
        return self.tools.set_fault(fault, flag(p, "armed"))

    def _demo_disconnect(self, p: Payload) -> Outcome:
        only(p)
        return self.tools.disconnect()

    def _demo_hold(self, p: Payload) -> Outcome:
        only(p, "target", "held")
        return self.tools.set_hold(
            choice(p, "target", ("jobs", "transfers")), flag(p, "held")
        )

    def _demo_installed(self, p: Payload) -> Outcome:
        only(p, "service", "installed")
        return self.tools.set_installed(choice(p, "service", SPECS), flag(p, "installed"))

    def _demo_account_usage(self, p: Payload) -> Outcome:
        only(p, "known")
        return self.tools.set_account_usage(flag(p, "known"))

    def _demo_log(self, p: Payload) -> Outcome:
        only(p, "text")
        return self.tools.write_log(text(p, "text", 4000))
