"""起動と停止。接続するのは、このPCで動いている自分自身のサーバーだけ。"""

import http.client
import json
import os
import secrets
import sys
import webbrowser
from pathlib import Path

from ..demo.runtime import DemoRuntime
from .api import Api
from .server import APP_ID, HOST, STOP_HEADER, LocalServer, Ticker

DEFAULT_PORT = 8790
# 停止用の合言葉を置く場所。起動中だけ存在する
RUNTIME_DIR = Path(__file__).resolve().parents[2] / ".runtime"


def _record(port: int) -> Path:
    return RUNTIME_DIR / f"server-{port}.json"


def _url(port: int) -> str:
    return f"http://{HOST}:{port}/"


def _request(port: int, method: str, path: str, headers: dict[str, str] | None = None) -> dict:
    connection = http.client.HTTPConnection(HOST, port, timeout=3)
    try:
        body = "{}" if method == "POST" else None
        connection.request(
            method, path, body, {"Content-Type": "application/json", **(headers or {})}
        )
        return json.loads(connection.getresponse().read())
    finally:
        connection.close()


def is_ours(port: int) -> bool:
    try:
        return _request(port, "GET", "/api/ping").get("app") == APP_ID
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False


def _chrome_path() -> str | None:
    places = [
        (os.environ.get(name), r"Google\Chrome\Application\chrome.exe")
        for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
    ]
    for base, rest in places:
        if base and (path := Path(base) / rest).is_file():
            return str(path)
    return None


def open_browser(port: int) -> None:
    """Chromeがあれば Chrome で、なければ既定のブラウザーで開く。"""
    chrome = _chrome_path()
    if chrome is None or not webbrowser.BackgroundBrowser(chrome).open(_url(port)):
        webbrowser.open(_url(port))


def serve(port: int, *, open_page: bool) -> int:
    api = Api(DemoRuntime())
    token = secrets.token_urlsafe(24)
    try:
        server = LocalServer(port, api, token)
    except OSError as exc:
        if is_ours(port):
            print(f"すでに起動しています： {_url(port)}")
            if open_page:
                open_browser(port)
            return 0
        print(f"ポート {port} を使えません（{exc}）。", file=sys.stderr)
        print(f"別の番号を指定してください。例： --port {port + 1}", file=sys.stderr)
        return 1

    RUNTIME_DIR.mkdir(exist_ok=True)
    record = _record(server.port)
    record.write_text(json.dumps({"port": server.port, "token": token}), encoding="utf-8")
    ticker = Ticker(api)
    ticker.start()

    print("Runpod 統合管理画面（デモ・実機未接続）を起動しました。")
    print(f"  画面： {_url(server.port)}")
    print("  終了： このウィンドウで Ctrl+C")
    sys.stdout.flush()
    if open_page:
        open_browser(server.port)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        ticker.stop()
        server.server_close()
        record.unlink(missing_ok=True)
    print("管理画面を終了しました。デモの状態は次回の起動時に初期化されます。")
    return 0


def stop(port: int) -> int:
    record = _record(port)
    if not is_ours(port):
        record.unlink(missing_ok=True)
        print(f"ポート {port} では起動していません。")
        return 0
    try:
        token = json.loads(record.read_text(encoding="utf-8"))["token"]
    except (OSError, ValueError, KeyError):
        print("停止用の情報がありません。起動したウィンドウで Ctrl+C を押してください。", file=sys.stderr)
        return 1
    if _request(port, "POST", "/api/server/stop", {STOP_HEADER: token}).get("status") != "stopping":
        print("停止できませんでした。起動したウィンドウで Ctrl+C を押してください。", file=sys.stderr)
        return 1
    print("管理画面を終了しました。")
    return 0
