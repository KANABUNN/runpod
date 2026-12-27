"""試験の道具の確認。試験環境の問題を、画面や復元処理の不具合と取り違えない。"""

import contextlib
import io
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from tests.e2e.cdp import ChromeUnavailable, Page, WebSocket
from tests.restoring import unreadable
from tests.run_all import MARK, Recorder

ACCEPTED = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
REFUSED = b"HTTP/1.1 403 Forbidden\r\n\r\n"


class BrokenConnection(unittest.TestCase):
    def setUp(self) -> None:
        self.opened: list[socket.socket] = []
        create = socket.create_connection

        def remember(*args: Any, **kwargs: Any) -> socket.socket:
            self.opened.append(create(*args, **kwargs))
            return self.opened[-1]

        replaced = mock.patch.object(socket, "create_connection", remember)
        replaced.start()
        self.addCleanup(replaced.stop)

    def connect(self, *, answer: bytes, force: bool) -> WebSocket:
        """つなぐ途中か、つながったあとで、接続を切る相手につなぐ。"""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.cut = threading.Event()

        def serve() -> None:
            peer, _ = listener.accept()
            with peer:
                # 届いたものを読み残して閉じると、相手には強制的な切断として伝わる（WinError 10054）
                peer.recv(1 if force else 4096)
                if answer:
                    peer.sendall(answer)
                    self.cut.wait(5)

        threading.Thread(target=serve, daemon=True).start()
        return WebSocket(f"ws://127.0.0.1:{listener.getsockname()[1]}/page")

    def test_broken_at_any_moment(self) -> None:
        """Chromeとの接続がいつ切れても、不合格ではなく、試験環境の問題として扱う"""
        for force in (False, True):
            with self.subTest("つなぐ途中", force=force), self.assertRaises(ChromeUnavailable):
                self.connect(answer=b"", force=force)
            with self.subTest("応答を待つ間", force=force):
                connection = self.connect(answer=ACCEPTED, force=force)
                self.addCleanup(connection.close)
                self.cut.set()
                with self.assertRaises(ChromeUnavailable):
                    connection.receive()
            with self.subTest("命令を送るとき", force=force):
                connection = self.connect(answer=ACCEPTED, force=force)
                self.addCleanup(connection.close)
                self.cut.set()
                with self.assertRaises(ChromeUnavailable):
                    for _ in range(200):  # 切れたことが伝わるまで、1件か2件は送れることがある
                        connection.send("{}")
                        time.sleep(0.01)

    def test_nothing_is_left_open(self) -> None:
        """Chromeとの接続が、つなぐ途中や、タブの準備・片付けの途中で切れても、開いた接続を閉じる"""

        def check() -> None:
            self.cut.set()
            self.assertEqual(self.opened[-1].fileno(), -1, "接続を閉じ忘れています")

        for answer in (b"", REFUSED):
            with self.subTest("つなぐ途中", answer=answer):
                with self.assertRaises(ChromeUnavailable):
                    self.connect(answer=answer, force=False)
                check()
        with self.subTest("タブの準備"):
            connection = self.connect(answer=ACCEPTED, force=False)
            self.cut.set()
            with self.assertRaises(ChromeUnavailable):
                Page(connection)
            check()
        with self.subTest("タブの片付け"):
            connection = self.connect(answer=ACCEPTED, force=False)
            with mock.patch.object(Page, "call"):
                page = Page(connection)
            self.cut.set()
            with self.assertRaises(ChromeUnavailable):
                page.close()
            check()


class TakenAway(unittest.TestCase):
    """読み取りの権限を外す部品。"""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="runpod-manager-unit-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "資料"
        self.folder.mkdir()
        self.file = self.folder / "案内.md"
        self.file.write_text("本文", encoding="utf-8")

    def test_other_account_name(self) -> None:
        """環境変数が別のアカウントを指していても、実際に読めなくなる。終わると、元どおりに読める"""
        with mock.patch.dict(os.environ, {"USERNAME": "Guest", "USERDOMAIN": "OTHER-PC"}):
            with unreadable(self.file), self.assertRaises(PermissionError):
                self.file.read_bytes()
            with unreadable(self.folder), self.assertRaises(PermissionError):
                os.listdir(self.folder)
        self.assertEqual([path.read_text(encoding="utf-8") for path in self.folder.iterdir()], ["本文"])

    def test_still_readable(self) -> None:
        """権限を外しても読めてしまうなら、そのまま試験を進めずに、理由を示して対象外にする"""
        without_effect = (mock.patch("tests.restoring.subprocess.run"), mock.patch.object(Path, "chmod"))
        for path in (self.file, self.folder):
            with self.subTest(path=path.name), without_effect[0], without_effect[1]:
                with self.assertRaisesRegex(unittest.SkipTest, "読めてしまう環境"), unreadable(path):
                    raise AssertionError("読めるままなのに、先へ進んでいます")


class Recording(unittest.TestCase):
    def outcome(self, *errors: Exception) -> dict[str, Any]:
        """これらが順に起きた試験が、どう記録されるか。"""

        class Sample(unittest.TestCase):
            def runTest(self) -> None:
                for error in errors:
                    with self.subTest(error=error):
                        raise error

        shown = io.StringIO()
        with contextlib.redirect_stdout(shown):
            Sample().run(Recorder())
        [row] = shown.getvalue().splitlines()
        return json.loads(row.removeprefix(MARK))

    def test_failure_is_not_hidden(self) -> None:
        """1つの試験の中に、対象外や試験環境の問題が混じっても、不合格を隠さない"""
        failed, skipped, blocked = AssertionError("本当の誤り"), unittest.SkipTest("対象外"), ChromeUnavailable("切れた")
        for errors in ((failed, skipped), (skipped, failed), (failed, blocked), (blocked, failed)):
            with self.subTest(errors=errors):
                row = self.outcome(*errors)
                self.assertEqual(row["outcome"], "failed")
                self.assertIn("本当の誤り", row["detail"])
        self.assertEqual(self.outcome(skipped)["outcome"], "skipped")
        self.assertEqual(self.outcome(blocked)["outcome"], "blocked")
        self.assertEqual(self.outcome()["outcome"], "passed")


if __name__ == "__main__":
    unittest.main()
