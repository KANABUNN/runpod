"""手元のPCだけに開くWebサーバーの安全対策。"""

import contextlib
import http.client
import io
import json
import socket
import threading
import unittest
from typing import Any
from unittest import mock

from runpod_manager.demo.runtime import DemoRuntime
from runpod_manager.web.api import Api
from runpod_manager.web.server import HOST, STOP_HEADER, LocalServer, Ticker

TOKEN = "test-stop-token"


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.api = Api(DemoRuntime())
        cls.server = LocalServer(0, cls.api, TOKEN)
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        *,
        raw: bytes | None = None,
    ) -> tuple[int, http.client.HTTPMessage, bytes]:
        connection = http.client.HTTPConnection(HOST, self.server.port, timeout=5)
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        merged = {"Content-Type": "application/json"} if data is not None else {}
        try:
            connection.request(method, path, data, {**merged, **(headers or {})})
            response = connection.getresponse()
            return response.status, response.headers, response.read()
        finally:
            connection.close()

    def code(self, body: bytes) -> str:
        return json.loads(body)["error"]["code"]


class OnlyThisPc(ServerTest):
    def test_listens_only_on_the_loopback_address(self) -> None:
        """待ち受けは127.0.0.1だけ。ほかの機器からは接続できない"""
        self.assertEqual(self.server.socket.getsockname()[0], "127.0.0.1")
        others = {
            info[4][0]
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        } - {"127.0.0.1"}
        for address in others:
            with self.subTest(address="このPCの別のアドレス"), self.assertRaises(OSError):
                socket.create_connection((address, self.server.port), timeout=1).close()

    def test_port_cannot_be_shared(self) -> None:
        """同じポートで2つ目は起動できない"""
        with self.assertRaises(OSError):
            LocalServer(self.server.port, self.api, TOKEN)

    def test_other_host_names_are_refused(self) -> None:
        """別のドメイン名を127.0.0.1へ向けた接続（DNSリバインディング）を断る"""
        for host in ("example.invalid", f"example.invalid:{self.server.port}", "127.0.0.1:1", ""):
            with self.subTest(host=host):
                status, _, body = self.request("GET", "/api/state", headers={"Host": host})
                self.assertEqual((status, self.code(body)), (403, "HOST_NOT_ALLOWED"))
        status, _, _ = self.request(
            "GET", "/api/ping", headers={"Host": f"localhost:{self.server.port}"}
        )
        self.assertEqual(status, 200)

    def test_other_sites_cannot_operate(self) -> None:
        """ほかのサイトを開いたタブからの操作を断る"""
        for headers in (
            {"Origin": "https://example.invalid"},
            {"Origin": "null"},
            {"Origin": f"http://127.0.0.1:{self.server.port + 1}"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site"},
        ):
            with self.subTest(headers=headers):
                status, _, body = self.request("POST", "/api/ai/start", {"service": "chat"}, headers)
                self.assertEqual((status, self.code(body)), (403, "ORIGIN_NOT_ALLOWED"))
        self.assertIsNone(self.api.state()["operation"])


class Background(unittest.TestCase):
    def test_one_error_does_not_end_the_periodic_check(self) -> None:
        """定期判定で1度失敗しても、アイドル停止などの判定を続ける"""
        api = Api(DemoRuntime())
        again = threading.Event()
        results = iter([ValueError("一時的な失敗")])

        def sync() -> None:
            for error in results:
                raise error
            again.set()

        with mock.patch.object(api.runtime, "sync", sync):
            ticker = Ticker(api, interval=0.01)
            with contextlib.redirect_stderr(io.StringIO()) as shown:
                ticker.start()
                self.assertTrue(again.wait(5), "失敗のあと、判定が止まりました")
                ticker.stop()
                ticker.join(5)
        self.assertIn("一時的な失敗", shown.getvalue())


class Requests(ServerTest):
    def test_json_only(self) -> None:
        """フォーム送信など、JSON以外の操作は受け付けない"""
        for content_type in ("application/x-www-form-urlencoded", "text/plain"):
            status, _, _ = self.request(
                "POST", "/api/demo/reset", {}, {"Content-Type": content_type}
            )
            self.assertEqual(status, 415)
        self.assertEqual(self.request("POST", "/api/demo/reset", raw=b"{")[0], 400)
        self.assertEqual(self.request("POST", "/api/demo/reset", raw=b"[]")[0], 400)

    def test_broken_headers_are_refused(self) -> None:
        """長さが数字でない要求や、合言葉に日本語が入った要求も、理由を返して断る"""
        json_type = {"Content-Type": "application/json"}
        self.assertEqual(
            self.request("POST", "/api/demo/reset", headers={**json_type, "Content-Length": "²"})[0],
            400,
        )
        token = "合言葉".encode().decode("latin-1")
        self.assertEqual(
            self.request("POST", "/api/server/stop", {}, {STOP_HEADER: token})[0], 403
        )

    def test_large_bodies_are_refused(self) -> None:
        """ファイルの中身のような大きな送信は、読み込む前に断る"""
        status, _, body = self.request("POST", "/api/files/register", raw=b"x" * 70_000)
        self.assertEqual((status, self.code(body)), (413, "BODY_SIZE"))

    def test_unknown_operations_and_items(self) -> None:
        """決めた操作と項目以外は受け付けない"""
        self.assertEqual(self.request("POST", "/api/shell", {"command": "dir"})[0], 404)
        self.assertEqual(self.request("GET", "/api/shell")[0], 404)
        status, _, body = self.request(
            "POST", "/api/ai/start", {"service": "chat", "command": "dir"}
        )
        self.assertEqual((status, self.code(body)), (400, "INVALID_INPUT"))
        self.assertEqual(
            self.request("POST", "/api/ai/start", {"service": "../../x"})[0], 400
        )
        for method in ("PUT", "DELETE", "PATCH"):
            self.assertEqual(self.request(method, "/api/state")[0], 501)

    def test_only_listed_files_are_served(self) -> None:
        """画面用のファイル以外は返さない"""
        self.assertEqual(self.request("GET", "/")[0], 200)
        for path in (
            "/../pyproject.toml",
            "/..%2f..%2fpyproject.toml",
            "/%2e%2e/web/server.py",
            "/..\\web\\server.py",
            "/static/index.html",
            "/C:/Windows/win.ini",
            "/.runtime/",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0], 404)
        for query in ("id=../../pyproject.toml", "id=model-chat", "id=file-999", "", "id=a&id=b"):
            self.assertIn(self.request("GET", f"/api/files/content?{query}")[0], (400, 404))

    def test_security_headers(self) -> None:
        """外部への通信、埋め込み、保存を禁じるヘッダーを付ける"""
        for path in ("/", "/js/main.js", "/api/state", "/nothing"):
            _, headers, _ = self.request("GET", path)
            policy = headers["Content-Security-Policy"]
            for rule in (
                "default-src 'none'",
                "connect-src 'self'",
                "script-src 'self'",
                "style-src 'self'",
                "form-action 'none'",
                "frame-ancestors 'none'",
            ):
                self.assertIn(rule, policy)
            self.assertNotIn("unsafe", policy)
            self.assertNotIn("http", policy)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertNotIn("Python", headers["Server"])

    def test_download_and_range(self) -> None:
        """日本語名のダウンロードと、音声の途中からの読み込みができる"""
        self.api.command("demo/prepare", {"preset": "unsaved"})
        [output] = self.api.state()["unsaved"]
        status, headers, whole = self.request("GET", f"/api/files/content?id={output}&download")
        self.assertEqual(status, 200)
        self.assertIn("filename*=UTF-8''%E3%83%87%E3%83%A2", headers["Content-Disposition"])
        for value, start, end in (("bytes=0-99", 0, 100), ("bytes=-10", -10, None)):
            status, headers, part = self.request(
                "GET", f"/api/files/content?id={output}", headers={"Range": value}
            )
            self.assertEqual(status, 206)
            self.assertEqual(part, whole[start:end])
        self.api.command("demo/reset", {})

    def test_stop_needs_the_token(self) -> None:
        """終了の操作には、起動したときの合言葉が必要"""
        for headers in ({}, {STOP_HEADER: "wrong"}):
            self.assertEqual(self.request("POST", "/api/server/stop", {}, headers)[0], 403)
        self.assertEqual(self.request("GET", "/api/ping")[0], 200)


if __name__ == "__main__":
    unittest.main()
