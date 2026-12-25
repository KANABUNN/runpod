"""試験の道具の確認。Chromeとの接続が切れたことを、画面の不具合と取り違えない。"""

import socket
import threading
import time
import unittest

from tests.e2e.cdp import ChromeUnavailable, WebSocket

ACCEPTED = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"


class BrokenConnection(unittest.TestCase):
    def connect(self, *, accept: bool, force: bool) -> WebSocket:
        """つなぐ途中か、つながったあとで、接続を切る相手につなぐ。"""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        self.cut = threading.Event()

        def answer() -> None:
            peer, _ = listener.accept()
            with peer:
                # 届いたものを読み残して閉じると、相手には強制的な切断として伝わる（WinError 10054）
                peer.recv(1 if force else 4096)
                if accept:
                    peer.sendall(ACCEPTED)
                    self.cut.wait(5)

        threading.Thread(target=answer, daemon=True).start()
        return WebSocket(f"ws://127.0.0.1:{listener.getsockname()[1]}/page")

    def test_broken_at_any_moment(self) -> None:
        """Chromeとの接続がいつ切れても、不合格ではなく、試験環境の問題として扱う"""
        for force in (False, True):
            with self.subTest("つなぐ途中", force=force), self.assertRaises(ChromeUnavailable):
                self.connect(accept=False, force=force)
            with self.subTest("応答を待つ間", force=force):
                connection = self.connect(accept=True, force=force)
                self.addCleanup(connection.close)
                self.cut.set()
                with self.assertRaises(ChromeUnavailable):
                    connection.receive()
            with self.subTest("命令を送るとき", force=force):
                connection = self.connect(accept=True, force=force)
                self.addCleanup(connection.close)
                self.cut.set()
                with self.assertRaises(ChromeUnavailable):
                    for _ in range(200):  # 切れたことが伝わるまで、1件か2件は送れることがある
                        connection.send("{}")
                        time.sleep(0.01)


if __name__ == "__main__":
    unittest.main()
