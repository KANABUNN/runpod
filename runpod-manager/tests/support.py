"""テスト共通の部品。

画面と同じAPIを通して操作する。実時間は進めず、時計を手で進めるため、
何度実行しても同じ結果になる。
"""

from datetime import datetime, timedelta, timezone
from typing import Any

from runpod_manager.core.manager import CommandError
from runpod_manager.demo.runtime import DemoRuntime
from runpod_manager.web.api import Api

START = datetime(2026, 1, 5, 9, 0, tzinfo=timezone(timedelta(hours=9)))
MINUTE = 60

JOBS: dict[str, dict[str, Any]] = {
    "chat": {"message": "こんにちは", "images": []},
    "tts": {"text": "おはようございます。", "voice": "female_calm", "style": "normal"},
    "image": {"mode": "new", "prompt": "夕焼けの海", "size": "square"},
    "music": {"description": "明るい曲", "lyrics": ""},
    "score": {"source": {"name": "録音 その1.wav", "size": 1234}},
}


# --- 画面が送る要求 -----------------------------------------------------
# `seen` は、その画面が表示していた状態。古い画面から送る試験では、前に読み取った状態を渡す


def stop_request(seen: dict[str, Any]) -> dict[str, Any]:
    """停止の確認画面が送るもの。一覧に出ていた、未保存のファイルすべてのIDと版。"""
    files = [f for f in seen["files"] if f["id"] in seen["unsaved"]]
    return {
        "instance": seen["instance"],
        "acknowledged": [{"id": f["id"], "version": f["version"]} for f in files],
    }


def evacuation_request(seen: dict[str, Any], file_id: str, *, needed: bool) -> dict[str, Any]:
    """「保存不要にする」（needed=False）か「未保存に戻す」が送るもの。"""
    request = {"instance": seen["instance"], "file": file_id, "needed": needed}
    if needed:
        return request
    [version] = [f["version"] for f in seen["files"] if f["id"] == file_id]
    return {**request, "version": version}


def export_request(seen: dict[str, Any], *files: str) -> dict[str, Any]:
    """「手元に保存」が送るもの。"""
    return {"instance": seen["instance"], "files": list(files)}


class Demo:
    def __init__(self) -> None:
        self.runtime = DemoRuntime(real_time=lambda: 0.0, wall_now=lambda: START)
        self.api = Api(self.runtime)
        self._requests = 0

    # --- 操作 ---------------------------------------------------------

    def run(self, command: str, /, **payload: Any) -> dict[str, Any]:
        return self.api.command(command, payload)

    def refused(self, command: str, /, **payload: Any) -> CommandError:
        """受け付けられないはずの操作を行い、その理由を返す。"""
        try:
            self.api.command(command, payload)
        except CommandError as error:
            return error
        raise AssertionError(f"{command} が受け付けられました：{payload}")

    def wait(self, seconds: float) -> None:
        self.runtime.advance(seconds)

    def start(self, service: str) -> None:
        self.run("ai/start", service=service)
        self.wait(10)
        assert self.service(service)["state"] == "ready", self.states

    def submit(self, service: str, **params: Any) -> str:
        self._requests += 1
        result = self.run(
            "jobs/submit",
            service=service,
            params=params or JOBS[service],
            request_id=f"request-{self._requests}",
        )
        return result["data"]["job"]

    def export(self, *files: str) -> str:
        """転送を始め、その番号を返す。"""
        return self.run("files/export", **export_request(self.state, *files))["data"]["transfer"]

    def receive(self, *files: str) -> tuple[str, bytes]:
        """画面と同じように転送を始め、中身を受け取るところまで進める。"""
        transfer = self.export(*files)
        self.wait(2)
        return transfer, self.api.export(transfer).data

    def save(self, *files: str) -> None:
        """受け取って、書き終えたことを知らせる。"""
        transfer, _ = self.receive(*files)
        self.run("files/saved", transfer=transfer)

    def stop_pod(self) -> None:
        """いまの未保存の一覧を確認したうえで、停止する。"""
        self.run("pod/stop", **stop_request(self.state))

    def idle_rules(self, *, enabled: bool = True, idle: int = 15, notice: int = 2) -> None:
        self.run(
            "settings",
            rate="0.60",
            idle_enabled=enabled,
            idle_minutes=idle,
            notice_minutes=notice,
            extend_minutes=30,
        )

    # --- 読み取り -----------------------------------------------------

    @property
    def state(self) -> dict[str, Any]:
        return self.api.state()

    @property
    def instance(self) -> str:
        return self.state["instance"]

    @property
    def cost(self) -> str:
        return self.state["billing"]["display"]

    def service(self, service: str) -> dict[str, Any]:
        return next(s for s in self.state["services"] if s["id"] == service)

    @property
    def states(self) -> dict[str, str]:
        return {s["id"]: s["state"] for s in self.state["services"]}

    @property
    def running(self) -> list[str]:
        """動いているAIのプロセス。画面の表示ではなく、模擬Pod側の事実を見る。"""
        services = self.runtime.backend._services.values()
        return [s.spec.id for s in services if s.process_running]

    def starts(self, service: str) -> int:
        return self.runtime.backend.start_count(service)

    @property
    def logs(self) -> list[dict[str, Any]]:
        return self.api.logs()["entries"]

    def files(self, **conditions: Any) -> list[dict[str, Any]]:
        return [
            f
            for f in self.state["files"]
            if all(f[key] == value for key, value in conditions.items())
        ]
