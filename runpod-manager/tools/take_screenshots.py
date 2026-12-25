"""READMEと報告書に載せる画面写真を撮り直す。

    python -m tools.take_screenshots

手元のChromeで管理画面を開き、docs/screenshots/ へ上書きする。
映るのはすべて架空のデータで、実機には接続しない。
"""

import json
import shutil
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import runpod_manager
from tests.e2e.cdp import Chrome
from tests.e2e.screen import AppServer, Screen

FOLDER = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
SAMPLES = Path(runpod_manager.__file__).parent / "demo_data" / "images"
HALF_HOUR = 30 * 60


class Camera(Screen):
    size = (1366, 768)

    def command(self, name: str, **payload: object) -> None:
        """試験ツールと同じ操作を送る。"""
        body = json.dumps(json.dumps(payload))
        done = self.page.evaluate(
            f"fetch('api/demo/{name}', {{ method: 'POST', body: {body},"
            " headers: { 'Content-Type': 'application/json' } }).then((response) => response.ok)"
        )
        assert done, name

    def ready(self, preset: str, route: str = "", *, seconds: int = HALF_HOUR) -> None:
        """決まった状態にして開き直す。"""
        self.command("prepare", preset=preset)
        if seconds:
            self.command("advance", seconds=seconds)
        self.open(route)
        self.reload()

    def shoot(self, name: str, *, whole: bool = False) -> None:
        """`whole` は、画面の縦幅を内容に合わせて全体を写す。"""
        width, height = self.size
        self.page.evaluate("document.fonts.ready.then(() => true)")
        if whole:
            self.page.evaluate("window.scrollTo(0, 0)")
            # 会話欄のように、画面の縦幅に合わせて伸びる部分があるため、収まるまで合わせ直す
            shown = height
            while (needed := self.page.evaluate("document.documentElement.scrollHeight")) > shown:
                shown = needed
                self.view(width, shown)
        self.page.screenshot(FOLDER / f"{name}.png")
        if whole:
            self.view(width, height)
        assert not self.problems, self.problems
        print(f"{name}.png", flush=True)

    def view(self, width: int, height: int) -> None:
        self.page.viewport(width, height)


class PhoneCamera(Camera):
    size = (390, 844)

    def view(self, width: int, height: int) -> None:
        self.page.viewport(width, height, mobile=True, scale=2)


def switching(camera: Camera, _: Path) -> None:
    camera.shoot("01-home", whole=True)
    camera.ready("chat_ready")
    camera.act("start-image")
    camera.see("終了して", "dialog")
    camera.shoot("02-switch-dialog")
    camera.act("confirm-switch")
    camera.page.wait("document.querySelector('.steps .step-active')?.innerText.includes('VRAM')")
    camera.shoot("03-switching", whole=True)
    camera.see("画像生成画面を開く", ".now-main", timeout=25)
    camera.page.wait("!document.querySelector('.toast')", timeout=20)
    camera.shoot("04-home-ready", whole=True)


def failures(camera: Camera, _: Path) -> None:
    camera.ready("vram_error")
    camera.shoot("05-error-vram", whole=True)
    camera.go("ログ・復旧")
    camera.shoot("06-logs", whole=True)
    camera.ready("monitor_lost")
    camera.shoot("07-monitor-lost", whole=True)


def stopping(camera: Camera, _: Path) -> None:
    camera.ready("image_busy", seconds=0)
    camera.act("start-tts")
    camera.see("完了を待って切り替える", "dialog")
    camera.shoot("08-busy-dialog")
    camera.ready("unsaved")
    camera.act("stop-pod")
    camera.see("保存せずに停止し", "dialog")
    camera.shoot("09-stop-dialog")
    camera.ready("pod_stopped")
    camera.shoot("10-pod-stopped", whole=True)
    camera.ready("idle_notice", seconds=0)
    camera.shoot("11-idle-notice")


def working(camera: Camera, folder: Path) -> None:
    photo = folder / "旅行の写真.png"
    shutil.copy(SAMPLES / "landscape_1.png", photo)
    camera.ready("chat_ready", "ai/chat")
    camera.page.set_files("#chat-images", [photo])
    camera.type("#chat-message", "この写真の雰囲気に合う、短い紹介文を書いてください。")
    camera.act("submit-chat")
    camera.see("定型文です。", ".messages")
    camera.page.evaluate("document.querySelector('.messages').scrollTo(0, 0)")
    camera.shoot("12-chat", whole=True)

    camera.go("ホーム")
    camera.act("start-image")
    camera.act("confirm-switch")
    camera.button("画像生成画面を開く", timeout=25)
    camera.click('input[name="image-mode"][value="edit"]')
    camera.page.set_files("#image-source", [photo])
    camera.type("#image-instruction", "空を明るい昼間にしてください。")
    camera.act("submit-image")
    camera.see("デモ結果 画像編集", ".results", timeout=25)
    camera.page.wait("!document.querySelector('.toast')", timeout=20)
    camera.shoot("13-image", whole=True)
    camera.go("ファイル")
    camera.shoot("14-files", whole=True)
    camera.go("ホーム")
    camera.tools()
    camera.shoot("15-tools")


def phone(camera: Camera, _: Path) -> None:
    camera.ready("chat_ready")
    camera.shoot("16-phone-home")
    camera.act("start-image")
    camera.see("終了して", "dialog")
    camera.shoot("17-phone-switch-dialog")
    camera.ready("vram_error")
    camera.shoot("18-phone-error")
    camera.ready("unsaved")
    camera.act("stop-pod")
    camera.see("保存せずに停止し", "dialog")
    camera.shoot("19-phone-stop-dialog")


def take(scene: Callable[[Camera, Path], None]) -> None:
    server = AppServer()
    try:
        with Chrome() as chrome, tempfile.TemporaryDirectory() as folder:
            kind = PhoneCamera if scene is phone else Camera
            camera = kind(chrome.new_page(), server.url)
            camera.view(*camera.size)
            camera.open()
            camera.see("起動中のAIはありません")
            scene(camera, Path(folder))
    finally:
        server.stop()


def main() -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(5) as pool:
        list(pool.map(take, (switching, failures, stopping, working, phone)))


if __name__ == "__main__":
    main()
