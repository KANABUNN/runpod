"""実モデル用の画面を、実際のChromeで操作する部品。

本物のモデルの代わりに、模擬の推論サーバー（rehearsal/chat）につなぐ。試験ごとに管理画面を起動し、
終えたときに、起動した推論サーバーとポートが残っていないことも確かめる。
"""

import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rehearsal.chat import behave, build, received
from tests.e2e.screen import AppServer, PageTest, Screen
from tests.e2e.test_layout import AUDIT
from tests.live import folder, free_port, other_server, png

RED, BLUE, GREEN, WHITE = (220, 40, 40), (40, 80, 220), (40, 160, 70), (245, 245, 245)
NOTICE = "AIを終了してもPodの料金は続きます。利用後はRunpodでPodを停止してください。"

_STORE = "import('/js/store.js').then(({ store: { server, ui } }) => %s)"
# 返答が、その件数だけ終わった。途中で失敗したものも、中断したものも数える
_ANSWERED = _STORE % (
    "!ui.pending.size && server.workspace.messages"
    ".filter((m) => m.role === 'assistant' && m.state !== 'writing').length === %d"
)


class LiveServer(AppServer):
    """実モデル用として起動した管理画面。"""

    STOP_SECONDS = 60

    def __init__(self, place: Path, port: int | None = None, models: Path | None = None) -> None:
        options = ["--mode", "gemma", "--rehearsal", str(place / "stage")]
        options += ["--work-dir", str(place / "inference")]
        if models:
            options += ["--models-dir", str(models)]
        super().__init__(port, place / "settings", options)

    def post(self, command: str, **payload: Any) -> dict[str, Any]:
        instance = json.loads(self.read("state"))["instance"]
        return super().post(command, instance=instance, **payload)


class LiveScreen(Screen):
    def start(self) -> None:
        """会話の画面から起動し、利用可能になるまで待つ。"""
        self.open("ai/chat")
        self.act("start-chat")
        self.see("利用可能", ".service-head")

    def attach(self, *files: Path) -> None:
        self.page.set_files("#chat-images", list(files))

    def send(self, text: str) -> None:
        self.type("#chat-message", text)
        self.page.press("Enter", ctrl=True)

    def answers(self, count: int) -> list[str]:
        """返答が、その件数だけ終わるまで待ち、見えている文章を返す。"""
        self.page.wait(_ANSWERED % count, timeout=25, message=f"{count}件の返答が終わる")
        return self.texts(".message-ai")

    def writing(self, number: int) -> None:
        """その会話で `number` 件目の返答を、書き始めるまで待つ。"""
        self.page.wait(
            f"((all) => all.length === {number} && all.at(-1).querySelector('.message-text')?.textContent)"
            "([...document.querySelectorAll('.message-ai')])",
            message=f"{number}件目の返答を書き始める",
        )

    def ask(self, text: str, number: int) -> str:
        """送り、その会話で `number` 件目の返答が終わるまで待つ。"""
        self.send(text)
        return self.answers(number)[-1]

    def new_chat(self) -> None:
        self.act("new-chat")
        self.act("confirm-new-chat")
        self.see("まだ会話はありません", ".chat")

    def end(self) -> None:
        self.act("end-ai")
        self.act("confirm-end")
        self.see("停止中", ".service-head")

    def draft(self) -> tuple[str, list[str]]:
        """書きかけの文章と、添付した画像の名前。"""
        text = self.page.evaluate("document.getElementById('chat-message').value")
        return text, self.texts(".attachment .file-name")

    def expect_refusals(self, count: int, status: int = 409) -> None:
        self.page.evaluate("null")  # ここまでの記録を受け取る
        kept = [e for e in self.page.events if f"status of {status}" not in json.dumps(e)]
        refused = len(self.page.events) - len(kept)
        assert refused == count, f"{status} で断られた操作は{refused}件（予定は{count}件）"
        self.page.events[:] = kept

    def forget_lost_connections(self) -> None:
        """わざと管理画面を止めた間の、つながらない記録だけを除く。"""
        self.page.evaluate("null")
        lost = re.compile("ERR_CONNECTION_(REFUSED|RESET)|ERR_EMPTY_RESPONSE")
        self.page.events[:] = [e for e in self.page.events if not lost.search(json.dumps(e))]


class LiveTest(PageTest):
    """1つの試験につき、管理画面を1つ起動する。"""

    # 代わりの推論サーバーの振る舞い
    behavior: dict[str, Any] = {}
    # モデルを置いてあるか
    installed = True
    screen: LiveScreen

    def setUp(self) -> None:
        place = folder()
        self.place = place.__enter__()
        self.addCleanup(place.__exit__, None, None, None)
        self.inference_port = free_port()
        self.stage = build(self.place / "stage", port=self.inference_port, **self.behavior)
        self.server = self.launch()
        self.addCleanup(self._stop)
        self.screen = LiveScreen(self.chrome.new_page(), self.server)
        self.addCleanup(self._finish)
        self.screen.open()

    def launch(self, port: int | None = None) -> LiveServer:
        return LiveServer(self.place, port, None if self.installed else self.place / "nothing")

    def _stop(self) -> None:
        try:
            code = self.server.stop()
        finally:
            self.server.process.kill()
        self.assertEqual(code, 0, self.server.output)
        self.assertFalse(self.server.record.exists(), "停止用の情報が残っています")
        # 推論サーバーが残っていれば、ここで失敗する
        other_server(self.inference_port).close()

    # --- 代わりの推論サーバー --------------------------------------------------

    def behave(self, **changes: Any) -> None:
        behave(self.stage, **changes)

    def received(self, kind: str = "chat") -> list[dict[str, Any]]:
        return received(self.stage, kind)

    # --- 画像 ---------------------------------------------------------

    def picture(
        self, name: str, color: tuple[int, int, int] = RED, size: tuple[int, int] = (48, 32), sub: str = ""
    ) -> Path:
        place = self.folder / sub
        place.mkdir(exist_ok=True)
        path = place / name
        path.write_bytes(png(color, *size))
        return path

    # --- 見え方 -------------------------------------------------------

    def audit(self, about: str, *, themes: tuple[str, ...] = ("light", "dark")) -> None:
        """明暗の両方で、欠け、はみ出し、見分けにくい文字と部品を探す。"""
        for theme in themes:
            self.screen.page.color_scheme(theme)
            for check in ("layout", "contrast", "controls"):
                with self.subTest(state=about, theme=theme, check=check):
                    found = self.screen.page.evaluate(f"(() => {{ {AUDIT}; return {check}(); }})()")
                    self.assertEqual(found, [])

    def wait_until(self, done: Callable[[], Any], message: str, seconds: float = 15) -> None:
        deadline = time.monotonic() + seconds
        while not done():
            if time.monotonic() > deadline:
                raise AssertionError(f"{seconds:g}秒待っても確かめられません：{message}")
            time.sleep(0.05)
