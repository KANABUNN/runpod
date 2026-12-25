"""試験ツールの操作。画面の「試験ツール」と自動テストから使う。"""

from collections.abc import Callable

from ..backend.base import SaveResult
from ..backend.simulated.backend import Fault
from ..core.catalog import ai_name
from ..core.idle import IdlePhase
from ..core.journal import LogResult
from ..core.manager import CommandError, Outcome
from .runtime import DemoRuntime

MAX_ADVANCE_SECONDS = 24 * 3600

FAULT_LABELS = {
    Fault.VRAM_RELEASE: "次のAI終了で、VRAMの解放に失敗",
    Fault.START_CRASH: "次のAI起動で、途中で異常終了",
    Fault.START_TIMEOUT: "次のAI起動で、応答なし（タイムアウト）",
    Fault.JOB: "次の処理が途中で失敗",
    Fault.POD_STOP: "次のPod停止で、停止を確認できない",
}

PRESET_LABELS = {
    "initial": "初期状態（AIは未起動）",
    "chat_ready": "会話AIを利用可能",
    "image_busy": "画像を処理中（完了させない）",
    "reserved": "切替を予約中",
    "unsaved": "未保存の成果物あり",
    "unconfirmed": "保存未確認の成果物あり",
    "not_installed": "未導入のAIあり",
    "vram_error": "VRAM解放の失敗",
    "start_error": "起動の失敗",
    "monitor_lost": "監視の切断",
    "idle_notice": "停止の予告中",
    "pod_unconfirmed": "Pod停止を確認できない",
    "pod_stopped": "Pod停止済み",
}

# 「試験手順」に並べる合格条件の番号
SCENARIOS = tuple(f"T{number:02d}" for number in range(1, 16))

_IMAGE_REQUEST = {"mode": "new", "prompt": "湖のほとりの山並み、夕暮れ", "size": "landscape"}


class DemoTools:
    def __init__(self, runtime: DemoRuntime) -> None:
        self.runtime = runtime
        self._presets: dict[str, Callable[[], None]] = {
            "initial": lambda: None,
            "chat_ready": lambda: self._start("chat"),
            "image_busy": self._image_busy,
            "reserved": self._reserved,
            "unsaved": self._unsaved,
            "unconfirmed": self._unconfirmed,
            "not_installed": self._not_installed,
            "vram_error": self._vram_error,
            "start_error": self._start_error,
            "monitor_lost": self._monitor_lost,
            "idle_notice": self._idle_notice,
            "pod_unconfirmed": self._pod_unconfirmed,
            "pod_stopped": self._pod_stopped,
        }
        # 手順を始める前の状態。ここにないものは、初期化しただけの状態から始める
        self._scenarios: dict[str, Callable[[], None]] = {
            "T03": self._scenario_image_ready_held,
            "T04": lambda: self._start("chat"),
            "T05": self._scenario_billing,
            "T06": self._scenario_idle,
            "T08": lambda: self._start("chat"),
            "T11": self._scenario_image_ready_held,
            "T12": lambda: self._start("tts"),
            "T14": self._unsaved,
            "T15": self._idle_notice,
        }

    # --- 時計 ---------------------------------------------------------

    def set_auto_clock(self, auto: bool) -> Outcome:
        self.runtime.auto_clock = auto
        return Outcome(
            "accepted",
            "料金とアイドル時間を自動で進めます。"
            if auto
            else "料金とアイドル時間は、ボタンを押したときだけ進みます。",
        )

    def advance(self, seconds: int) -> Outcome:
        self.runtime.advance(seconds)
        minutes, rest = divmod(seconds, 60)
        text = f"{minutes}分" if not rest else f"{minutes}分{rest}秒"
        return Outcome("accepted", f"時計を{text}進めました。")

    def advance_idle(self, point: str) -> Outcome:
        """アイドルの期限、または予告の終わりまで進める。"""
        manager = self.runtime.manager
        status = manager.idle_status()
        if status.phase in (IdlePhase.DISABLED, IdlePhase.INACTIVE):
            raise CommandError(
                "IDLE_OFF", "アイドル停止が動いていません。設定で有効にし、Podが稼働中か確認してください。"
            )
        if point == "stop":
            if status.phase is not IdlePhase.NOTICE or status.seconds_to_stop is None:
                raise CommandError("NO_NOTICE", "停止の予告は出ていません。")
            self.runtime.advance(status.seconds_to_stop)
            return Outcome("accepted", "予告の終わりまで時計を進めました。")
        if status.phase is IdlePhase.NOTICE:
            raise CommandError("IN_NOTICE", "すでに停止の予告が出ています。")
        remaining = manager.idle.next_in(
            self.runtime.clock.session_now(),
            manager.settings.idle,
            manager.idle_holds(),
            True,
        )
        if remaining is None:
            raise CommandError("OVERDUE", "すでに期限を過ぎ、停止を保留しています。")
        self.runtime.advance(remaining)
        return Outcome("accepted", "アイドルの期限まで時計を進めました。")

    # --- 障害と条件 ---------------------------------------------------

    def set_fault(self, fault: Fault, armed: bool) -> Outcome:
        (self.runtime.backend.armed.add if armed else self.runtime.backend.armed.discard)(fault)
        # 起動の失敗は、どちらか一方だけにする
        pair = {Fault.START_CRASH, Fault.START_TIMEOUT}
        if armed and fault in pair:
            self.runtime.backend.armed.difference_update(pair - {fault})
        label = FAULT_LABELS[fault]
        return Outcome("accepted", f"「{label}」を{'仕込みました' if armed else '解除しました'}。")

    def disconnect(self) -> Outcome:
        self.runtime.backend.connected = False
        self.runtime.manager.tick()
        return Outcome("accepted", "監視を切断しました。")

    def set_hold(self, target: str, held: bool) -> Outcome:
        if target == "jobs":
            self.runtime.backend.hold_jobs = held
            name = "処理"
        else:
            self.runtime.backend.hold_transfers = held
            name = "転送"
        text = "完了させないようにしました" if held else "完了できるようにしました"
        return Outcome("accepted", f"{name}を{text}。")

    def set_installed(self, service_id: str, installed: bool) -> Outcome:
        if not installed and self.runtime.backend.is_running(service_id):
            raise CommandError("RUNNING", "起動中のAIは未導入にできません。先に終了してください。")
        self.runtime.backend.set_installed(service_id, installed)
        self.runtime.manager.tick()
        state = "導入済み" if installed else "未導入"
        return Outcome("accepted", f"「{ai_name(service_id)}」を{state}にしました。")

    def set_account_usage(self, known: bool) -> Outcome:
        self.runtime.backend.account_usage_known = known
        self.runtime.manager.tick()
        return Outcome("accepted", "アカウント全体の使用量の表示を切り替えました。")

    def write_log(self, text: str) -> Outcome:
        """伏せ字の確認用。入力した文字列を、そのままログへ書こうとする。"""
        entry = self.runtime.manager.journal.add(
            "試験ツール",
            "伏せ字の試験",
            LogResult.INFO,
            f"試験用の文字列を記録しました。伏せた箇所は下の原文で確認できます（{len(text)}文字）。",
            raw=text,
        )
        return Outcome(
            "accepted", f"ログに書き込みました。伏せた箇所：{entry.masked}か所", {"log": entry.id}
        )

    # --- 状態の準備 ---------------------------------------------------

    def reset(self) -> Outcome:
        self.runtime.reset()
        return Outcome("accepted", "デモを最初の状態に戻しました。")

    def prepare(self, preset: str) -> Outcome:
        self.runtime.reset()
        self._presets[preset]()
        return Outcome("accepted", f"「{PRESET_LABELS[preset]}」の状態にしました。")

    def prepare_scenario(self, scenario: str) -> Outcome:
        self.runtime.reset()
        self._scenarios.get(scenario, lambda: None)()
        return Outcome("accepted", f"{scenario} の準備ができました。")

    def _start(self, service_id: str) -> None:
        self.runtime.manager.start_ai(service_id)
        self.runtime.advance_operations(12)

    def _submit_image(self) -> None:
        self.runtime.manager.submit_job("image", _IMAGE_REQUEST, "preset-image")
        self.runtime.advance_operations(4)

    def _enable_idle(self) -> None:
        self.runtime.auto_clock = False
        self.runtime.manager.update_settings(
            {
                "rate": str(self.runtime.manager.settings.rate),
                "idle_enabled": True,
                "idle_minutes": 15,
                "notice_minutes": 2,
                "extend_minutes": 30,
            }
        )

    def _image_busy(self) -> None:
        self._start("image")
        self.runtime.backend.hold_jobs = True
        self._submit_image()

    def _reserved(self) -> None:
        self._image_busy()
        self.runtime.manager.start_ai("tts", confirm_stop="image", wait=True)

    def _unsaved(self) -> None:
        self._start("image")
        self._submit_image()
        self.runtime.advance_operations(20)

    def _unconfirmed(self) -> None:
        """保存先への書き込みを確かめられないブラウザーで、1件を保存した後の状態。"""
        self._unsaved()
        manager = self.runtime.manager
        files = [f.id for f in manager.unsaved_files()]
        transfer = manager.begin_export(files).data["transfer"]
        self.runtime.advance_operations(2)
        self.runtime.backend.read_export(transfer)
        manager.tick()
        manager.finish_export(transfer, SaveResult.UNCONFIRMED)

    def _not_installed(self) -> None:
        for service_id in ("music", "score"):
            self.runtime.backend.set_installed(service_id, False)

    def _vram_error(self) -> None:
        self._start("chat")
        self.runtime.backend.armed.add(Fault.VRAM_RELEASE)
        self.runtime.manager.start_ai("image", confirm_stop="chat")
        self.runtime.advance_operations(12)

    def _start_error(self) -> None:
        self.runtime.backend.armed.add(Fault.START_CRASH)
        self._start("chat")

    def _monitor_lost(self) -> None:
        self._start("chat")
        self.disconnect()

    def _idle_notice(self) -> None:
        self._enable_idle()
        self._start("chat")
        self.advance_idle("notice")

    def _pod_unconfirmed(self) -> None:
        self.runtime.advance(30 * 60)
        self.runtime.backend.armed.add(Fault.POD_STOP)
        self.runtime.manager.stop_pod([])
        self.runtime.advance_operations(20)

    def _pod_stopped(self) -> None:
        self.runtime.advance(30 * 60)
        self.runtime.manager.stop_pod([])
        self.runtime.advance_operations(10)

    def _scenario_image_ready_held(self) -> None:
        self._start("image")
        self.runtime.backend.hold_jobs = True

    def _scenario_billing(self) -> None:
        self.runtime.auto_clock = False
        self._start("chat")

    def _scenario_idle(self) -> None:
        self._enable_idle()
        self._start("image")
        self.runtime.backend.hold_jobs = True
