"""起動と停止。ここから接続するのは、このPCで動いている自分自身のサーバーだけ。"""

import contextlib
import http.client
import json
import os
import secrets
import signal
import sys
import threading
import time
import webbrowser
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from .. import __version__
from ..modes import MODE_LABELS, Mode, mode_of
from .appearance import Appearance
from .base import BaseApi
from .server import HOST, STOP_HEADER, LocalServer, Ticker

DEFAULT_PORT = 8790
_PROJECT = Path(__file__).resolve().parents[2]
# 停止用の合言葉を置く場所。起動中だけ存在する
RUNTIME_DIR = _PROJECT / ".runtime"
# 画面の配色の選択を残す場所
SETTINGS_DIR = _PROJECT / ".settings"
# 推論サーバーを展開する場所（実モデル用だけ）
WORK_DIR = RUNTIME_DIR / "inference"
# 停止を頼んでから、起動した推論サーバーも終わるまで待つ上限（秒）
_STOP_WAIT = 60.0


@dataclass(frozen=True)
class Connection:
    """実モデル用の画面の接続先。起動の引数だけで決まる。"""

    models: Path | None = None
    work: Path = WORK_DIR
    # 模擬試験の用意がある場所
    rehearsal: Path | None = None


def build_api(mode: Mode, settings_dir: Path, connection: Connection | None = None) -> BaseApi:
    """指定されたモードの部品だけを読み込む。

    デモでは、子プロセスや推論サーバーとの通信を扱う部品を読み込まない。実モデル用では、
    架空の返答を作る部品を読み込まないので、失敗をデモの結果で補うことはない。
    """
    appearance = Appearance(settings_dir)
    if mode is Mode.DEMO:
        from ..demo.runtime import DemoRuntime
        from .api import Api

        return Api(DemoRuntime(), appearance)

    from ..backend.gemma import rehearsal, standard
    from ..live.runtime import GemmaRuntime
    from .gemma_api import GemmaApi

    place = connection or Connection()
    if place.rehearsal is None:
        config = standard(place.models, place.work)
    else:
        config = rehearsal(place.rehearsal, place.models or place.rehearsal / "models", place.work)
    return GemmaApi(GemmaRuntime(config), appearance)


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


def running_mode(port: int) -> Mode | None:
    """そのポートで動いている管理画面のモード。この管理画面でなければ None。"""
    try:
        return mode_of(_request(port, "GET", "/api/ping").get("app"))
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return None


def is_ours(port: int) -> bool:
    return running_mode(port) is not None


def _version(port: int) -> str:
    try:
        return _request(port, "GET", "/api/meta")["version"]
    except (OSError, ValueError, LookupError, TypeError, http.client.HTTPException):
        return "不明"


def _chrome_path() -> str | None:
    places = [
        (os.environ.get(name), r"Google\Chrome\Application\chrome.exe")
        for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
    ]
    for base, rest in places:
        if base and (path := Path(base) / rest).is_file():
            return str(path)
    return None


def open_url(url: str) -> None:
    """Chromeがあれば Chrome で、なければ既定のブラウザーで開く。"""
    chrome = _chrome_path()
    if chrome is None or not webbrowser.BackgroundBrowser(chrome).open(url):
        webbrowser.open(url)


def open_browser(port: int) -> None:
    open_url(_url(port))


def serve(
    port: int,
    *,
    open_page: bool,
    settings_dir: Path = SETTINGS_DIR,
    mode: Mode = Mode.DEMO,
    connection: Connection | None = None,
    port_option: str = "--port",
) -> int:
    """終了を頼まれるまで動かす。`port_option` は、番号を変えるときに案内する項目の名前。"""
    api = build_api(mode, settings_dir, connection)
    token = secrets.token_urlsafe(24)
    try:
        server = LocalServer(port, api, token)
    except OSError as exc:
        api.runtime.close()
        return _already_used(port, mode, exc, open_page=open_page, port_option=port_option)

    RUNTIME_DIR.mkdir(exist_ok=True)
    record = _record(server.port)
    record.write_text(json.dumps({"port": server.port, "token": token}), encoding="utf-8")
    ticker = Ticker(api)
    ticker.start()

    print(f"Runpod 統合管理画面（{_label(mode, connection)}）を起動しました。")
    print(f"  画面： {_url(server.port)}")
    if mode is Mode.GEMMA:
        print("  AIは起動していません。画面の「会話・画像認識」から起動します。")
    print("  終了： このウィンドウで Ctrl+C")
    sys.stdout.flush()
    if open_page:
        open_browser(server.port)
    try:
        _end_on_signal()
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        with _uninterrupted():
            ticker.stop()
            server.server_close()
            # 起動した推論サーバーが終わるまで待つ。停止用の情報は、すべて終わった印として最後に消す
            api.runtime.close()
            record.unlink(missing_ok=True)
    if mode is Mode.DEMO:
        print("管理画面を終了しました。デモの状態は次回の起動時に初期化されます（配色の選択は残ります）。")
    else:
        print("管理画面を終了しました。会話と添付した画像は残りません（配色の選択は残ります）。")
    return 0


def _label(mode: Mode, connection: Connection | None) -> str:
    testing = mode is Mode.GEMMA and connection is not None and connection.rehearsal is not None
    return f"{MODE_LABELS[mode]}・模擬試験" if testing else MODE_LABELS[mode]


def _end_on_signal() -> None:
    """終了の合図（SIGTERM）でも、Ctrl+C と同じ片付けをする。推論サーバーを残さないため。"""
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, signal.default_int_handler)


@contextlib.contextmanager
def _uninterrupted() -> Iterator[None]:
    """片付けの途中で、もう一度 Ctrl+C や終了の合図が来ても、やめない。やめると、推論サーバーが残る。"""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    before = {number: signal.signal(number, signal.SIG_IGN) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for number, handler in before.items():
            signal.signal(number, handler or signal.SIG_DFL)


def _already_used(port: int, mode: Mode, exc: OSError, *, open_page: bool, port_option: str) -> int:
    """ポートを使えなかった。同じ版、同じモードの管理画面が動いているときだけ、それを使う。"""
    running = running_mode(port)
    if running is None:
        print(f"ポート {port} を使えません（{exc}）。", file=sys.stderr)
        print(f"別の番号を指定してください。例： {port_option} {port + 1}", file=sys.stderr)
        return 1
    # 別の版や別のモードの画面を開いて、この指定と取り違えさせないため
    if (version := _version(port)) != __version__:
        print(f"ポート {port} では、別の版（{version}）の管理画面が起動しています。", file=sys.stderr)
        print("その版を、起動したウィンドウで Ctrl+C を押して終了してから、もう一度起動してください。", file=sys.stderr)
        return 1
    if running is not mode:
        print(
            f"ポート {port} では、別のモード（{MODE_LABELS[running]}）の管理画面が起動しています。",
            file=sys.stderr,
        )
        print(
            f"「{MODE_LABELS[mode]}」で起動するには、その画面を終了してから、もう一度起動してください。",
            file=sys.stderr,
        )
        return 1
    print(f"すでに起動しています： {_url(port)}")
    if open_page:
        open_browser(port)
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
    # 片付けがすべて終わると、停止用の情報が消える
    deadline = time.monotonic() + _STOP_WAIT
    while record.exists():
        if time.monotonic() > deadline:
            print("終了を頼みましたが、片付けが終わったことを確かめられません。", file=sys.stderr)
            return 1
        time.sleep(0.1)
    print("管理画面を終了しました。")
    return 0
