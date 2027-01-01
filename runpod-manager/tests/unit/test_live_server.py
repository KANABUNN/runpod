"""実モデル用の画面：HTTPの受け口と、起動モードの分離。本物と同じ命令で起動する。"""

import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from urllib.parse import quote

from rehearsal.chat import build, received
from runpod_manager.backend.gemma.client import port_is_free
from runpod_manager.core.limits import IMAGES, MIB
from runpod_manager.web import launcher
from runpod_manager.web.server import ATTACH_PATH, LocalServer
from tests.live import Live, folder, free_port, png

PROJECT = Path(__file__).resolve().parents[2]
RED = png((220, 30, 30))


def call(
    port: int, method: str, path: str, body: bytes | None = None, headers: dict[str, str] | None = None
) -> tuple[int, Any]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        data = response.read()
        kind = response.headers.get_content_type()
        return response.status, json.loads(data) if kind == "application/json" else data
    finally:
        connection.close()


def command(port: int, name: str, **payload: Any) -> tuple[int, Any]:
    body = json.dumps(payload).encode("utf-8")
    return call(port, "POST", f"/api/{name}", body, {"Content-Type": "application/json"})


class OverHttp(unittest.TestCase):
    """起動済みの画面へ、ブラウザーと同じ要求を送る。"""

    @classmethod
    def setUpClass(cls) -> None:
        holder = folder()
        cls.addClassCleanup(holder.__exit__, None, None, None)
        cls.screen = Live(holder.__enter__())
        cls.addClassCleanup(cls.screen.close)
        cls.server = LocalServer(0, cls.screen.api, "停止用")
        cls.port = cls.server.port
        threading.Thread(target=cls.server.serve_forever, args=(0.05,), daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        cls.screen.start()

    def send(self, data: bytes = RED, **changes: str | None) -> tuple[int, Any]:
        headers = {
            "Content-Type": "application/octet-stream",
            "X-Instance": self.screen.api.instance,
            "X-Session": "session",
            "X-Request-Id": self.id().rpartition(".")[2],
            "X-Position": "0",
            "X-File-Name": quote("写真 その1.png"),
            **{name.replace("_", "-"): value for name, value in changes.items()},
        }
        return call(
            self.port, "POST", ATTACH_PATH, data, {k: v for k, v in headers.items() if v is not None}
        )

    def test_received(self) -> None:
        """第4回T07：専用の経路で受け取り、推測できない受付番号だけを返す。転送後の大きさも伝える"""
        status, answer = self.send()
        self.assertEqual(status, 200)
        self.assertEqual(set(answer), {"id", "size", "width", "height", "turned"})
        self.assertRegex(answer["id"], r"^[0-9A-Za-z_-]{43}$")
        self.assertEqual((answer["size"], answer["width"], answer["height"]), (len(RED), 24, 16))

    def test_other_origins(self) -> None:
        """第4回T07：ほかのサイトや、別の接続先名からの画像は、読む前に断る"""
        for headers, code in (
            ({"Origin": "https://example.com"}, "ORIGIN_NOT_ALLOWED"),
            ({"Origin": "http://127.0.0.1:1"}, "ORIGIN_NOT_ALLOWED"),
            ({"Sec_Fetch_Site": "cross-site"}, "ORIGIN_NOT_ALLOWED"),
            ({"Host": "example.com"}, "HOST_NOT_ALLOWED"),
        ):
            with self.subTest(headers):
                status, answer = self.send(**headers)
                self.assertEqual((status, answer["error"]["code"]), (403, code))
        status, _ = self.send(Origin=f"http://127.0.0.1:{self.port}", Sec_Fetch_Site="same-origin")
        self.assertEqual(status, 200)

    def test_who_and_when(self) -> None:
        """第4回T07：起動の識別番号、画面、送信、位置のどれが欠けても、違っても受け取らない"""
        for changes, status in (
            ({"X_Instance": None}, 400),
            ({"X_Instance": "before"}, 409),
            ({"X_Session": None}, 400),
            ({"X_Request_Id": None}, 400),
            ({"X_Request_Id": "x" * 65}, 400),
            ({"X_Position": None}, 400),
            ({"X_Position": "4"}, 400),
            ({"X_Position": "-1"}, 400),
            ({"X_Position": "1.0"}, 400),
            ({"X_File_Name": None}, 400),
            ({"Content_Type": "application/json"}, 415),
            ({"Content_Type": "multipart/form-data"}, 415),
        ):
            with self.subTest(changes):
                found, answer = self.send(**changes)
                self.assertEqual(found, status, answer)
                self.assertTrue(answer["error"]["message"])

    def test_sizes(self) -> None:
        """第4回T07：1枚の上限を超える画像は読まずに断る。ほかの操作の上限（64 KiB）は変わらない"""
        big = RED + bytes(IMAGES.file_bytes - len(RED))
        status, _ = self.send(big)  # ちょうど上限。余分なデータは取り除かれる
        self.assertEqual(status, 200)
        status, answer = self.send(big + b"\0", X_Position="1")
        self.assertEqual((status, answer["error"]["code"]), (413, "TOO_LARGE"))
        self.assertIn("8 MiB", answer["error"]["message"])
        status, answer = self.send(b"", X_Position="1")
        self.assertEqual((status, answer["error"]["field"]), (400, "images"))
        question = self.screen.question("あ" * 30_000)
        status, answer = command(self.port, "jobs/submit", **question)
        self.assertEqual((status, answer["error"]["code"]), (413, "BODY_SIZE"))

    def test_slow_upload(self) -> None:
        """第4回T07：画像が届いている途中でも、状態の取得は待たされない。途中で切れた画像は残さない"""
        store = self.screen.runtime.attachments
        before = store.held_bytes
        with socket.create_connection(("127.0.0.1", self.port), 10) as slow:
            head = (
                f"POST {ATTACH_PATH} HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n"
                f"Content-Type: application/octet-stream\r\nContent-Length: {MIB}\r\n"
                f"X-Instance: {self.screen.api.instance}\r\nX-Session: s\r\nX-Request-Id: slow\r\n"
                "X-Position: 0\r\nX-File-Name: a.png\r\n\r\n"
            )
            slow.sendall(head.encode("ascii") + RED[:100])
            self.screen.until(lambda: store.held_bytes == before + MIB, 5)
            began = time.monotonic()
            self.assertEqual(call(self.port, "GET", "/api/state")[0], 200)
            self.assertLess(time.monotonic() - began, 1)
        self.screen.until(lambda: store.held_bytes == before, 5)

    def test_whole_conversation(self) -> None:
        """第4回T06：画像の転送、質問、返答の取得までを、HTTPだけで行う"""
        _, attached = self.send()
        question = self.screen.question("これは何色ですか", images=[attached["id"]], request="test_whole_conversation")
        question |= {"session": "session", "instance": self.screen.api.instance}
        status, answer = command(self.port, "jobs/submit", **question)
        self.assertEqual(status, 200, answer)
        job = answer["data"]["job"]
        self.screen.finished(job)
        _, state = call(self.port, "GET", "/api/state")
        reply = next(m for m in state["workspace"]["messages"] if m["id"] == f"{job}-a")
        self.assertIn("中央は赤です", reply["text"])
        self.assertEqual((state["mode"], state["rehearsal"]), ("gemma", True))

    def test_page(self) -> None:
        """第4回T02：最初のページから、実モデル用であることが分かり、デモの名前は出ない"""
        _, page = call(self.port, "GET", "/")
        text = page.decode("utf-8")
        self.assertIn('data-mode="gemma"', text)
        self.assertNotIn("デモ", text)


class Manager:
    """`python -m runpod_manager` で起動した管理画面。"""

    def __init__(self, place: Path, *options: str) -> None:
        self.port = free_port()
        self.place = place
        self.process = subprocess.Popen(
            [*self._base(), *options], cwd=PROJECT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        deadline = time.monotonic() + 15
        while not self.answers():
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise AssertionError(self.finish())
            time.sleep(0.05)

    def _base(self) -> list[str]:
        return [
            sys.executable, "-X", "utf8", "-m", "runpod_manager", "--no-open", "--port", str(self.port),
            "--settings-dir", str(self.place / "settings"),
        ]  # fmt: skip

    def answers(self) -> bool:
        try:
            return call(self.port, "GET", "/api/ping")[0] == 200
        except (OSError, http.client.HTTPException):
            return False

    def again(self, *options: str) -> tuple[int, str]:
        """同じポートで、もう一度命令する。"""
        done = subprocess.run(
            [*self._base(), *options], cwd=PROJECT, capture_output=True, encoding="utf-8", timeout=90
        )
        return done.returncode, done.stdout + done.stderr

    def state(self) -> Any:
        return call(self.port, "GET", "/api/state")[1]

    def command(self, name: str, **payload: Any) -> tuple[int, Any]:
        return command(self.port, name, instance=self.state()["instance"], **payload)

    def chat(self) -> str:
        return next(s["state"] for s in self.state()["services"] if s["id"] == "chat")

    def finish(self) -> str:
        """残っていれば終わらせ、表示されたものを返す。"""
        if self.process.poll() is None:
            self.again("--stop")
        try:
            shown, _ = self.process.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            shown, _ = self.process.communicate()
        return shown.decode("utf-8", "replace")


class Modes(unittest.TestCase):
    def setUp(self) -> None:
        holder = folder()
        self.addCleanup(holder.__exit__, None, None, None)
        self.place = holder.__enter__()
        self.inference = free_port()

    def open(self, *options: str) -> Manager:
        manager = Manager(self.place, *options)
        self.addCleanup(manager.finish)
        return manager

    def gemma(self) -> tuple[str, ...]:
        stage = self.place / "stage"
        if not stage.exists():
            build(stage, port=self.inference)
        return ("--mode", "gemma", "--rehearsal", str(stage), "--work-dir", str(self.place / "work"))

    def test_demo_is_the_default(self) -> None:
        """第4回T02：指定しなければデモで動き、要求や画面からモードを変えられない"""
        manager = self.open()
        self.assertEqual(call(manager.port, "GET", "/api/ping")[1], {"app": "runpod-manager-demo"})
        state = manager.state()
        self.assertEqual(state["mode"], "demo")
        self.assertNotIn("conversation", state["workspace"])
        image = {"Content-Type": "application/octet-stream", "X-Instance": state["instance"]}
        self.assertEqual(call(manager.port, "POST", ATTACH_PATH, RED, image)[0], 404)
        for name in ("mode", "chat/new", "chat/attachments/discard"):
            self.assertEqual(manager.command(name, mode="gemma")[0], 404)
        self.assertEqual(call(manager.port, "GET", "/api/state?mode=gemma")[1]["mode"], "demo")
        self.assertEqual(manager.command("ai/start", service="chat", mode="gemma")[0], 400)
        # 推論用の部品は、デモの指定では起動できない
        code, shown = manager.again("--models-dir", str(self.place))
        self.assertEqual(code, 2)
        self.assertIn("--mode gemma のときだけ", shown)

    def test_wrong_mode(self) -> None:
        """第4回T02：別のモードで動いている画面を、指定したモードの画面として開かない"""
        manager = self.open(*self.gemma())
        self.assertEqual(call(manager.port, "GET", "/api/ping")[1], {"app": "runpod-manager-gemma"})
        code, shown = manager.again()
        self.assertEqual(code, 1)
        self.assertIn("別のモード（実モデル用）", shown)
        code, shown = manager.again(*self.gemma())
        self.assertEqual(code, 0)
        self.assertIn("すでに起動しています", shown)
        # 起動しただけでは、AIは動かない
        self.assertEqual(manager.chat(), "stopped")
        self.assertEqual(received(self.place / "stage"), [])
        self.assertIn("AIは起動していません", manager.finish())

    def test_restart(self) -> None:
        """第4回T11：管理画面を終えると推論サーバーも終わり、起動し直してもAIは自動で始まらない"""
        manager = self.open(*self.gemma())
        before = manager.state()["instance"]
        self.assertEqual(manager.command("ai/start", service="chat")[0], 200)
        deadline = time.monotonic() + 20
        while manager.chat() != "ready" and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(manager.chat(), "ready")
        [started] = received(self.place / "stage", "start")
        self.assertFalse(port_is_free(self.inference))
        code, shown = manager.again("--stop")
        self.assertEqual((code, "終了しました" in shown), (0, True))
        # 停止の命令が終わった時点で、推論サーバーもポートも残っていない
        self.assertTrue(port_is_free(self.inference))
        if os.name == "posix":
            with self.assertRaises(ProcessLookupError):
                os.kill(started["pid"], 0)
        manager.finish()

        again = self.open(*self.gemma())
        self.assertEqual(again.chat(), "stopped")
        self.assertEqual(len(received(self.place / "stage", "start")), 1)
        status, answer = command(again.port, "ai/start", instance=before, service="chat")
        self.assertEqual((status, answer["error"]["code"]), (409, "RESET"))

    @unittest.skipIf(os.name == "nt", "WindowsにはSIGTERMがないため")
    def test_terminated(self) -> None:
        """第4回T11：終了の合図（SIGTERM）でも、推論サーバーを残さない"""
        manager = self.open(*self.gemma())
        manager.command("ai/start", service="chat")
        deadline = time.monotonic() + 20
        while manager.chat() != "ready" and time.monotonic() < deadline:
            time.sleep(0.05)
        manager.process.terminate()
        self.assertEqual(manager.process.wait(20), 0)
        self.assertTrue(port_is_free(self.inference))

    @unittest.skipIf(os.name == "nt", "WindowsにはSIGTERMがないため")
    def test_terminated_again_and_again(self) -> None:
        """第4回T11：片付けの途中で、終了の合図が何度来ても、終わりにくい推論サーバーを残さない"""
        build(self.place / "stage", port=self.inference, ignore_stop=True)
        manager = self.open(*self.gemma())
        manager.command("ai/start", service="chat")
        deadline = time.monotonic() + 20
        while manager.chat() != "ready" and time.monotonic() < deadline:
            time.sleep(0.05)
        for number in (signal.SIGTERM, signal.SIGINT, signal.SIGTERM):
            manager.process.send_signal(number)
            time.sleep(0.5)
        self.assertIsNone(manager.process.poll(), "片付けを待たずに終わっています")
        self.assertEqual(manager.process.wait(20), 0)
        self.assertTrue(port_is_free(self.inference))

    def test_cleaning_up_is_not_interrupted(self) -> None:
        """第4回T11：片付けの間だけ、Ctrl+C や終了の合図を聞き流す。終われば元に戻る"""
        names = (signal.SIGINT, signal.SIGTERM)
        before = [signal.getsignal(name) for name in names]
        done = []
        with launcher._uninterrupted():
            signal.raise_signal(signal.SIGINT)
            done.append("片付け")
        self.assertEqual(done, ["片付け"])
        self.assertEqual([signal.getsignal(name) for name in names], before)
        with self.assertRaises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGINT)


if __name__ == "__main__":
    unittest.main()
