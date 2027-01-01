"""READMEと報告書に載せる画面写真を撮り直す。

    python -m tools.take_screenshots            すべて（1分ほど）
    python -m tools.take_screenshots live       実モデル用の画面だけ
    python -m tools.take_screenshots demo       デモの画面だけ

手元のChromeで管理画面を開き、docs/screenshots/ へ上書きする。
映るのは、デモの架空のデータと、模擬試験の推論サーバーの返答だけで、実機には接続しない。
"""

import shutil
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import runpod_manager
from rehearsal.chat import build
from tests.e2e.cdp import Chrome
from tests.e2e.live_screen import LiveScreen, LiveServer
from tests.e2e.screen import AppServer, Screen
from tests.live import folder as live_folder
from tests.live import free_port
from tools.make_demo_data import draw, scene_svg

FOLDER = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
SAMPLES = Path(runpod_manager.__file__).parent / "demo_data"
HALF_HOUR = 30 * 60


class Camera(Screen):
    size = (1366, 768)

    def prepared(self, preset: str, route: str = "", *, seconds: int = HALF_HOUR) -> None:
        """決まった状態にして開き直す。"""
        self.server.post("demo/prepare", preset=preset)
        if seconds:
            self.server.post("demo/advance", seconds=seconds)
        self.open(route)
        self.reload()

    def shoot(self, name: str, *, whole: bool = False) -> None:
        """`whole` は、画面の縦幅を内容に合わせて全体を写す。"""
        width, height = self.size
        self.page.evaluate("document.fonts.ready.then(() => true)")
        # 色や大きさが変わる途中を写さない。回り続ける印などは待たない
        self.page.wait(
            "document.getAnimations().every((a) =>"
            " a.playState !== 'running' || a.effect.getComputedTiming().iterations === Infinity)",
            message="動きが止まる",
        )
        if whole:
            self.page.evaluate("window.scrollTo(0, 0)")
            # 会話欄のように、画面の縦幅に合わせて伸びる部分があるため、収まるまで合わせ直す
            shown = height
            while (needed := self.page.evaluate("document.documentElement.scrollHeight")) > shown:
                shown = needed
                self.resize(width, shown)
        self.page.screenshot(FOLDER / f"{name}.png")
        if whole:
            self.resize(width, height)
        assert not self.problems, self.problems
        print(f"{name}.png", flush=True)

    def resize(self, width: int, height: int) -> None:
        self.page.viewport(width, height)

    def start(self, service: str) -> None:
        """そのAIを使えるようにして、入力画面を開く。"""
        self.ready(service)
        self.caught_up(self.server.post("demo/advance", seconds=HALF_HOUR)["state"])
        self.open(f"ai/{service}")

    def compare(self, service: str, number: int, name: str) -> None:
        """入力はそのままで、「簡易」と「詳細」を続けて写す。"""
        for place, view in enumerate(("simple", "detail")):
            self.view(service, view)
            self.shoot(f"{number + place}-{name}-{view}", whole=True)
        self.view(service, "simple")

    def center(self, selector: str) -> None:
        self.page.evaluate(
            f"document.querySelector('{selector}').scrollIntoView({{ block: 'center' }})"
        )

    def quiet(self) -> None:
        """知らせが消えるまで待つ。"""
        self.page.wait("!document.querySelector('.toast')", timeout=20)


class PhoneCamera(Camera):
    size = (390, 844)

    def resize(self, width: int, height: int) -> None:
        self.page.viewport(width, height, mobile=True, scale=2)


def sample(folder: Path, name: str, source: str) -> Path:
    """同梱の見本を、手元のファイルらしい名前で用意する。"""
    return Path(shutil.copy(SAMPLES / source, folder / name))


def switching(camera: Camera, _: Path) -> None:
    camera.shoot("01-home", whole=True)
    camera.prepared("chat_ready")
    camera.act("start-image")
    camera.see("終了して", "dialog")
    camera.shoot("02-switch-dialog")
    camera.act("confirm-switch")
    camera.page.wait("document.querySelector('.steps .step-active')?.innerText.includes('VRAM')")
    camera.shoot("03-switching", whole=True)
    camera.see("画像生成画面を開く", ".now-main", timeout=25)
    camera.quiet()
    camera.shoot("04-home-ready", whole=True)


def failures(camera: Camera, _: Path) -> None:
    camera.prepared("vram_error")
    camera.shoot("05-error-vram", whole=True)
    camera.go("ログ・復旧")
    camera.shoot("06-logs", whole=True)
    camera.prepared("monitor_lost")
    camera.shoot("07-monitor-lost", whole=True)


def stopping(camera: Camera, _: Path) -> None:
    camera.prepared("image_busy", seconds=0)
    camera.act("start-tts")
    camera.see("完了を待って切り替える", "dialog")
    camera.shoot("08-busy-dialog")
    camera.prepared("unsaved")
    camera.act("stop-pod")
    camera.see("保存せずに停止し", "dialog")
    camera.shoot("09-stop-dialog")
    camera.prepared("pod_stopped")
    camera.shoot("10-pod-stopped", whole=True)
    camera.prepared("idle_notice", seconds=0)
    camera.shoot("11-idle-notice")


def working(camera: Camera, folder: Path) -> None:
    photo = sample(folder, "旅行の写真.png", "images/landscape_1.png")
    camera.prepared("chat_ready", "ai/chat")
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
    camera.quiet()
    camera.shoot("13-image", whole=True)
    camera.go("ファイル")
    camera.shoot("14-files", whole=True)
    camera.go("ホーム")
    camera.tools()
    camera.shoot("15-tools")


def phone(camera: Camera, _: Path) -> None:
    camera.prepared("chat_ready")
    camera.shoot("16-phone-home")
    camera.act("start-image")
    camera.see("終了して", "dialog")
    camera.shoot("17-phone-switch-dialog")
    camera.prepared("vram_error")
    camera.shoot("18-phone-error")
    camera.prepared("unsaved")
    camera.act("stop-pod")
    camera.see("保存せずに停止し", "dialog")
    camera.shoot("19-phone-stop-dialog")


# --- 第2回：同じ入力のままの「簡易」と「詳細」 ----------------------------------


def words(camera: Camera, folder: Path) -> None:
    camera.start("chat")
    photo = sample(folder, "旅行の写真.png", "images/landscape_1.png")
    camera.page.set_files("#chat-images", [photo])
    camera.type("#chat-message", "この写真の雰囲気に合う、短い紹介文を書いてください。")
    camera.compare("chat", 20, "chat")
    camera.start("tts")
    camera.type("#tts-text", "本日はお越しいただき、ありがとうございます。まもなく開演です。")
    camera.compare("tts", 22, "tts")


def pictures(camera: Camera, folder: Path) -> None:
    camera.start("image")
    camera.type("#image-prompt", "湖のほとりの山並み。夕暮れ、水彩画のような色合い。")
    camera.compare("image", 24, "image-new")
    camera.choose("image-mode", "edit")
    photo = sample(folder, "旅行の写真.png", "images/landscape_1.png")
    camera.page.set_files("#image-source", [photo])
    camera.type("#image-instruction", "空を明るい昼間にしてください。湖と山はそのままにしてください。")
    camera.compare("image", 26, "image-edit")


def sounds(camera: Camera, folder: Path) -> None:
    camera.start("music")
    camera.type("#music-description", "静かなピアノと弦楽器。朝の散歩に合う、ゆったりした曲。")
    camera.type("#music-lyrics", "朝の光が 窓をたたく\n新しい道を 歩きだそう")
    camera.compare("music", 28, "music")
    camera.start("score")
    camera.page.set_files("#score-source", [sample(folder, "練習の録音.wav", "audio/music_1.wav")])
    camera.compare("score", 30, "score")


def changes(camera: Camera, _: Path) -> None:
    # 詳細で変えた値は、簡易へ戻っても使われる。そのことと、送る内容を確かめられる
    camera.start("image")
    camera.type("#image-prompt", "湖のほとりの山並み。夕暮れ、水彩画のような色合い。")
    camera.view("image", "detail")
    camera.fill("#image-steps", "30")
    camera.choose("image-seed-auto", "fixed")
    camera.view("image", "simple")
    camera.click(".run-settings summary")
    camera.shoot("32-changed-simple", whole=True)
    # 簡易では見えない項目に誤りがあると、詳細が開き、直す項目へ案内される
    camera.start("tts")
    camera.type("#tts-text", "本日はお越しいただき、ありがとうございます。まもなく開演です。")
    camera.view("tts", "detail")
    camera.fill("#tts-speed", "9")
    camera.view("tts", "simple")
    camera.act("submit-tts")
    camera.see("読み上げ速度", ".problems")
    # 画面が、直す項目へ移動し終えてから、位置を合わせる
    camera.page.wait("document.activeElement.id === 'tts-speed'")
    camera.center(".problems")
    camera.shoot("33-mistakes")
    camera.click(".problems button")
    camera.page.wait("document.activeElement.id === 'tts-speed'")
    camera.click("#tts-speed-row .more summary")
    camera.center("#tts-speed-row")
    camera.shoot("34-mistake-and-explanation")


# --- 第2回：配色とスマートフォンの幅 ------------------------------------------


def dark(camera: Camera, folder: Path) -> None:
    camera.prepared("chat_ready")
    camera.theme("dark")
    camera.shoot("35-dark-home", whole=True)
    camera.act("theme")
    camera.shoot("36-dark-menu")
    camera.page.press("Escape")

    camera.start("chat")
    camera.view("chat", "detail")
    camera.fill("#chat-temperature", "0.7")
    camera.page.set_files("#chat-images", [sample(folder, "旅行の写真.png", "images/landscape_1.png")])
    camera.type("#chat-message", "この写真の雰囲気に合う、短い紹介文を書いてください。")
    camera.act("submit-chat")
    camera.see("定型文です。", ".messages")
    camera.click(".messages summary")
    camera.quiet()
    camera.page.evaluate("document.querySelector('.messages').scrollTo(0, 0)")
    camera.shoot("37-dark-chat-detail", whole=True)

    camera.prepared("unsaved", "ai/image")
    camera.view("image", "detail")
    camera.shoot("38-dark-image-detail", whole=True)
    camera.open()
    camera.act("stop-pod")
    camera.see("保存せずに停止し", "dialog")
    camera.shoot("39-dark-stop-dialog")
    camera.prepared("initial", "settings")
    camera.shoot("40-dark-settings", whole=True)


def phone_detail(camera: Camera, _: Path) -> None:
    camera.start("image")
    camera.type("#image-prompt", "湖のほとりの山並み。夕暮れ、水彩画のような色合い。")
    camera.view("image", "detail")
    camera.page.evaluate("document.querySelector('.card-head').scrollIntoView(); window.scrollBy(0, -130)")
    camera.shoot("41-phone-detail")
    camera.click("#image-steps-row .more summary")
    camera.center("#image-steps-row")
    camera.shoot("42-phone-detail-item")
    camera.act("theme")
    camera.shoot("43-phone-menu")
    camera.click('.theme-menu input[value="dark"]')
    camera.page.wait("!document.querySelector('.theme-menu').matches(':popover-open')")
    camera.center("#image-steps-row")
    camera.shoot("44-phone-dark-detail-item")
    camera.fill("#image-steps", "30")
    camera.click(".run-settings summary")
    camera.center(".run-settings")
    camera.shoot("45-phone-dark-run-settings")
    camera.prepared("unsaved")
    camera.act("stop-pod")
    camera.see("保存せずに停止し", "dialog")
    camera.shoot("46-phone-dark-stop-dialog")


# --- 第2回レビューの修正：上限を超えて画像を選んだとき ----------------------------


def pick_too_many(camera: Camera, folder: Path) -> None:
    """3枚を添付したあとで、さらに2枚をまとめて選ぶ。"""
    camera.start("chat")
    camera.type("#chat-message", "写真を見比べて、いちばん明るいものを教えてください。")
    sources = ("landscape_1", "landscape_2", "portrait_1", "portrait_2", "square_1")
    photos = [
        sample(folder, f"比較用の写真{letter}.png", f"images/{source}.png")
        for letter, source in zip("ABCDE", sources, strict=True)
    ]
    camera.page.set_files("#chat-images", photos[:3])
    camera.see("比較用の写真C.png", ".attachments")
    camera.page.set_files("#chat-images", photos[3:])
    camera.see("比較用の写真E.png", ".left-out")


def left_out(camera: Camera, folder: Path) -> None:
    pick_too_many(camera, folder)
    camera.shoot("47-left-out", whole=True)


def phone_left_out(camera: Camera, folder: Path) -> None:
    pick_too_many(camera, folder)
    camera.shoot("48-phone-left-out")


# --- 保存の判定：確かめられなかった保存と、保存や確認の間の更新 ----------------------


def talk(camera: Camera, message: str) -> None:
    params = {"message": message, "images": []}
    camera.server.post("jobs/submit", service="chat", params=params, request_id=message)
    camera.caught_up(camera.server.post("demo/advance", seconds=5)["state"])


def unconfirmed_and_unsaved(camera: Camera, route: str = "") -> None:
    """画像は「保存未確認」、会話履歴は「未保存」で、会話を続けられる状態にして開く。"""
    camera.prepared("unconfirmed")
    camera.server.post("ai/start", service="chat", confirm_stop="image")
    camera.server.post("demo/advance", seconds=12)
    talk(camera, "写真の整理の仕方を教えてください。")
    camera.open(route)
    camera.quiet()


def change_after_confirming(camera: Camera) -> None:
    """停止の確認にチェックを入れたあとで、会話が増える。"""
    camera.act("stop-pod")
    camera.click('dialog input[type="checkbox"]')
    talk(camera, "枚数が多いときの分け方も教えてください。")
    camera.see("確認した後に、未保存の成果物が変わりました。", "dialog")


def saving(camera: Camera, _: Path) -> None:
    unconfirmed_and_unsaved(camera, "files")
    camera.shoot("49-unconfirmed-files", whole=True)

    camera.go("ホーム")
    change_after_confirming(camera)
    camera.shoot("50-stop-dialog-changed")

    # 名前を変えて2件をまとめて保存している間に、会話だけが増える
    camera.button("戻る")
    camera.go("ファイル")
    camera.choose_places()
    camera.save_as("写真の整理.zip")
    camera.click('[aria-label="保存できるものをすべて選ぶ"]')
    camera.save_until_closing("save-selected")
    talk(camera, "ありがとうございます。")
    camera.finish_writing()
    camera.see("保存している間に更新されました", ".toasts")
    camera.settle()
    camera.shoot("51-updated-while-saving", whole=True)


def phone_saving(camera: Camera, _: Path) -> None:
    unconfirmed_and_unsaved(camera)
    change_after_confirming(camera)
    camera.shoot("52-phone-stop-dialog-changed")


# --- 古い画面からの操作：更新や初期化に気付く前に押したとき --------------------------


def old_screens(camera: Camera, _: Path) -> None:
    camera.start("chat")
    talk(camera, "写真の整理の仕方を教えてください。")
    camera.open("files")
    camera.freeze()
    params = {"message": "枚数が多いときの分け方も教えてください。", "images": []}
    camera.server.post("jobs/submit", service="chat", params=params, request_id="elsewhere")
    camera.server.post("demo/advance", seconds=5)
    camera.act("toggle-needed")
    camera.settle()
    camera.expect_refusals(1)
    camera.shoot("53-refused-not-needed", whole=True)

    # 停止の確認画面を開いたまま、別の画面でデモが初期化される
    camera.thaw()
    camera.quiet()
    camera.go("ホーム")
    camera.act("stop-pod")
    camera.click('dialog input[type="checkbox"]')
    camera.freeze()
    camera.server.post("demo/prepare", preset="unsaved")
    camera.act("confirm-stop")
    camera.settle()
    camera.expect_refusals(1)
    camera.shoot("54-refused-after-reset")


# --- 第4回：実モデル用の画面。モデルと推論サーバーは、模擬試験用の代わり ------------------

PHOTO = "旅行の写真.png"


class LiveCamera(LiveScreen, Camera):
    pass


class LivePhoneCamera(LiveScreen, PhoneCamera):
    pass


def live_not_installed(camera: LiveCamera, _: Path) -> None:
    camera.open("ai/chat")
    camera.see("未導入", ".service-head")
    camera.shoot("59-live-not-installed", whole=True)


def live_talk(camera: LiveCamera, folder: Path) -> None:
    camera.shoot("58-live-home", whole=True)
    camera.act("start-chat")
    camera.page.wait("document.querySelector('.steps .step-active')?.innerText.includes('モデルを読み込み')")
    camera.shoot("60-live-loading", whole=True)
    camera.click(".now a", "会話画面を開く", timeout=25)
    camera.see("利用可能", ".service-head")
    camera.quiet()
    camera.attach(folder / PHOTO)
    camera.see(PHOTO, ".attachments")
    camera.type("#chat-message", "何が写っていますか")
    camera.shoot("61-live-attached", whole=True)
    camera.page.press("Enter", ctrl=True)
    camera.writing(1)
    camera.page.wait("document.querySelector('.message-ai .message-text')?.textContent.length > 40")
    camera.shoot("62-live-writing", whole=True)
    camera.answers(1)
    camera.ask("それを一文で説明して", 2)
    camera.shoot("63-live-chat", whole=True)
    camera.view("chat", "detail")
    camera.shoot("64-live-detail", whole=True)
    camera.view("chat", "simple")
    camera.act("end-ai")
    camera.see("この画面が起動した推論サーバーだけを終了し", "dialog")
    camera.shoot("65-live-end-dialog")
    camera.act("confirm-end")
    camera.see("停止中", ".service-head")
    camera.quiet()
    camera.shoot("66-live-ended", whole=True)


def live_stopped(camera: LiveCamera, _: Path) -> None:
    camera.start()
    camera.quiet()
    camera.send("旅行の計画の立て方を、順を追って詳しく教えてください。")
    camera.page.wait("document.querySelector('.message-ai .message-text')?.textContent.length > 24")
    camera.act("stop-reply")
    camera.see("中断しました", ".message-ai")
    camera.shoot("67-live-stopped", whole=True)


def live_gpu_short(camera: LiveCamera, _: Path) -> None:
    camera.open("ai/chat")
    camera.act("start-chat")
    camera.see("GPUのVRAMが足りません", ".column")
    camera.quiet()
    camera.shoot("68-live-gpu-short", whole=True)


def live_dark(camera: LiveCamera, folder: Path) -> None:
    camera.page.color_scheme("dark")
    camera.start()
    camera.quiet()
    camera.attach(folder / PHOTO)
    camera.ask("何が写っていますか", 1)
    camera.type("#chat-message", "それを一文で説明して")
    camera.shoot("69-live-dark-chat", whole=True)


def phone_live(camera: LivePhoneCamera, folder: Path) -> None:
    camera.start()
    camera.quiet()
    camera.attach(folder / PHOTO)
    camera.ask("何が写っていますか", 1)
    camera.shoot("70-phone-live-chat", whole=True)
    camera.page.color_scheme("dark")
    camera.view("chat", "detail")
    camera.shoot("71-phone-live-dark-detail", whole=True)


SCENES = (
    switching, failures, stopping, working, phone,
    words, pictures, sounds, changes, dark, phone_detail,
    left_out, phone_left_out, saving, phone_saving, old_screens,
)  # fmt: skip
# 場面と、代わりの推論サーバーの振る舞い。None は、モデルを置いていない場面
LIVE_SCENES: tuple[tuple[Callable[[Any, Path], None], dict[str, Any] | None], ...] = (
    (live_not_installed, None),
    (live_talk, {"load_seconds": 4.0, "first_seconds": 0.5, "piece_seconds": 0.06}),
    (live_stopped, {"piece_seconds": 0.1}),
    (live_gpu_short, {"vram_before": 40000}),
    (live_dark, {}),
    (phone_live, {}),
)


def take(scene: Callable[[Camera, Path], None]) -> None:
    server = AppServer()
    try:
        with Chrome() as chrome, tempfile.TemporaryDirectory() as folder:
            kind = PhoneCamera if scene.__name__.startswith("phone") else Camera
            camera = kind(chrome.new_page(), server)
            camera.resize(*camera.size)
            camera.open()
            camera.see("起動中のAIはありません")
            scene(camera, Path(folder))
    finally:
        server.stop()


def take_live(scene: Callable[[Any, Path], None], behavior: dict[str, Any] | None) -> None:
    with live_folder() as place, tempfile.TemporaryDirectory() as files:
        build(place / "stage", port=free_port(), **(behavior or {}))
        server = LiveServer(place, models=place / "nothing" if behavior is None else None)
        try:
            with Chrome() as chrome:
                # 「デモ結果」の札を入れない、風景の絵
                size = (912, 624)
                draw(chrome, Path(files) / PHOTO, scene_svg("day", *size, 0.6, label=False), *size)
                kind = LivePhoneCamera if scene.__name__.startswith("phone") else LiveCamera
                camera = kind(chrome.new_page(), server)
                camera.resize(*camera.size)
                camera.open()
                scene(camera, Path(files))
        finally:
            server.stop()


def main(wanted: str | None) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(6) as pool:
        waiting = [pool.submit(take, scene) for scene in SCENES] if wanted != "live" else []
        waiting += [pool.submit(take_live, *scene) for scene in LIVE_SCENES] if wanted != "demo" else []
        for one in waiting:
            one.result()


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["live"], ["demo"]):
        sys.exit("使い方： python -m tools.take_screenshots [live | demo]")
    main(sys.argv[1] if sys.argv[1:] else None)
