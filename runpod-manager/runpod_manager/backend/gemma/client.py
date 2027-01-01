"""推論サーバーとの通信。接続する相手は、同じPodの中（127.0.0.1）の、決めたポートだけ。

宛先のアドレスは引数で受け取らない。推論サーバーが知らせる失敗の説明文には、入力の一部が入ることが
あるため、種類と番号だけを取り出し、文は捨てる。
"""

import http.client
import json
import os
import queue
import socket
import threading
from collections.abc import Mapping
from typing import Any

HOST = "127.0.0.1"
_CHUNK = 64 * 1024
# 確認の応答がこれより大きければ、想定した相手ではない
_MAX_ANSWER = 8 * 1024 * 1024
# 返答を受け取る接続を、相手が閉じないまま放っておく上限（秒）。待つ時間そのものは、受け取る側が決める
_ABANDONED = 600.0


class NoAnswer(Exception):
    """つながらない、途中で切れた、または時間内に応答がない。"""


class Refused(Exception):
    """推論サーバーが、番号と種類で断った。"""

    def __init__(self, status: int, kind: str) -> None:
        super().__init__(f"HTTP {status} {kind}")
        self.status = status
        self.kind = kind


def port_is_free(port: int) -> bool:
    """そのポートで待ち受けているものがないか。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            # 閉じた接続の後始末（TIME_WAIT）が残っているだけなら、空いているとみなす
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, port))
        except OSError:
            return False
    return True


def _kind_of(body: bytes) -> str:
    """失敗の種類（invalid_request_error など）だけを取り出す。"""
    try:
        kind = json.loads(body)["error"]["type"]
    except (ValueError, LookupError, TypeError, RecursionError):
        return "unknown"
    return kind if isinstance(kind, str) and kind.isidentifier() else "unknown"


class Client:
    def __init__(self, port: int, key: str) -> None:
        self._port = port
        self._key = key

    def _connect(self, timeout: float) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(HOST, self._port, timeout=timeout)

    def _headers(self, key: str | None = None) -> dict[str, str]:
        # X-Conversation-Id は付けない。付けると、接続を切っても生成が止まらない
        return {
            "Authorization": f"Bearer {self._key if key is None else key}",
            "Content-Type": "application/json",
            "Connection": "close",
        }

    def health(self, timeout: float) -> int | None:
        """`GET /health` の番号。503は読込中、200は準備完了。つながらなければ None。"""
        connection = self._connect(timeout)
        try:
            connection.request("GET", "/health", headers={"Connection": "close"})
            response = connection.getresponse()
            response.read(_CHUNK)
            return response.status
        except (OSError, http.client.HTTPException):
            return None
        finally:
            connection.close()

    def ask(
        self, path: str, body: Mapping[str, Any] | None = None, *, timeout: float, key: str | None = None
    ) -> Any:
        """短い問い合わせ。断られたら `Refused`、応答がなければ `NoAnswer`。"""
        connection = self._connect(timeout)
        try:
            data = None if body is None else json.dumps(body).encode("utf-8")
            connection.request("GET" if data is None else "POST", path, data, self._headers(key))
            response = connection.getresponse()
            answer = response.read(_MAX_ANSWER)
        except (OSError, http.client.HTTPException):
            raise NoAnswer from None
        finally:
            connection.close()
        if response.status != 200:
            raise Refused(response.status, _kind_of(answer))
        try:
            return json.loads(answer)
        except (ValueError, RecursionError):
            raise NoAnswer from None

    def count_tokens(self, body: Mapping[str, Any], timeout: float) -> int:
        """基本指示、定型の区切り、履歴、画像、入力の合計。返答の分は含まない。"""
        wanted = {"model": body["model"], "messages": body["messages"]}
        answer = self.ask("/v1/chat/completions/input_tokens", wanted, timeout=timeout)
        count = answer.get("input_tokens") if isinstance(answer, dict) else None
        if type(count) is not int or count < 0:
            raise NoAnswer
        return count

    def is_idle(self, timeout: float) -> bool:
        """生成の枠が、すべて空いているか。応答には番号と状態だけが入る。"""
        slots = self.ask("/slots", timeout=timeout)
        if not isinstance(slots, list) or not slots:
            raise NoAnswer
        return not any(slot.get("is_processing", True) for slot in slots)

    def reply(self, body: Mapping[str, Any]) -> "ReplyStream":
        """返答を頼み、少しずつ受け取る口を返す。"""
        return ReplyStream(
            self._connect(_ABANDONED), json.dumps(body).encode("utf-8"), self._headers()
        )


class ReplyStream:
    """受け取っている途中の返答。

    通信は別の流れで待つので、受け取る側は、何も届かない間も中断や時間切れに応じられる。
    """

    def __init__(
        self, connection: http.client.HTTPConnection, data: bytes, headers: dict[str, str]
    ) -> None:
        self._connection = connection
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()
        self._aborted = False
        # 届いたもの。最後の None は、相手が閉じたことを表す
        self._arrived: queue.SimpleQueue[bytes | Exception | None] = queue.SimpleQueue()
        threading.Thread(
            target=self._receive, args=(data, headers), name="reply", daemon=True
        ).start()

    def take(self, wait: float) -> bytes | None:
        """届いた分を返す。時間内に何も届かなければ b""、相手が閉じていれば None。"""
        try:
            item = self._arrived.get(timeout=wait)
        except queue.Empty:
            return b""
        if isinstance(item, Exception):
            raise item
        return item

    def abort(self) -> None:
        """接続を切る。推論サーバーは、これを合図に生成を止める。"""
        with self._lock:
            self._aborted = True
            if self._socket is not None:
                try:
                    self._socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # すでに切れている

    def _receive(self, data: bytes, headers: dict[str, str]) -> None:
        response = None
        try:
            self._connection.connect()
            with self._lock:
                # getresponse の後は connection から外れるので、切るために覚えておく
                self._socket = self._connection.sock
                if self._aborted:
                    return
            self._connection.request("POST", "/v1/chat/completions", data, headers)
            response = self._connection.getresponse()
            if response.status != 200:
                kind = _kind_of(response.read(_MAX_ANSWER))
                self._arrived.put(Refused(response.status, kind))
                return
        except (OSError, http.client.HTTPException):
            self._arrived.put(NoAnswer())
        else:
            self._pass_on(response)
        finally:
            with self._lock:
                self._socket = None
                if response is not None:
                    response.close()
                self._connection.close()
            self._arrived.put(None)

    def _pass_on(self, response: http.client.HTTPResponse) -> None:
        try:
            while chunk := response.read1(_CHUNK):
                self._arrived.put(chunk)
        except (OSError, http.client.HTTPException, ValueError):
            pass  # 途中で切れた。最後まで届いたかは、受け取った内容で判断する
