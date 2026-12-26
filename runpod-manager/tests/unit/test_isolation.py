"""初回のコードから、実機や外部のサービスを操作できないことの確認。"""

import ast
import re
import socket
import unittest
from pathlib import Path
from unittest import mock

import runpod_manager
from runpod_manager.backend import simulated
from tests.support import Demo

ROOT = Path(runpod_manager.__file__).resolve().parent
STATIC = ROOT / "static"

# 通信、外部コマンドの実行、動的なコード実行に使えるもの
FORBIDDEN_MODULES = {
    "subprocess", "pty", "ctypes", "multiprocessing", "ssl", "ftplib", "smtplib", "poplib",
    "imaplib", "nntplib", "telnetlib", "xmlrpc", "asyncio", "requests", "httpx", "aiohttp",
    "urllib3", "websockets", "paramiko", "runpod", "huggingface_hub", "torch", "importlib",
    "pickle", "shelve",
}  # fmt: skip
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
FORBIDDEN_ATTRIBUTES = {
    "system", "popen", "startfile", "spawnl", "spawnv", "spawnve", "execv", "execve", "fork",
    "create_connection", "urlopen",
}  # fmt: skip


def sources() -> list[tuple[str, ast.Module]]:
    return [
        (path.relative_to(ROOT).as_posix(), ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(ROOT.rglob("*.py"))
    ]


class PythonCode(unittest.TestCase):
    def imports(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for name, tree in sources():
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    found.setdefault(name, set()).update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    found.setdefault(name, set()).add(node.module or "")
        return found

    def test_no_module_can_reach_outside(self) -> None:
        """通信や外部コマンドに使う部品を読み込まない"""
        for name, modules in self.imports().items():
            for module in modules:
                with self.subTest(file=name, module=module):
                    self.assertNotIn(module.split(".")[0], FORBIDDEN_MODULES)
                    self.assertNotEqual(module, "urllib.request")

    def test_client_is_used_only_to_stop_itself(self) -> None:
        """接続する側の部品は、自分自身の起動確認と終了にだけ使う"""
        for module, allowed in (
            ("http.client", {"web/launcher.py"}),
            ("webbrowser", {"web/launcher.py"}),
            ("socket", {"web/server.py"}),
        ):
            users = {name for name, modules in self.imports().items() if module in modules}
            self.assertEqual(users, allowed)
        launcher = (ROOT / "web/launcher.py").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"HTTPConnection\((\w+)", launcher), ["HOST"])
        self.assertEqual(runpod_manager_host(), "127.0.0.1")

    def test_no_dangerous_calls(self) -> None:
        """文字列をコマンドやコードとして実行しない"""
        for name, tree in sources():
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                with self.subTest(file=name, line=node.lineno):
                    if isinstance(node.func, ast.Name):
                        self.assertNotIn(node.func.id, FORBIDDEN_CALLS)
                    elif isinstance(node.func, ast.Attribute):
                        owner = getattr(node.func.value, "id", "")
                        if owner == "re" and node.func.attr == "compile":
                            continue
                        self.assertNotIn(node.func.attr, FORBIDDEN_ATTRIBUTES)

    def test_simulated_backend_is_the_only_one(self) -> None:
        """接続先は模擬Podだけ。実機用の実装も、切り替える設定もない"""
        folders = {p.name for p in (ROOT / "backend").iterdir() if p.name != "__pycache__"}
        self.assertEqual(folders, {"__init__.py", "base.py", "simulated"})
        self.assertIsInstance(Demo().runtime.backend, simulated.SimulatedBackend)
        text = "".join(p.read_text(encoding="utf-8") for p in ROOT.rglob("*.py"))
        for word in ("os.environ[", "getenv", "api.runpod.io", "rest.runpod.io", "huggingface.co"):
            self.assertNotIn(word, text)

    def test_running_every_feature_opens_no_connection(self) -> None:
        """全機能を動かしても、1度も接続を試みない"""

        def refuse(*args: object) -> None:
            raise AssertionError(f"接続しようとしました：{args[1:]}")

        with (
            mock.patch.object(socket.socket, "connect", refuse),
            mock.patch.object(socket.socket, "connect_ex", refuse),
            mock.patch.object(socket, "getaddrinfo", refuse),
        ):
            for preset in Demo().api.meta()["presets"]:
                demo = Demo()
                demo.run("demo/prepare", preset=preset["id"])
            for service in ("chat", "tts", "image", "music", "score"):
                demo = Demo()
                demo.start(service)
                demo.submit(service)
                demo.wait(20)
                demo.save(*demo.state["unsaved"])
                demo.run("pod/stop", instance=demo.instance, acknowledged=[])
                demo.wait(20)
                self.assertEqual(demo.state["pod"]["state"], "stopped")


def runpod_manager_host() -> str:
    from runpod_manager.web.server import HOST

    return HOST


class ScreenCode(unittest.TestCase):
    def test_no_external_addresses(self) -> None:
        """画面のコードに、外部のアドレスを書かない（SVGの名前空間を除く）"""
        for path in STATIC.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                urls = set(re.findall(r"(?:https?:)?//[\w.-]+\.[a-z]{2,}[^\s'\"<>)]*", text))
                with self.subTest(file=path.name):
                    self.assertLessEqual(urls, {"http://www.w3.org/2000/svg"})

    def test_requests_go_only_to_the_relative_api(self) -> None:
        """通信は、同じサーバーの api/ への要求だけ"""
        callers = {}
        for path in STATIC.rglob("*.js"):
            text = path.read_text(encoding="utf-8")
            found = re.findall(r"fetch\([^,)]*|XMLHttpRequest|WebSocket|EventSource|sendBeacon", text)
            if found:
                callers[path.name] = found
        self.assertEqual(callers, {"api.js": ["fetch(`api/${path}`"]})

    def test_nothing_is_stored_in_the_browser(self) -> None:
        """ブラウザーに情報を保存しない"""
        text = "".join(p.read_text(encoding="utf-8") for p in STATIC.rglob("*.js"))
        for word in ("localStorage", "sessionStorage", "indexedDB", "document.cookie", "innerHTML"):
            self.assertNotIn(word, text)

    def test_preview_urls_are_made_where_they_are_released(self) -> None:
        """プレビュー用のURLを作るのは、使い終えたら解放する previews.js だけ（actions.js は保存用）"""
        uses = {}
        for path in STATIC.rglob("*.js"):
            text = path.read_text(encoding="utf-8")
            if found := re.findall(r"(create|revoke)ObjectURL\(", text):
                uses[path.name] = sorted(found)
        self.assertEqual(uses, {name: ["create", "revoke"] for name in ("previews.js", "actions.js")})

    def test_file_contents_are_never_read(self) -> None:
        """選んだファイルの中身を読み取るコードがない"""
        text = "".join(p.read_text(encoding="utf-8") for p in STATIC.rglob("*.js"))
        for word in ("FileReader", "arrayBuffer(", "FormData", ".stream("):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    unittest.main()
