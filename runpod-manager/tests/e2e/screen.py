"""画面を、利用者と同じ方法で操作する部品。

起動は `python -m runpod_manager`、操作は見えていて押せる場所へのマウスとキーボードで行う。
隠れているもの、無効なもの、ほかの部品に覆われているものは押せない。
"""

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from tests.e2e.cdp import Chrome, Page, PageError, find_chrome

PROJECT = Path(__file__).resolve().parents[2]

ROUTES = {
    "": "ホーム",
    "ai": "AI一覧",
    "ai/chat": "会話・画像認識",
    "ai/tts": "音声読み上げ",
    "ai/image": "画像生成・編集",
    "ai/music": "楽曲",
    "ai/score": "採譜",
    "files": "ファイル",
    "logs": "ログ・復旧",
    "settings": "設定",
}

# 起動に渡す環境変数。認証情報やGPUの設定が入り込まないよう、必要なものだけに絞る
KEPT_ENV = {"SYSTEMROOT", "PATH", "TEMP", "TMP", "HOME", "LANG"}

_FIND = """
const clean = (value) => value.replace(/\\s+/g, ' ').trim();
const find = (selector, text) => [...document.querySelectorAll(selector)].find(
  (el) => el.checkVisibility() && (text === null || clean(el.innerText) === text)) ?? null;
"""

_TARGET = """
(async (selector, text) => {
  %s
  let el = find(selector, text);
  if (!el) return { problem: '見つかりません' };
  if (el.matches(':disabled')) return { problem: '無効になっています' };
  if (el.matches('input')) el = el.closest('label') ?? el;
  el.scrollIntoView({ block: 'center', inline: 'center', behavior: 'instant' });
  await new Promise((resolve) => requestAnimationFrame(resolve));
  const box = el.getBoundingClientRect();
  const [x, y] = [box.left + box.width / 2, box.top + box.height / 2];
  const hit = document.elementFromPoint(x, y);
  if (!hit || !(el.contains(hit) || hit.contains(el) && hit.matches('label')))
    return { problem: `ほかの部品に覆われています（${hit?.className ?? 'なし'}）` };
  return { x, y };
})(%s, %s)
"""


def _one_line(text: str) -> str:
    return re.sub(r"[ \n\t]+", " ", text).strip()


class AppServer:
    """利用者と同じ方法で起動した管理画面。"""

    def __init__(self, port: int | None = None) -> None:
        if port is None:
            with socket.create_server(("127.0.0.1", 0)) as probe:
                port = probe.getsockname()[1]
        self.port = port
        self.url = f"http://127.0.0.1:{self.port}/"
        env = {k: v for k, v in os.environ.items() if k.upper() in KEPT_ENV}
        self.process = subprocess.Popen(
            self._command("--no-open"),
            cwd=PROJECT,
            env={**env, "PYTHONUTF8": "1"},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
        )
        self.output: list[str] = []
        ready = threading.Event()

        def read() -> None:
            for line in self.process.stdout or ():
                self.output.append(line.rstrip())
                if "Ctrl+C" in line:
                    ready.set()

        self._reader = threading.Thread(target=read, daemon=True)
        self._reader.start()
        if not ready.wait(15):
            self.process.kill()
            raise RuntimeError("起動できませんでした：" + "\n".join(self.output))

    def _command(self, *options: str) -> list[str]:
        return [sys.executable, "-m", "runpod_manager", "--port", str(self.port), *options]

    @property
    def record(self) -> Path:
        return PROJECT / ".runtime" / f"server-{self.port}.json"

    def stop(self) -> int:
        """`--stop` で終了し、終了コードを返す。"""
        subprocess.run(
            self._command("--stop"), cwd=PROJECT, stdout=subprocess.DEVNULL, check=True, timeout=15
        )
        try:
            return self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            raise
        finally:
            self._reader.join(timeout=5)
            if self.process.stdout:
                self.process.stdout.close()


class Screen:
    def __init__(self, page: Page, url: str) -> None:
        self.page = page
        self.url = url
        page.viewport(1366, 768)

    # --- 開く ---------------------------------------------------------

    def open(self, route: str = "") -> None:
        self.page.goto(f"{self.url}#/{route}")
        title = json.dumps(ROUTES[route], ensure_ascii=False)
        self.page.wait(f"document.querySelector('#main h1')?.innerText === {title}")

    def reload(self) -> None:
        self.page.reload()
        self.page.wait("document.querySelector('#main h1')")

    # --- 操作 ---------------------------------------------------------

    def _target(self, selector: str, text: str | None, timeout: float) -> tuple[float, float]:
        expression = _TARGET % (_FIND, json.dumps(selector), json.dumps(text))
        end = time.monotonic() + timeout
        while True:
            found = self.page.evaluate(expression)
            if "x" in found:
                return found["x"], found["y"]
            if time.monotonic() > end:
                raise PageError(f"押せません：{selector} {text or ''} … {found['problem']}")
            time.sleep(0.05)

    def click(
        self, selector: str, text: str | None = None, *, times: int = 1, timeout: float = 10
    ) -> None:
        """押せるようになるまで待って押す。`times` は同じ場所の連打。"""
        x, y = self._target(selector, text, timeout)
        for _ in range(times):
            self.page.click_at(x, y)

    def act(self, name: str, **options: Any) -> None:
        self.click(f'[data-act="{name}"]', **options)

    def button(self, text: str, **options: Any) -> None:
        self.click("button, a", text, **options)

    def go(self, label: str) -> None:
        """メニューから画面を開く。"""
        href = {"ホーム": "#/", "AI一覧": "#/ai", "ファイル": "#/files", "ログ・復旧": "#/logs", "設定": "#/settings"}
        self.click(f'.nav a[href="{href[label]}"]')
        self.page.wait(
            f"document.querySelector('#main h1').innerText === {json.dumps(label, ensure_ascii=False)}"
        )

    def type(self, selector: str, text: str) -> None:
        self.click(selector)
        self.page.insert_text(text)

    def tools(self, tab: str = "operate") -> None:
        """試験ツールを開く。"""
        if not self.exists("#tools"):
            self.act("tools")
        self.click(f"#tab-{tab}")

    def prepare(self, scenario: str) -> None:
        """「試験手順」タブで、その試験の準備をする。"""
        self.tools("guide")
        self.click(".guide-tabs button", scenario)
        self.act("prepare-scenario")
        self.see(f"{scenario} の準備ができました")
        self.click("#tab-operate")

    # --- 読み取り -----------------------------------------------------

    def exists(self, selector: str) -> bool:
        return bool(
            self.page.evaluate(
                f"document.querySelector({json.dumps(selector)})?.checkVisibility() ?? false"
            )
        )

    def text(self, selector: str = "body") -> str:
        """見えている文字。半角の空白と改行だけを1つにまとめ、全角の空白は残す。"""
        return _one_line(
            self.page.evaluate(f"document.querySelector({json.dumps(selector)})?.innerText ?? ''")
        )

    def texts(self, selector: str) -> list[str]:
        value = self.page.evaluate(
            f"[...document.querySelectorAll({json.dumps(selector)})]"
            ".filter((el) => el.checkVisibility()).map((el) => el.innerText)"
        )
        return [_one_line(item) for item in value]

    def see(self, text: str, within: str = "body", *, timeout: float = 15) -> None:
        try:
            self.page.wait(
                f"document.querySelector({json.dumps(within)})?.innerText.replace(/[ \\n\\t]+/g, ' ')"
                f".includes({json.dumps(text, ensure_ascii=False)})",
                timeout=timeout,
                message=f"「{text}」が見える（{within}）",
            )
        except PageError as error:
            raise PageError(f"{error}\n実際の画面：{self.text('.column')[:1500]}") from None

    def gone(self, selector: str, *, timeout: float = 15) -> None:
        self.page.wait(
            f"!document.querySelector({json.dumps(selector)})",
            timeout=timeout,
            message=f"{selector} が消える",
        )

    @property
    def state(self) -> dict[str, Any]:
        """画面と同じ場所から読んだ状態。画面の表示と突き合わせるために使う。"""
        return self.page.evaluate("fetch('api/state').then((response) => response.json())")

    @property
    def logs(self) -> list[dict[str, Any]]:
        return self.page.evaluate("fetch('api/logs').then((r) => r.json()).then((b) => b.entries)")

    @property
    def ai_states(self) -> dict[str, str]:
        """「AI一覧」に見えている、各AIの状態。"""
        pairs = self.page.evaluate(
            "[...document.querySelectorAll('.ai-row')].map((row) =>"
            " [row.querySelector('h2').innerText, row.querySelector('.ai-state .badge').innerText.trim()])"
        )
        return dict(pairs)

    # --- 記録 ---------------------------------------------------------

    @property
    def problems(self) -> list[str]:
        """コンソールのエラー、例外、ブラウザーの警告。"""
        found = []
        for event in self.page.events:
            params = event.get("params", {})
            match event.get("method"):
                case "Runtime.exceptionThrown":
                    details = params["exceptionDetails"]
                    found.append(details.get("exception", {}).get("description") or details["text"])
                case "Runtime.consoleAPICalled" if params["type"] in ("error", "warning", "assert"):
                    found.append(json.dumps(params["args"], ensure_ascii=False)[:300])
                case "Log.entryAdded" if params["entry"]["level"] in ("error", "warning"):
                    found.append(f"{params['entry']['text']} {params['entry'].get('url', '')}")
        return found

    @property
    def requests(self) -> list[dict[str, Any]]:
        """このタブが行った、すべての通信。"""
        return [
            event["params"]["request"]
            for event in self.page.events
            if event.get("method") == "Network.requestWillBeSent"
        ]


class BrowserTest(unittest.TestCase):
    """1つのクラスにつき、管理画面とChromeを1つずつ起動する。"""

    server: AppServer
    chrome: Chrome

    @classmethod
    def setUpClass(cls) -> None:
        if find_chrome() is None:
            raise unittest.SkipTest("Chromeが見つからないため未実施")
        cls.server = AppServer()
        cls.addClassCleanup(cls.server.process.kill)
        cls.chrome = Chrome()
        cls.addClassCleanup(cls.chrome.close)
        cls._folder = tempfile.TemporaryDirectory(prefix="runpod-manager-files-")
        cls.addClassCleanup(cls._folder.cleanup)
        cls.folder = Path(cls._folder.name)

    @classmethod
    def tearDownClass(cls) -> None:
        code = cls.server.stop()
        assert code == 0, f"終了コード {code}：{cls.server.output}"
        assert not cls.server.record.exists(), "停止用の情報が残っています。"

    def setUp(self) -> None:
        self.screen = Screen(self.chrome.new_page(), self.server.url)
        self.addCleanup(self._finish)
        self.screen.open()
        self.screen.page.evaluate(
            "fetch('api/demo/reset', { method: 'POST', headers: { 'Content-Type': 'application/json' },"
            " body: '{}' }).then((response) => response.ok)"
        )
        self.screen.see("起動中のAIはありません")

    def _finish(self) -> None:
        problems = self.screen.problems
        # data: はChrome内蔵の再生ボタンなどの絵で、通信ではない
        inside = (self.server.url, f"blob:{self.server.url}", "about:", "data:")
        outside = [
            request["url"]
            for request in self.screen.requests
            if not request["url"].startswith(inside)
        ]
        self.screen.page.close()
        self.assertEqual(problems, [], "コンソールにエラーがあります")
        self.assertEqual(outside, [], "このPCの管理画面以外へ通信しようとしました")
