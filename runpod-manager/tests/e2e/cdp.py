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
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

BLOCK_EXTERNAL = "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"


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
        self._socket = socket.create_connection((parts.hostname, parts.port), timeout=30)
        self._buffer = b""
        key = base64.b64encode(os.urandom(16)).decode()
        self._socket.sendall(
            (
                f"GET {parts.path} HTTP/1.1\r\nHost: {parts.netloc}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode()
        )
        while b"\r\n\r\n" not in self._buffer:
            self._buffer += self._socket.recv(4096)
        head, self._buffer = self._buffer.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise ConnectionError(head.decode(errors="replace"))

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
        self._socket.sendall(header + mask + masked)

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
                raise ConnectionError("Chromeとの接続が閉じられました。")
            if opcode in (0x0, 0x1, 0x2):
                message += data
                if first & 0x80:
                    return message.decode("utf-8")

    def _read(self, size: int) -> bytes:
        while len(self._buffer) < size:
            chunk = self._socket.recv(65536)
            if not chunk:
                raise ConnectionError("Chromeとの接続が切れました。")
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def close(self) -> None:
        self._socket.close()


class Chrome:
    def __init__(self) -> None:
        path = find_chrome()
        if path is None:
            raise FileNotFoundError("Chromeが見つかりません。")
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
                BLOCK_EXTERNAL,
                "about:blank",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self._port = self._wait_for_port()

    def _wait_for_port(self) -> int:
        file = Path(self._profile) / "DevToolsActivePort"
        for _ in range(200):
            if file.is_file() and (lines := file.read_text().splitlines()):
                return int(lines[0])
            if self._process.poll() is not None:
                break
            time.sleep(0.05)
        raise RuntimeError("Chromeを起動できませんでした。")

    def _ask(self, method: str, path: str) -> dict[str, Any]:
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=10)
        try:
            connection.request(method, path)
            return json.loads(connection.getresponse().read())
        finally:
            connection.close()

    @property
    def version(self) -> str:
        return self._ask("GET", "/json/version")["Browser"]

    def new_page(self) -> "Page":
        return Page(WebSocket(self._ask("PUT", "/json/new?about:blank")["webSocketDebuggerUrl"]))

    def close(self) -> None:
        self._process.terminate()
        try:
            self._process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=10)
        for _ in range(20):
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
}


class Page:
    def __init__(self, connection: WebSocket) -> None:
        self._ws = connection
        self._id = 0
        self.events: list[dict[str, Any]] = []
        for domain in ("Page", "Runtime", "Network", "DOM", "Log"):
            self.call(f"{domain}.enable")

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
        self.call("Page.close")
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

    def goto(self, url: str) -> None:
        self.call("Page.navigate", url=url)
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

    def evaluate(self, expression: str) -> Any:
        result = self.call(
            "Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True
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

    # --- 操作 ---------------------------------------------------------

    def click_at(self, x: float, y: float) -> None:
        for kind in ("mousePressed", "mouseReleased"):
            self.call(
                "Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1
            )

    def press(self, key: str, *, ctrl: bool = False, shift: bool = False) -> None:
        code, text = _KEYS[key]
        modifiers = (2 if ctrl else 0) | (8 if shift else 0)
        common = {
            "key": key,
            "code": "Space" if key == " " else key,
            "windowsVirtualKeyCode": code,
            "modifiers": modifiers,
        }
        down = {**common, "type": "keyDown" if text and not ctrl else "rawKeyDown"}
        if text and not ctrl:
            down["text"] = text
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
