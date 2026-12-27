"""手元のChromeを自動操作する最小限の部品（DevTools Protocol、標準ライブラリのみ）。

専用の一時プロフィールで画面を出さずに起動するため、普段使いのChromeには影響しない。
127.0.0.1 以外の名前解決を止めた状態で動かし、外部へ通信しようとすると失敗する。
"""

import base64
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import SplitResult, urlsplit

BLOCK_EXTERNAL = "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"
START_SECONDS = 30


class ChromeUnavailable(RuntimeError):
    """Chromeを起動できない、接続が切れたなど、画面の良し悪しとは別の、試験環境の問題。"""


def find_chrome() -> str | None:
    places = [
        Path(base) / r"Google\Chrome\Application\chrome.exe"
        for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
        if (base := os.environ.get(name))
    ]
    for path in places:
        if path.is_file():
            return str(path)
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        if found := shutil.which(name):
            return found
    return None


class WebSocket:
    def __init__(self, url: str) -> None:
        parts = urlsplit(url)
        assert parts.hostname and parts.port
        try:
            self._socket = socket.create_connection((parts.hostname, parts.port), timeout=30)
        except OSError as error:
            raise ChromeUnavailable(f"Chromeの操作用の接続を開けません：{error}") from error
        self._buffer = b""
        try:
            self._shake_hands(parts)
        except BaseException:
            self.close()  # つながりきらなかったときも、開いた接続を残さない
            raise

    def _shake_hands(self, parts: SplitResult) -> None:
        key = base64.b64encode(os.urandom(16)).decode()
        self._write(
            (
                f"GET {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        while b"\r\n\r\n" not in self._buffer:
            self._fill()
        head, self._buffer = self._buffer.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ChromeUnavailable(f"Chromeが操作用の接続を断りました：{head.decode(errors='replace')}")

    def send(self, text: str) -> None:
        data = text.encode("utf-8")
        size = len(data)
        if size < 126:
            header = struct.pack("!BB", 0x81, 0x80 | size)
        elif size < 65536:
            header = struct.pack("!BBH", 0x81, 0x80 | 126, size)
        else:
            header = struct.pack("!BBQ", 0x81, 0x80 | 127, size)
        mask = os.urandom(4)
        repeated = (mask * (size // 4 + 1))[:size]
        masked = (int.from_bytes(data) ^ int.from_bytes(repeated)).to_bytes(size)
        self._write(header + mask + masked)

    def receive(self) -> str:
        message = b""
        while True:
            first, second = self._read(2)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack("!H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack("!Q", self._read(8))[0]
            data = self._read(size)
            opcode = first & 0x0F
            if opcode == 0x8:
                raise ChromeUnavailable("Chromeが操作用の接続を閉じました。")
            if opcode in (0x0, 0x1, 0x2):
                message += data
                if first & 0x80:
                    return message.decode("utf-8")

    def _read(self, size: int) -> bytes:
        while len(self._buffer) < size:
            self._fill()
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    # 送るときも受けるときも、切れたら ChromeUnavailable にする。画面の不具合と取り違えないため

    def _write(self, data: bytes) -> None:
        try:
            self._socket.sendall(data)
        except OSError as error:
            raise ChromeUnavailable(f"Chromeへ命令を送れません：{error}") from error

    def _fill(self) -> None:
        try:
            chunk = self._socket.recv(65536)
        except OSError as error:
            raise ChromeUnavailable(f"Chromeからの応答がありません：{error}") from error
        if not chunk:
            raise ChromeUnavailable("Chromeとの接続が切れました。")
        self._buffer += chunk

    def close(self) -> None:
        self._socket.close()


class Chrome:
    def __init__(self) -> None:
        path = find_chrome()
        if path is None:
            raise ChromeUnavailable("このPCにChromeが見つかりません。")
        extra = []
        if sys.platform == "linux":
            extra.append("--disable-dev-shm-usage")  # コンテナーでは共有メモリーが足りないことがある
            if os.geteuid() == 0:
                extra.append("--no-sandbox")  # 管理者で動かすと、これがないと起動しない
        self._profile = tempfile.mkdtemp(prefix="runpod-manager-e2e-")
        self._process = subprocess.Popen(
            [
                path,
                "--headless=new",
                "--remote-debugging-port=0",
                f"--user-data-dir={self._profile}",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-background-networking",
                "--disable-component-update",
                "--disable-sync",
                "--force-device-scale-factor=1",
                "--lang=ja",
                "--no-proxy-server",
                BLOCK_EXTERNAL,
                *extra,
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            self._port = self._wait_for_port()
        except BaseException:
            self.close()  # 何で止まっても、起動したChromeを残さない
            raise

    def _wait_for_port(self) -> int:
        file = Path(self._profile) / "DevToolsActivePort"
        end = time.monotonic() + START_SECONDS
        while time.monotonic() < end:
            try:
                lines = file.read_text().splitlines()
            except (FileNotFoundError, PermissionError):
                lines = []  # まだない。Windowsでは、Chromeが書いている間も開けない
            if lines:
                return int(lines[0])
            if (code := self._process.poll()) is not None:
                raise ChromeUnavailable(f"Chromeが起動の途中で終了しました（終了コード {code}）。")
            time.sleep(0.05)
        raise ChromeUnavailable(f"Chromeが{START_SECONDS}秒以内に起動しませんでした。")

    def _ask(self, method: str, path: str) -> dict[str, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        try:
            connection.request(method, path)
            return json.loads(connection.getresponse().read())
        except (OSError, http.client.HTTPException) as error:
            raise ChromeUnavailable(f"起動したChromeに接続できません：{error}") from error
        finally:
            connection.close()

    @property
    def version(self) -> str:
        return self._ask("GET", "/json/version")["Browser"]

    def new_page(self) -> "Page":
        return Page(WebSocket(self._ask("PUT", "/json/new?about:blank")["webSocketDebuggerUrl"]))

    def exit_code(self) -> int | None:
        """終了していれば、その終了コード。接続が切れた直後は、終了するまで少し間があるので待つ。"""
        try:
            return self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> None:
        self._process.terminate()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=10)
        # Chromeの記録係は、本体が終わったあとも、少しの間ファイルを書いている
        for _ in range(100):
            shutil.rmtree(self._profile, ignore_errors=True)
            if not os.path.exists(self._profile):
                break
            time.sleep(0.1)

    def __enter__(self) -> "Chrome":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class PageError(AssertionError):
    pass


_KEYS = {
    "Enter": (13, "\r"),
    "Tab": (9, ""),
    "Escape": (27, ""),
    " ": (32, " "),
    "ArrowDown": (40, ""),
    "ArrowUp": (38, ""),
    "ArrowRight": (39, ""),
    "ArrowLeft": (37, ""),
    "Backspace": (8, ""),
    "a": (65, "a"),
    "s": (83, "s"),
}


class Page:
    def __init__(self, connection: WebSocket) -> None:
        self._ws = connection
        self._id = 0
        self.events: list[dict[str, Any]] = []
        try:
            for domain in ("Page", "Runtime", "Network", "DOM", "Log"):
                self.call(f"{domain}.enable")
        except BaseException:
            connection.close()
            raise

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self._id += 1
        self._ws.send(json.dumps({"id": self._id, "method": method, "params": params}))
        while True:
            message = json.loads(self._ws.receive())
            if message.get("id") == self._id:
                if "error" in message:
                    raise PageError(f"{method}: {message['error']}")
                return message["result"]
            self.events.append(message)

    def close(self) -> None:
        try:
            self.call("Page.close")
        finally:
            self._ws.close()

    # --- 表示 ---------------------------------------------------------

    def viewport(self, width: int, height: int, *, mobile: bool = False, scale: float = 1) -> None:
        self.call(
            "Emulation.setDeviceMetricsOverride",
            width=width,
            height=height,
            deviceScaleFactor=scale,
            mobile=mobile,
        )
        self.call("Emulation.setTouchEmulationEnabled", enabled=mobile)

    def color_scheme(self, value: str) -> None:
        self.call(
            "Emulation.setEmulatedMedia",
            features=[{"name": "prefers-color-scheme", "value": value}],
        )
        self.wait(f"matchMedia('(prefers-color-scheme: {value})').matches")

    def goto(self, url: str) -> None:
        if problem := self.call("Page.navigate", url=url).get("errorText"):
            raise PageError(f"{url} を開けません：{problem}")
        self.wait("document.readyState === 'complete'")

    def reload(self) -> None:
        self.evaluate("window.__beforeReload = true")
        self.call("Page.reload")
        self.wait("!window.__beforeReload && document.readyState === 'complete'")

    def set_content(self, html: str) -> None:
        tree = self.call("Page.getFrameTree")
        self.call("Page.setDocumentContent", frameId=tree["frameTree"]["frame"]["id"], html=html)

    def screenshot(self, path: Path, *, full: bool = False) -> None:
        options: dict[str, Any] = {"format": "png"}
        self.call("Emulation.setScrollbarsHidden", hidden=full)
        if full:
            size = self.call("Page.getLayoutMetrics")["cssContentSize"]
            options |= {
                "captureBeyondViewport": True,
                "clip": {"x": 0, "y": 0, "width": size["width"], "height": size["height"], "scale": 1},
            }
        path.write_bytes(base64.b64decode(self.call("Page.captureScreenshot", **options)["data"]))

    # --- 読み取り -----------------------------------------------------

    def evaluate(self, expression: str, *, gesture: bool = False) -> Any:
        """`gesture` は、利用者が操作した直後にしか使えない機能を呼ぶとき。"""
        result = self.call(
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=True,
            userGesture=gesture,
        )
        if "exceptionDetails" in result:
            raise PageError(json.dumps(result["exceptionDetails"], ensure_ascii=False)[:800])
        return result["result"].get("value")

    def wait(self, condition: str, *, timeout: float = 15, message: str = "") -> Any:
        """条件式が真になるまで待つ。"""
        end = time.monotonic() + timeout
        # 要素そのものは受け取れないため、見つかったことだけを返す
        expression = f"((value) => value instanceof Node || value)({condition})"
        while time.monotonic() < end:
            try:
                if value := self.evaluate(expression):
                    return value
            except PageError:
                pass  # 読み込みの途中
            time.sleep(0.05)
        raise PageError(f"{timeout:g}秒待っても条件を満たしません：{message or condition}")

    def spoken(self, selector: str) -> list[dict[str, str]]:
        """読み上げソフトに伝わる、部品の種類・名前・説明。"""
        document = self.call("DOM.getDocument")["root"]["nodeId"]
        node = self.call("DOM.querySelector", nodeId=document, selector=selector)["nodeId"]
        if not node:
            raise PageError(f"見つかりません：{selector}")
        nodes = self.call("Accessibility.queryAXTree", nodeId=node)["nodes"]
        return [
            {part: str(n.get(part, {}).get("value", "")) for part in ("role", "name", "description")}
            for n in nodes
            if not n["ignored"]
        ]

    # --- 操作 ---------------------------------------------------------

    def click_at(self, x: float, y: float, held: Callable[[], None] | None = None, *, count: int = 1) -> None:
        """`held` は、ボタンを押してから離すまでの間に起こすこと。`count` は、続けて押した回数。"""
        mouse = {"x": x, "y": y, "button": "left", "clickCount": count}
        self.call("Input.dispatchMouseEvent", type="mousePressed", **mouse)
        if held:
            held()
        self.call("Input.dispatchMouseEvent", type="mouseReleased", **mouse)

    def tap_at(self, x: float, y: float) -> None:
        """指で触れる。`viewport(..., mobile=True)` のときだけ使える。"""
        self.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y}])
        self.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])

    def press(self, key: str, *, ctrl: bool = False, shift: bool = False) -> None:
        code, text = _KEYS[key]
        modifiers = (2 if ctrl else 0) | (8 if shift else 0)
        common = {
            "key": key,
            "code": {" ": "Space", "a": "KeyA", "s": "KeyS"}.get(key, key),
            "windowsVirtualKeyCode": code,
            "modifiers": modifiers,
        }
        down = {**common, "type": "keyDown" if text and not ctrl else "rawKeyDown"}
        if text and not ctrl:
            down["text"] = text
        if key == "a" and ctrl:
            down["commands"] = ["selectAll"]
        self.call("Input.dispatchKeyEvent", **down)
        self.call("Input.dispatchKeyEvent", **common, type="keyUp")

    def insert_text(self, text: str) -> None:
        self.call("Input.insertText", text=text)

    def downloads_to(self, folder: Path) -> None:
        self.call("Page.setDownloadBehavior", behavior="allow", downloadPath=str(folder))

    def set_files(self, selector: str, files: list[Path]) -> None:
        document = self.call("DOM.getDocument")["root"]["nodeId"]
        node = self.call("DOM.querySelector", nodeId=document, selector=selector)["nodeId"]
        if not node:
            raise PageError(f"ファイル選択欄がありません：{selector}")
        self.call("DOM.setFileInputFiles", nodeId=node, files=[str(f) for f in files])


# --- 試験環境の確認 ----------------------------------------------------


class _Probe(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<!doctype html><title>probe</title><script>window.ready = 1 + 1</script>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_: Any) -> None:
        pass


class _ProbeServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        # 確かめ終えてChromeを閉じると、つないだままの接続が切れる。異常ではないので、記録に混ぜない
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


def environment_problem() -> str | None:
    """この環境で画面の試験ができない理由。できるなら None。

    管理画面とは関係のない小さなページだけを使う。ここで失敗すれば試験環境の問題、
    ここを通ってから失敗すれば、画面か試験の問題だと切り分けられる。
    """
    with _ProbeServer(("127.0.0.1", 0), _Probe) as server:
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            with Chrome() as chrome:
                try:
                    page = chrome.new_page()
                    page.goto(f"http://127.0.0.1:{server.server_port}/")
                    page.wait("window.ready === 2", timeout=10, message="JavaScriptが動く")
                    enough = "CSS.supports('color', 'light-dark(red, blue)') && 'popover' in HTMLElement.prototype"
                    if not page.evaluate(enough):
                        return f"{chrome.version} は古く、この画面に必要な機能がありません（123以降が必要）。"
                except ChromeUnavailable as error:
                    # Chromeが落ちたのか、接続だけが切られたのかで、調べる場所が変わる
                    code = chrome.exit_code()
                    state = "動いていました" if code is None else f"終了していました（終了コード {code}）"
                    return f"{error}　このとき、Chromeは{state}。"
        except (ChromeUnavailable, PageError) as error:
            return str(error)
        finally:
            server.shutdown()
    return None


if __name__ == "__main__":
    print(environment_problem() or "Chromeを使う試験を実行できる環境です。")
