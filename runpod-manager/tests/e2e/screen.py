"""画面を、利用者と同じ方法で操作する部品。

起動は `python -m runpod_manager`、操作は見えていて押せる場所へのマウスとキーボードで行う。
隠れているもの、無効なもの、ほかの部品に覆われているものは押せない。
"""

import base64
import http.client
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
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from restore.runtime import Runtime
from tests.e2e.cdp import Chrome, Page, PageError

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
# 復元した管理画面を試験するときに、版のフォルダーを入れる環境変数（tests.run_all --restored）
RESTORED = "RUNPOD_MANAGER_RESTORED"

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
  const center = () => {
    const box = el.getBoundingClientRect();
    return [box.left + box.width / 2, box.top + box.height / 2];
  };
  const [x, y] = center();
  // 直前の操作が予約した移動（初期値に戻した欄へ移るなど）を、先に終わらせる。動いたら、押す場所を決め直す
  await new Promise((resolve) => setTimeout(resolve));
  if (String(center()) !== `${x},${y}`) return { problem: '動いている途中です' };
  const hit = document.elementFromPoint(x, y);
  if (!hit || !(el.contains(hit) || hit.contains(el) && hit.matches('label')))
    return { problem: `ほかの部品に覆われています（${hit?.className ?? 'なし'}）` };
  return { x, y };
})(%s, %s)
"""


# 画面を出さないChromeでは、保存先を選ぶ画面がすぐに取り消される。その代わりに、ブラウザーの中の
# 保存領域（OPFS）へ、選んだ直後と同じ空のファイルを作って返す。書き込み、閉じる処理、大きさの確認、
# 片付けは、Chromeの本物の機能がそのまま動く
_PLACES = """
(() => {
  window.chosen = [];
  window.showSaveFilePicker = async (options) => {
    if (!navigator.userActivation.isActive) {
      throw new DOMException('Must be handling a user gesture to show a file picker.', 'SecurityError');
    }
    chosen.push(options);
    const folder = await navigator.storage.getDirectory();
    const handle = await folder.getFileHandle(window.saveAs ?? options.suggestedName, { create: true });
    // 同じ名前のファイルがあっても、選んだ時点で空になる
    await WritableStream.prototype.close.call(await handle.createWritable());
    return handle;
  };
})()
"""

# 書き終える直前で止める。go() を呼ぶと、本物の処理へ進む
_HOLD_CLOSE = """
(() => {
  window.closing = false;
  const gate = new Promise((resolve) => { window.go = resolve; });
  FileSystemWritableFileStream.prototype.close = async function () {
    window.closing = true;
    await gate;
    return WritableStream.prototype.close.call(this);
  };
})()
"""

# 定期通信の1回を止める。その応答が届くまで次の回は始まらないので、画面は古い表示のまま残る。
# 操作の通信と、断られた後に最新の状態を取り直す通信は、そのまま通る
_FREEZE = """
(() => {
  const real = window.fetch;
  const gate = new Promise((resolve) => { window.thaw = resolve; });
  window.frozen = false;
  window.fetch = async (url, options) => {
    if (url === 'api/state' && !window.frozen) {
      window.frozen = true;
      await gate;
    }
    return real(url, options);
  };
})()
"""

_CLEAR_PLACES = """
navigator.storage.getDirectory().then(async (folder) => {
  for (const name of await Array.fromAsync(folder.keys())) await folder.removeEntry(name);
})
"""

_SAVED_FILES = """
navigator.storage.getDirectory().then(async (folder) => {
  const files = [];
  for await (const handle of folder.values()) {
    if (handle.name.endsWith('.crswap')) continue; // 閉じ終えるまで、Chromeが書き込みに使う一時ファイル
    const data = new Uint8Array(await (await handle.getFile()).arrayBuffer());
    files.push([handle.name, btoa(Array.from(data, (byte) => String.fromCharCode(byte)).join(''))]);
  }
  return files;
})
"""


def _one_line(text: str) -> str:
    return re.sub(r"[ \n\t]+", " ", text).strip()


class AppServer:
    """利用者と同じ方法で起動した管理画面。`options` は、起動に足す引数。"""

    # 終了を頼んでから待つ上限（秒）
    STOP_SECONDS = 15

    def __init__(
        self, port: int | None = None, settings: Path | None = None, options: Sequence[str] = ()
    ) -> None:
        # ふだんは、このフォルダーのものを試験する。復元したものを試験するときだけ、その場所に変える
        self._python, self._place = sys.executable, PROJECT
        if version := os.environ.get(RESTORED):
            runtime = Runtime(Path(version))
            self._python, self._place = str(runtime.python), runtime.manager
        if port is None:
            with socket.create_server(("127.0.0.1", 0)) as probe:
                port = probe.getsockname()[1]
        self.port = port
        # 普段使いの配色の選択に触れないよう、保存先を試験ごとに分ける。
        # 再起動の試験では、前のサーバーの保存先を渡して引き継ぐ
        self._temporary = None
        if settings is None:
            self._temporary = tempfile.TemporaryDirectory(prefix="runpod-manager-settings-")
            settings = Path(self._temporary.name)
        self.settings = settings
        self.url = f"http://127.0.0.1:{self.port}/"
        env = {k: v for k, v in os.environ.items() if k.upper() in KEPT_ENV}
        self.process = subprocess.Popen(
            self._command("--no-open", "--settings-dir", str(self.settings), *options),
            cwd=self._place,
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
        return [self._python, "-m", "runpod_manager", "--port", str(self.port), *options]

    @property
    def record(self) -> Path:
        return self._place / ".runtime" / f"server-{self.port}.json"

    def post(self, command: str, **payload: Any) -> dict[str, Any]:
        """画面を通さずに操作を送る。準備や、待ち時間を飛ばすためだけに使う。"""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            body = json.dumps(payload).encode()
            connection.request("POST", f"/api/{command}", body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            answer = json.loads(response.read())
        finally:
            connection.close()
        if response.status != 200:
            raise AssertionError(f"準備の操作 {command} が断られました：{answer}")
        return answer

    def read(self, path: str) -> bytes:
        """成果物の中身を、画面を通さずに受け取る。"""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request("GET", f"/api/{path}")
            response = connection.getresponse()
            data = response.read()
        finally:
            connection.close()
        if response.status != 200:
            raise AssertionError(f"{path} を受け取れません：{data.decode(errors='replace')}")
        return data

    def stop(self) -> int:
        """`--stop` で終了し、終了コードを返す。"""
        subprocess.run(
            self._command("--stop"),
            cwd=self._place,
            stdout=subprocess.DEVNULL,
            check=True,
            timeout=self.STOP_SECONDS,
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
            if self._temporary:
                self._temporary.cleanup()


class Screen:
    def __init__(self, page: Page, server: AppServer) -> None:
        self.page = page
        self.server = server
        self.url = server.url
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

    def locate(
        self, selector: str, text: str | None = None, timeout: float = 10
    ) -> tuple[float, float]:
        """押せるようになるまで待ち、押す場所を返す。"""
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
        self,
        selector: str,
        text: str | None = None,
        *,
        times: int = 1,
        timeout: float = 10,
        held: Callable[[], None] | None = None,
    ) -> None:
        """押せるようになるまで待って押す。`times` は同じ場所の連打、`held` は押している間に起こすこと。"""
        x, y = self.locate(selector, text, timeout)
        for _ in range(times):
            self.page.click_at(x, y, held)

    def tap(self, selector: str, text: str | None = None) -> None:
        """指で触れる。スマートフォンの幅にしているときに使う。"""
        self.page.tap_at(*self.locate(selector, text))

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

    def fill(self, selector: str, text: str) -> None:
        """欄の内容をすべて選んで書き直し、次の欄へ移る。"""
        self.click(selector)
        self.page.press("a", ctrl=True)
        self.page.press("Backspace")
        if text:
            self.page.insert_text(text)
        self.page.press("Tab")

    def choose(self, name: str, value: str) -> None:
        """選択肢を1つ選ぶ。"""
        self.click(f'input[name="{name}"][value="{value}"]')
        self.page.wait(f"document.querySelector('input[name=\"{name}\"][value=\"{value}\"]').checked")

    def view(self, service: str, value: str) -> None:
        """入力画面を「簡易」(simple) か「詳細」(detail) にする。"""
        self.choose(f"{service}-view", value)

    def theme(self, value: str) -> None:
        """画面上部のメニューから配色を選ぶ。"""
        self.act("theme")
        self.click(f'.theme-menu input[value="{value}"]')
        self.page.wait("!document.querySelector('.theme-menu').matches(':popover-open')")
        self.page.wait(f"fetch('api/state').then((r) => r.json()).then((s) => s.appearance.theme === '{value}')")

    def choose_places(self) -> None:
        """これから保存先を選ぶ画面が出たら、候補の名前のまま「保存」を押したことにする。"""
        self.page.evaluate(_CLEAR_PLACES)
        self.page.call("Page.addScriptToEvaluateOnNewDocument", source=_PLACES)
        self.page.evaluate(_PLACES)

    def save_as(self, name: str) -> None:
        """保存先を選ぶ画面で、候補の名前をこの名前に変えてから「保存」を押したことにする。"""
        self.page.evaluate(f"window.saveAs = {json.dumps(name)}; null")

    def save_until_closing(self, act: str = "save-file") -> None:
        """保存を始め、書き終える直前で止める。`finish_writing` で続ける。"""
        self.page.evaluate(_HOLD_CLOSE)
        self.act(act)
        self.page.wait("window.closing", message="書き終える直前まで進む")

    def finish_writing(self) -> None:
        self.page.evaluate("go()")

    def freeze(self) -> None:
        """定期通信の応答が届かないことにする。`thaw` か次の操作まで、画面は古い表示のまま残る。"""
        self.page.evaluate(_FREEZE)
        self.page.wait("window.frozen", message="定期通信が止まる")

    def thaw(self) -> None:
        self.page.evaluate("thaw()")

    def stop_clock(self) -> None:
        """画面の中の経過時間を止める。PCが混んでいても、「表示が変わった直後」を同じように再現できる。"""
        self.page.evaluate("window.clock = performance.now(); performance.now = () => clock; null")

    def pass_time(self, ms: int) -> None:
        self.page.evaluate(f"window.clock += {ms}; null")

    # --- 準備（画面の部品を通さずに行う） -----------------------------------

    def ready(self, service: str) -> None:
        """そのAIだけを利用可能にする。入力途中の内容は変えない。"""
        # 前の結果を読み込んでいる途中で初期化すると、残りの読み込みが404になり、画面の誤りと区別できない
        self.page.wait(
            "[...document.querySelectorAll('.results :is(img, audio)')]"
            ".every((el) => el.complete ?? el.readyState > 0)",
            message="前の結果の画像と音声を読み込み終える",
        )
        self.server.post("demo/reset")
        self.server.post("ai/start", service=service)
        state = self.server.post("demo/advance", seconds=12)["state"]
        self.caught_up(state)

    def caught_up(self, state: dict[str, Any]) -> None:
        """画面が、その状態かそれより新しい状態を受け取るまで待つ。"""
        self.page.wait(
            "import('/js/store.js').then(({ store: { server } }) =>"
            f" server.instance === '{state['instance']}' && server.sequence >= {state['sequence']})",
            message="画面が最新の状態を受け取る",
        )

    def settle(self) -> None:
        """押した操作の応答を受け取り、その後の処理まで終えるのを待つ。"""
        self.page.wait(
            "import('/js/store.js').then(({ store }) => !store.ui.pending.size)",
            message="操作の応答を受け取る",
        )

    def finish_jobs(self) -> None:
        """受け付けた処理が、すべて終わるところまで進める。"""
        self.server.post("demo/hold", target="jobs", held=False)
        for _ in range(10):
            state = self.server.post("demo/advance", seconds=30)["state"]
            if not state["queue"]["running"] and not state["queue"]["waiting"]:
                self.caught_up(state)
                return
        raise AssertionError("処理が終わりません")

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
    def saved_files(self) -> dict[str, bytes]:
        """選んだ保存先にあるファイルの、名前と中身。`choose_places` の後で使う。"""
        return {name: base64.b64decode(data) for name, data in self.page.evaluate(_SAVED_FILES)}

    @property
    def ai_states(self) -> dict[str, str]:
        """「AI一覧」に見えている、各AIの状態。"""
        pairs = self.page.evaluate(
            "[...document.querySelectorAll('.ai-row')].map((row) =>"
            " [row.querySelector('h2').innerText, row.querySelector('.ai-state .badge').innerText.trim()])"
        )
        return dict(pairs)

    # --- 記録 ---------------------------------------------------------

    def sent(self, command: str) -> list[dict[str, Any]]:
        """この画面が、その操作のために送った内容。古い順。"""
        return [
            json.loads(request["postData"])
            for request in self.requests
            if request["url"] == f"{self.url}api/{command}" and "postData" in request
        ]

    def expect_refusals(self, count: int) -> None:
        """わざと起こした拒否の記録だけは、起きて当然なので除く。数が違えば、送りすぎか送り漏れがある。"""
        self.page.evaluate("null")  # ここまでの記録を受け取る
        kept = [e for e in self.page.events if "status of 409" not in json.dumps(e)]
        refused = len(self.page.events) - len(kept)
        assert refused == count, f"断られた操作は{refused}件（予定は{count}件）"
        self.page.events[:] = kept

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


class PageTest(unittest.TestCase):
    """1つのクラスにつき、Chromeを1つ起動する。"""

    server: AppServer
    chrome: Chrome
    screen: Screen

    @classmethod
    def setUpClass(cls) -> None:
        cls.chrome = Chrome()
        cls.addClassCleanup(cls.chrome.close)
        cls._folder = tempfile.TemporaryDirectory(prefix="runpod-manager-files-")
        cls.addClassCleanup(cls._folder.cleanup)
        cls.folder = Path(cls._folder.name)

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


class BrowserTest(PageTest):
    """デモの画面の試験。1つのクラスにつき、管理画面も1つだけ起動する。"""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.server = AppServer()
        cls.addClassCleanup(cls.server.process.kill)

    @classmethod
    def tearDownClass(cls) -> None:
        code = cls.server.stop()
        assert code == 0, f"終了コード {code}：{cls.server.output}"
        assert not cls.server.record.exists(), "停止用の情報が残っています。"

    def setUp(self) -> None:
        # 前の試験の状態と配色を持ち越さない
        self.server.post("demo/reset")
        self.server.post("appearance", theme="auto")
        self.screen = Screen(self.chrome.new_page(), self.server)
        self.addCleanup(self._finish)
        self.screen.open()
        self.screen.see("起動中のAIはありません")
