"""実モデル用の画面の試験で使う部品。

本物のモデルの代わりに、模擬の推論サーバー（rehearsal/chat）を動かす。点検、展開、起動、応答の確認は、
本番と同じ処理を通す。接続するのは、このPCの中（127.0.0.1）の、試験ごとに選んだポートだけ。
"""

import contextlib
import shutil
import socket
import struct
import tempfile
import time
import zlib
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from itertools import count
from pathlib import Path
from typing import Any

from rehearsal.chat import behave, build, received
from runpod_manager.backend.gemma import rehearsal
from runpod_manager.core.manager import CommandError
from runpod_manager.live.runtime import GemmaRuntime
from runpod_manager.web.gemma_api import GemmaApi
from runpod_manager.web.server import Ticker

_numbers = count(1)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def other_server(port: int) -> socket.socket:
    """この画面とは関係のない、ほかのサーバー。"""
    server = socket.socket()
    exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
    if exclusive is not None:
        server.setsockopt(socket.SOL_SOCKET, exclusive, 1)
    else:  # ふつうのサーバーと同じく、終わったばかりの通信が残っていても使えるようにする（Linux）
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(8)
    return server


@contextlib.contextmanager
def folder() -> Iterator[Path]:
    """試験ごとの置き場所。子プロセスが閉じ終えるまで、消せないことがある（Windows）。"""
    place = Path(tempfile.mkdtemp(prefix="manager-live-"))
    try:
        yield place
    finally:
        for _ in range(50):
            shutil.rmtree(place, ignore_errors=True)
            if not place.exists():
                break
            time.sleep(0.1)


# --- 画像 ---------------------------------------------------------------


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(color: tuple[int, int, int], width: int = 24, height: int = 16) -> bytes:
    """1色のPNG。圧縮しないので、縦横が同じなら、色が違ってもバイト数は同じになる。"""
    rows = (b"\0" + bytes(color) * width) * height
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(rows, 0))
        + _chunk(b"IEND", b"")
    )


def jpeg(width: int = 64, height: int = 48, *, orientation: int | None = None) -> bytes:
    """形だけを整えたJPEG。絵の中身はない。"""

    def segment(marker: int, body: bytes) -> bytes:
        return bytes((0xFF, marker)) + struct.pack(">H", len(body) + 2) + body

    exif = b""
    if orientation is not None:
        entry = struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0)
        exif = segment(0xE1, b"Exif\0\0MM\0*" + struct.pack(">IH", 8, 1) + entry + bytes(4))
    frame = struct.pack(">BHHB", 8, height, width, 3) + bytes((1, 0x11, 0, 2, 0x11, 0, 3, 0x11, 0))
    return (
        b"\xff\xd8" + exif
        + segment(0xDB, bytes(65))
        + segment(0xC0, frame)
        + segment(0xC4, bytes(17))
        + segment(0xDA, bytes((3, 1, 0, 2, 0, 3, 0, 0, 63, 0)))
        + b"\x12\x34\xff\x00\x56\xff\xd9"
    )  # fmt: skip


def spoken(row: dict[str, Any]) -> list[tuple[str, str]]:
    """推論サーバーに届いた会話を、（話し手、文章）の並びにする。"""
    return [(message["role"], message["text"]) for message in row["messages"]]


# --- 画面の代わり ----------------------------------------------------------


class Live:
    """実モデル用の画面を1つ開いた状態。画面と同じ順に、APIを呼ぶ。"""

    def __init__(self, place: Path, *, waits: dict[str, float] | None = None, **behavior: Any) -> None:
        self.place = place
        self.stage = build(place / "stage", port=free_port(), waits=waits, **behavior)
        self.session = f"session-{next(_numbers)}"
        self._open()

    def _open(self) -> None:
        self.runtime = GemmaRuntime(
            rehearsal(self.stage, self.stage / "models", self.place / "work")
        )
        self.api = GemmaApi(self.runtime)
        # 管理画面と同じく、画面が状態を読まなくても手順を進める
        self._ticker = Ticker(self.api, 0.1)
        self._ticker.start()

    def close(self) -> None:
        self._ticker.stop()
        self.runtime.close()

    def reopen(self) -> None:
        """管理画面だけを起動し直す。モデルの置き場所と一時領域は、そのまま使う。"""
        self.close()
        self._open()

    # --- 操作 ---------------------------------------------------------

    def run(self, command: str, /, **payload: Any) -> dict[str, Any]:
        return self.api.command(command, {"instance": self.api.instance, **payload})

    def refused(self, command: str, /, **payload: Any) -> CommandError:
        try:
            self.run(command, **payload)
        except CommandError as error:
            return error
        raise AssertionError(f"{command} が受け付けられました：{payload}")

    def behave(self, **changes: Any) -> None:
        behave(self.stage, **changes)

    def wait_longer(self, **limits: float) -> None:
        """時間切れを試すために短くした上限を、延ばす。

        直した後のやり直しまで短い上限のままだと、PCが混んでいて代わりのプログラムの起動が遅いだけで、失敗になる。
        """
        backend = self.runtime.backend
        backend.timings = replace(backend.timings, **limits)

    def start(self) -> None:
        self.run("ai/start", service="chat")
        self.until(lambda: self.chat["state"] != "starting" and not self.state["operation"])
        assert self.chat["state"] == "ready", self.failure

    def attach(self, *images: tuple[str, bytes], request: str, session: str | None = None) -> list[str]:
        """画面と同じように、1枚ずつ送る。"""
        return [
            self.api.attach(
                self.about(name, position, request, session), len(data), lambda size, d=data: d[:size]
            )["id"]
            for position, (name, data) in enumerate(images)
        ]

    def about(
        self, name: str, position: int, request: str, session: str | None = None
    ) -> dict[str, Any]:
        return {
            "instance": self.api.instance,
            "session": session or self.session,
            "request_id": request,
            "position": position,
            "name": name,
        }

    def question(
        self, message: str = "", *, images: Sequence[str] = (), request: str | None = None, **values: Any
    ) -> dict[str, Any]:
        """画面が送る、1件の質問。"""
        defaults = {
            f["key"]: "" if f["kind"] == "text" else f["default"]
            for f in self.api.meta()["forms"]["chat"]["fields"]
            if f["kind"] in ("text", "number")
        }
        return {
            "session": self.session,
            "conversation": self.state["workspace"]["conversation"],
            "request_id": request or f"request-{next(_numbers)}",
            "service": "chat",
            "params": {**defaults, "message": message, "images": list(images), **values},
        }

    def send(self, message: str = "", **options: Any) -> str:
        return self.run("jobs/submit", **self.question(message, **options))["data"]["job"]

    def ask(self, message: str = "", **options: Any) -> dict[str, Any]:
        """送って、返答が終わるまで待つ。"""
        return self.finished(self.send(message, **options))

    def ask_with(self, message: str, *images: tuple[str, bytes], **values: Any) -> dict[str, Any]:
        request = f"request-{next(_numbers)}"
        refs = self.attach(*images, request=request)
        return self.ask(message, images=refs, request=request, **values)

    def finished(self, job: str, seconds: float = 20) -> dict[str, Any]:
        self.until(lambda: self.job(job)["status"] not in ("queued", "running"), seconds)
        return self.job(job)

    def end(self, **options: Any) -> None:
        self.run("ai/end", service="chat", **options)
        self.until(lambda: not self.state["operation"])

    def start_over(self) -> None:
        """新しい会話を始め、推論サーバーに届いた内容の控えも空にする。"""
        self.run("chat/new", conversation=self.state["workspace"]["conversation"])
        (self.stage / "requests.jsonl").write_bytes(b"")

    def until(self, done: Callable[[], Any], seconds: float = 20) -> None:
        deadline = time.monotonic() + seconds
        while not done():
            if time.monotonic() > deadline:
                raise AssertionError(f"{seconds:g}秒待っても進みません：{self.chat}、{self.failure}")
            time.sleep(0.02)

    # --- 読み取り -----------------------------------------------------

    @property
    def state(self) -> dict[str, Any]:
        return self.api.state()

    def service(self, name: str) -> dict[str, Any]:
        return next(s for s in self.state["services"] if s["id"] == name)

    @property
    def chat(self) -> dict[str, Any]:
        return self.service("chat")

    @property
    def failure(self) -> dict[str, Any] | None:
        return next(iter(self.state["failures"]), None)

    def job(self, job: str) -> dict[str, Any]:
        return next(j for j in self.state["jobs"] if j["id"] == job)

    @property
    def messages(self) -> list[dict[str, Any]]:
        return self.state["workspace"]["messages"]

    def reply(self, job: str) -> dict[str, Any]:
        return next(m for m in self.messages if m["job"] == job and m["role"] == "assistant")

    @property
    def logs(self) -> list[dict[str, Any]]:
        return self.api.logs()["entries"]

    def received(self, kind: str | None = None) -> list[dict[str, Any]]:
        """推論サーバーに届いた内容。"""
        return received(self.stage, kind)


@contextlib.contextmanager
def live(**options: Any) -> Iterator[Live]:
    """実モデル用の画面を開き、終わったら、起動したものをすべて終わらせる。"""
    with folder() as place:
        screen = Live(place, **options)
        try:
            yield screen
        finally:
            screen.close()
