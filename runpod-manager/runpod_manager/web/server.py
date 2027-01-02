"""手元のPC（127.0.0.1）だけに開くWebサーバー。

外部へ通信する処理は持たない。ブラウザー側にも、ほかの接続先への通信を禁じる
ヘッダー（Content-Security-Policy）を付ける。実モデル用でも、ブラウザーが通信する相手はこの
サーバーだけで、推論サーバーとのやり取りはサーバーの側が行う。
"""

import hmac
import json
import os
import re
import socket
import socketserver
import sys
import threading
import traceback
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ..backend.base import FileContent
from ..core.limits import IMAGES
from ..core.manager import CommandError
from ..modes import APP_IDS
from .base import BaseApi

HOST = "127.0.0.1"
MAX_BODY_BYTES = 64 * 1024
MAX_DISCARD_BYTES = 1024 * 1024
STOP_HEADER = "X-Stop-Token"

# 添付画像だけは、JSONに包まず、そのまま受け取る。大きさの上限は、この経路にだけ別に設ける
ATTACH_PATH = "/api/chat/attachments"
ATTACH_TYPE = "application/octet-stream"
# 上限を超えた画像でも、断った理由が届くよう、ここまでは読み捨てる
MAX_DISCARD_IMAGE = 4 * IMAGES.file_bytes
ATTACH_HEADERS = {
    "X-Instance": "instance",
    "X-Session": "session",
    "X-Request-Id": "request_id",
    "X-Position": "position",
    "X-File-Name": "name",
}

STATIC_DIR = Path(__file__).resolve().parents[1] / "static"

# Windowsでは拡張子の対応がPCの設定で変わることがあるため、ここで決める
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self' blob:; media-src 'self' blob:; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}


def build_static_index() -> dict[str, Path]:
    """配信するファイルの一覧。ここにないパスは返さない。"""
    index = {
        "/" + path.relative_to(STATIC_DIR).as_posix(): path
        for path in STATIC_DIR.rglob("*")
        if path.is_file() and path.suffix in STATIC_TYPES
    }
    index["/"] = STATIC_DIR / "index.html"
    return index


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    # Windowsでは再利用を許すと、同じポートで2つ起動できてしまう
    allow_reuse_address = os.name != "nt"
    allow_reuse_port = False

    def __init__(self, port: int, api: BaseApi, stop_token: str) -> None:
        self.api = api
        # どのモードの画面かを、起動する側と試験が見分けるための名前
        self.app_id = APP_IDS[api.runtime.mode]
        self.stop_token = stop_token
        self.static_index = build_static_index()
        super().__init__((HOST, port), Handler)
        self.port = self.server_address[1]
        self.allowed_hosts = {f"{name}:{self.port}" for name in (HOST, "localhost")}
        self.allowed_origins = {f"http://{host}" for host in self.allowed_hosts}

    def server_bind(self) -> None:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, 1)
        # HTTPServer.server_bind は名前解決のために外部へ問い合わせることがあるため使わない
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = HOST, self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        # 画面を閉じたときなどの切断は異常ではない
        if isinstance(sys.exception(), (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class Ticker(threading.Thread):
    """画面を開いていなくても、アイドル停止などの判定を続ける。"""

    def __init__(self, api: BaseApi, interval: float = 1.0) -> None:
        super().__init__(name="ticker", daemon=True)
        self._api = api
        self._interval = interval
        self._stopped = threading.Event()

    def run(self) -> None:
        while not self._stopped.wait(self._interval):
            try:
                with self._api.runtime.lock:
                    self._api.runtime.sync()
            except Exception:
                # 1度の失敗で、アイドル停止の判定が止まったままになるのを防ぐ
                traceback.print_exc()

    def stop(self) -> None:
        self._stopped.set()


class HttpError(Exception):
    def __init__(self, status: HTTPStatus, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Handler(BaseHTTPRequestHandler):
    server: LocalServer
    protocol_version = "HTTP/1.1"
    timeout = 75

    def version_string(self) -> str:
        return self.server.app_id

    # --- 入口 ---------------------------------------------------------

    def do_GET(self) -> None:
        self._respond(self._get)

    def do_POST(self) -> None:
        self._respond(self._post)

    def _respond(self, handle: Callable[[], None]) -> None:
        length = self.headers.get("Content-Length", "")
        self._unread = int(length) if length.isdecimal() else 0
        try:
            self._check_host()
            handle()
        except HttpError as exc:
            self._discard_body()
            self._send_error(exc.status, exc.code, exc.message)
        except CommandError as exc:
            self._send_error(HTTPStatus(exc.status), exc.code, exc.message, exc.field)

    def _discard_body(self, most: int = MAX_DISCARD_BYTES) -> None:
        """断るときに、届いた内容を読み捨てる。

        残したまま接続を閉じると、断った理由が相手に届かないことがある。
        """
        if self._unread > most:
            self.close_connection = True
        left = min(self._unread, most)
        while left > 0 and (chunk := self.rfile.read(min(left, 65536))):
            left -= len(chunk)
        self._unread = 0

    def log_message(self, format: str, *args: Any) -> None:
        """アクセス記録は出さない。操作の記録は画面の「ログ・復旧」に残る。"""

    # --- 検査 ---------------------------------------------------------

    def _check_host(self) -> None:
        # 別のドメイン名を127.0.0.1へ向けた接続（DNSリバインディング）を断る
        if self.headers.get("Host", "") not in self.server.allowed_hosts:
            self.close_connection = True
            raise HttpError(
                HTTPStatus.FORBIDDEN, "HOST_NOT_ALLOWED", "この接続先名では利用できません。"
            )

    def _check_same_origin(self) -> None:
        """ほかのサイトを開いているタブから操作されないようにする。"""
        origin = self.headers.get("Origin")
        site = self.headers.get("Sec-Fetch-Site")
        if (origin is not None and origin not in self.server.allowed_origins) or (
            site is not None and site not in ("same-origin", "none")
        ):
            self.close_connection = True
            raise HttpError(
                HTTPStatus.FORBIDDEN, "ORIGIN_NOT_ALLOWED", "ほかのサイトからは操作できません。"
            )

    # --- GET ----------------------------------------------------------

    def _get(self) -> None:
        url = urlsplit(self.path)
        api = self.server.api
        match url.path:
            case "/api/ping":
                self._send_json({"app": self.server.app_id})
            case "/api/meta":
                self._send_json(api.meta())
            case "/api/state":
                self._send_json(api.state())
            case "/api/logs":
                self._send_json(api.logs())
            case "/api/files/content":
                self._send_file(api.file(self._query_id(url.query)), url.query)
            case "/api/files/export":
                self._send_file(api.export(self._query_id(url.query)), url.query)
            case path if path.startswith("/api/"):
                raise HttpError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "対応していない操作です。")
            case path:
                self._send_static(path)

    @staticmethod
    def _query_id(query: str) -> str:
        values = parse_qs(query).get("id", [])
        if len(values) != 1:
            raise HttpError(HTTPStatus.BAD_REQUEST, "BAD_REQUEST", "ファイルの指定がありません。")
        return values[0]

    def _send_static(self, path: str) -> None:
        file = self.server.static_index.get(path)
        if file is None:
            raise HttpError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "ページが見つかりません。")
        data = file.read_bytes()
        if file.suffix == ".html":
            data = self.server.api.page(data)
        self._send(HTTPStatus.OK, STATIC_TYPES[file.suffix], data)

    def _send_file(self, content: FileContent, query: str) -> None:
        headers = {"Accept-Ranges": "bytes"}
        if "download" in parse_qs(query, keep_blank_values=True):
            headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(content.name)}"
        data = content.data
        status = HTTPStatus.OK
        span = self._requested_range(len(data))
        if span is not None:
            start, end = span
            headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
            data = data[start : end + 1]
            status = HTTPStatus.PARTIAL_CONTENT
        self._send(status, content.mime, data, headers)

    def _requested_range(self, size: int) -> tuple[int, int] | None:
        """音声の再生位置を動かせるように、1区間の範囲指定にだけ応える。"""
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if match is None or match.groups() == ("", "") or size == 0:
            return None
        first, last = match.groups()
        if first == "":
            start, end = max(0, size - int(last)), size - 1
        else:
            start, end = int(first), min(int(last), size - 1) if last else size - 1
        return (start, end) if start <= end else None

    # --- POST ---------------------------------------------------------

    def _post(self) -> None:
        self._check_same_origin()
        path = urlsplit(self.path).path
        if path == ATTACH_PATH:
            self._receive_image()
            return
        payload = self._read_json()
        if path == "/api/server/stop":
            self._stop_server()
            return
        if not path.startswith("/api/"):
            raise HttpError(HTTPStatus.NOT_FOUND, "NOT_FOUND", "対応していない操作です。")
        self._send_json(self.server.api.command(path.removeprefix("/api/"), payload))

    def _receive_image(self) -> None:
        """添付画像を1枚受け取る。読むのは、宣言された長さが上限に収まると確かめた後だけ。"""
        if self.headers.get_content_type() != ATTACH_TYPE:
            raise HttpError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "BAD_REQUEST", "画像の送り方が正しくありません。"
            )
        about: dict[str, Any] = {
            key: unquote(value)
            for header, key in ATTACH_HEADERS.items()
            if (value := self.headers.get(header)) is not None
        }
        position = about.get("position", "")
        about["position"] = int(position) if re.fullmatch(r"[0-9]", position) else None
        try:
            self._send_json(self.server.api.attach(about, self._unread, self._read_body))
        except CommandError:
            self._discard_body(MAX_DISCARD_IMAGE)
            raise

    def _read_body(self, size: int) -> bytes:
        data = self.rfile.read(size)
        self._unread -= len(data)
        return data

    def _read_json(self) -> Any:
        if self._unread > MAX_BODY_BYTES:
            raise HttpError(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "BODY_SIZE", "送信内容が大きすぎます。"
            )
        body, self._unread = self.rfile.read(self._unread), 0
        if self.headers.get_content_type() != "application/json":
            raise HttpError(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "BAD_REQUEST", "JSON以外は受け付けません。"
            )
        try:
            return json.loads(body)
        # 文字化け、JSONでない文字列、桁の多すぎる数、深すぎる入れ子
        except (ValueError, RecursionError):
            raise HttpError(
                HTTPStatus.BAD_REQUEST, "BAD_REQUEST", "送信内容を読み取れません。"
            ) from None

    def _stop_server(self) -> None:
        token = self.headers.get(STOP_HEADER, "")
        if not hmac.compare_digest(token.encode(), self.server.stop_token.encode()):
            raise HttpError(HTTPStatus.FORBIDDEN, "FORBIDDEN", "停止の確認ができません。")
        self.close_connection = True
        self._send_json({"status": "stopping"})
        threading.Thread(target=self.server.shutdown, daemon=True).start()

    # --- 応答 ---------------------------------------------------------

    def _send_json(self, value: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, "application/json; charset=utf-8", data)

    def _send_error(
        self, status: HTTPStatus, code: str, message: str, field: str | None = None
    ) -> None:
        # field は、入力項目の誤りのときだけ付ける
        extra = {} if field is None else {"field": field}
        self._send_json({"error": {"code": code, "message": message, **extra}}, status)

    def _send(
        self,
        status: HTTPStatus,
        content_type: str,
        data: bytes,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
            self.send_header(name, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
