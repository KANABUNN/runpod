"""決めた相手のほかには、接続も、命令の実行もできないことの確認。

デモは、どこにも接続せず、外のプログラムも動かさない。実モデル用は、同じPodの中（127.0.0.1）の
推論サーバーとだけ通信し、その推論サーバーと nvidia-smi だけを動かす。コードの検査では、使ってよい
部品をファイルごとに決め、広い範囲を検査から外さない。動作の検査では、実際に全機能を動かして確かめる。
"""

import ast
import re
import socket
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import model_lock
import runpod_manager
from runpod_manager.backend import simulated
from runpod_manager.backend.gemma import client, config, standard
from tests.live import live, png
from tests.support import Demo

ROOT = Path(runpod_manager.__file__).resolve().parent
LOCK = Path(model_lock.__file__).resolve().parent
STATIC = ROOT / "static"

# 通信、外部コマンドの実行、動的なコード実行に使えるもの
FORBIDDEN_MODULES = {
    "subprocess", "pty", "ctypes", "multiprocessing", "ssl", "ftplib", "smtplib", "poplib",
    "imaplib", "nntplib", "telnetlib", "xmlrpc", "asyncio", "requests", "httpx", "aiohttp",
    "urllib3", "websockets", "paramiko", "runpod", "huggingface_hub", "torch", "importlib",
    "pickle", "shelve",
}  # fmt: skip
# 使ってよい部品と、それを使うファイル。ここに書いた組み合わせだけを許す
ALLOWED_USERS = {
    # 推論サーバーと nvidia-smi を動かす
    "subprocess": {"backend/gemma/process.py"},
    # 自分自身の起動確認と終了。推論サーバーとの通信
    "http.client": {"web/launcher.py", "backend/gemma/client.py"},
    "webbrowser": {"web/launcher.py"},
    "socket": {"web/server.py", "backend/gemma/client.py"},
}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
FORBIDDEN_ATTRIBUTES = {
    "system", "popen", "startfile", "spawnl", "spawnv", "spawnve", "execv", "execve", "fork",
    "create_connection", "urlopen",
}  # fmt: skip


def sources() -> list[tuple[str, ast.Module]]:
    return [
        (path.relative_to(root).as_posix(), ast.parse(path.read_text(encoding="utf-8")))
        for root in (ROOT, LOCK)
        for path in sorted(root.rglob("*.py"))
    ]


def calls(name: str) -> list[tuple[str, ast.Call]]:
    """`name` という名前の関数やメソッドを呼んでいる場所。"""
    return [
        (file, node)
        for file, tree in sources()
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and name in (getattr(node.func, "id", None), getattr(node.func, "attr", None))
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
        """通信や外部コマンドに使う部品は、決めたファイルだけが読み込む"""
        for name, modules in self.imports().items():
            for module in modules:
                if name in ALLOWED_USERS.get(module, ()):
                    continue
                with self.subTest(file=name, module=module):
                    self.assertNotIn(module, ALLOWED_USERS)
                    self.assertNotIn(module.split(".")[0], FORBIDDEN_MODULES)
                    self.assertNotEqual(module, "urllib.request")
        for module, allowed in ALLOWED_USERS.items():
            users = {name for name, modules in self.imports().items() if module in modules}
            with self.subTest(module=module):
                self.assertEqual(users, allowed)

    def test_client_goes_only_to_this_machine(self) -> None:
        """接続する相手は、127.0.0.1 だけ。宛先を、引数や設定から変えられない"""
        for file in ALLOWED_USERS["http.client"]:
            text = (ROOT / file).read_text(encoding="utf-8")
            with self.subTest(file):
                self.assertEqual(re.findall(r"HTTPConnection\((\w+)", text), ["HOST"])
        self.assertEqual({client.HOST, runpod_manager_host()}, {"127.0.0.1"})
        # 接続先の指定を伴う呼び出しは、ほかにない
        self.assertEqual([file for file, call in calls("connect") if call.args], [])
        self.assertEqual([ast.unparse(call.args[0]) for _, call in calls("bind")], ["(HOST, port)"])

    def test_only_two_programs_can_be_run(self) -> None:
        """動かせるのは、推論サーバーと nvidia-smi だけ。シェルは通さない"""
        made = [*calls("Popen"), *calls("run")]
        made = [(file, call) for file, call in made if getattr(call.func.value, "id", "") == "subprocess"]  # type: ignore[attr-defined]
        self.assertEqual(
            sorted((file, call.func.attr, ast.unparse(call.args[0])) for file, call in made),  # type: ignore[attr-defined]
            [("backend/gemma/process.py", kind, "command") for kind in ("Popen", "run")],
        )
        for _, call in made:
            self.assertNotIn("shell", [keyword.arg for keyword in call.keywords])
        # その2つの口を使う場所も、1か所ずつ
        self.assertEqual([file for file, _ in calls("Child")], ["backend/gemma/supervisor.py"])
        self.assertEqual([file for file, _ in calls("read_once")], [])
        self.assertIn("= read_once", (ROOT / "backend/gemma/gpu.py").read_text(encoding="utf-8"))
        here = Path("/workspace/models"), Path("/opt/ai/inference")
        real = standard(*here)
        self.assertEqual((real.gpu_command, real.runner, real.rehearsal), (("nvidia-smi",), (), False))
        command = config.server_command(real, Path("key"))
        self.assertEqual(Path(command[0]).name, "llama-server")
        self.assertTrue(Path(command[0]).is_relative_to(here[1]))
        self.assertEqual(command[command.index("--host") + 1], "127.0.0.1")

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

    def test_two_backends(self) -> None:
        """接続先は、模擬Podと、同じPodの中の会話AIだけ。デモは模擬Podを使う"""
        folders = {p.name for p in (ROOT / "backend").iterdir() if p.name != "__pycache__"}
        self.assertEqual(folders, {"__init__.py", "base.py", "simulated", "gemma"})
        self.assertIsInstance(Demo().runtime.backend, simulated.SimulatedBackend)
        text = "".join(p.read_text(encoding="utf-8") for root in (ROOT, LOCK) for p in root.rglob("*.py"))
        for word in ("os.environ[", "getenv", "api.runpod.io", "rest.runpod.io", "huggingface.co", "hf.co", "github.com"):
            self.assertNotIn(word, text)
        # 環境変数を読むのは、子プロセスへ渡すものを選ぶところと、Chromeの場所を調べるところだけ
        readers = {file for file, tree in sources() if "os.environ" in ast.unparse(tree)}
        self.assertEqual(readers, {"backend/gemma/process.py", "web/launcher.py"})


class Running(unittest.TestCase):
    """実際に動かして、接続先と、動かしたプログラムを確かめる。"""

    def test_running_every_feature_opens_no_connection(self) -> None:
        """第4回T01：デモは、全機能を動かしても、接続も外部プログラムの実行も1度も試みない"""

        def refuse(*args: object, **_: object) -> None:
            raise AssertionError(f"外へ出ようとしました：{args[1:]}")

        with (
            mock.patch.object(socket.socket, "connect", refuse),
            mock.patch.object(socket.socket, "connect_ex", refuse),
            mock.patch.object(socket, "getaddrinfo", refuse),
            mock.patch.object(subprocess, "Popen", refuse),
        ):
            for preset in Demo().api.meta()["presets"]:
                demo = Demo()
                demo.run("demo/prepare", preset=preset["id"])
            for service in ("chat", "tts", "image", "music", "score"):
                demo = Demo()
                demo.start(service)
                demo.submit(service)
                demo.wait(20)
                # 手元に保存したかの判定も、これまでどおり
                self.assertNotEqual(demo.state["unsaved"], [])
                demo.save(*demo.state["unsaved"])
                self.assertEqual(demo.state["unsaved"], [])
                demo.run("pod/stop", instance=demo.instance, acknowledged=[])
                demo.wait(20)
                self.assertEqual(demo.state["pod"]["state"], "stopped")

    def test_live_screen_contacts_only_the_inference_server(self) -> None:
        """第4回T01：実モデル用の通信は 127.0.0.1 の推論用ポートだけ、実行は2つのプログラムだけ"""
        connected: set[Any] = set()
        started: set[str] = set()
        connect, popen = socket.socket.connect, subprocess.Popen

        def note_address(sock: socket.socket, address: Any) -> None:
            connected.add(address)
            connect(sock, address)

        class NoteCommand(popen):  # type: ignore[misc, valid-type]
            def __init__(self, command: Any, **options: Any) -> None:
                started.add(Path(command[2]).name)
                super().__init__(command, **options)

        with (
            mock.patch.object(socket.socket, "connect", note_address),
            mock.patch.object(subprocess, "Popen", NoteCommand),
            live() as screen,
        ):
            screen.start()
            screen.ask_with("何色ですか", ("図.png", png((220, 30, 30))))
            screen.end()
            port = screen.runtime.backend.config.port
        self.assertEqual(connected, {("127.0.0.1", port)})
        self.assertEqual(started, {"llama-server", "nvidia-smi.py"})

    def loaded(self, mode: str) -> set[str]:
        """そのモードの画面を組み立て、ひととおり動かした後に、読み込まれている部品。"""
        code = f"""
import sys, tempfile
from pathlib import Path
from runpod_manager.modes import Mode
from runpod_manager.web import launcher
api = launcher.build_api(Mode("{mode}"), Path(tempfile.gettempdir()) / "none", launcher.Connection(work=Path("none")))
api.meta(); api.state(); api.logs()
if "{mode}" == "demo":
    for service in ("chat", "tts", "image", "music", "score"):
        api.command("ai/start", {{"service": service, "wait": False}} | (
            {{"confirm_stop": previous}} if (previous := globals().get("previous")) else {{}}))
        api.runtime.advance(60)
        previous = service
    assert api.state()["services"][-1]["state"] == "ready", api.state()["services"]
api.runtime.close()
print("\\n".join(sys.modules))
"""
        done = subprocess.run(
            [sys.executable, "-X", "utf8", "-c", code], cwd=ROOT.parent, capture_output=True, encoding="utf-8", timeout=30
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return set(done.stdout.split())

    def test_modes_do_not_share_a_backend(self) -> None:
        """第4回T02：デモは推論用の部品を、実モデル用は架空の返答を作る部品を、読み込まない"""
        ours = ("runpod_manager", "model_lock")
        demo = {name for name in self.loaded("demo") if name.startswith(ours)}
        gemma = {name for name in self.loaded("gemma") if name.startswith(ours)}
        for name in ("runpod_manager.backend.gemma", "runpod_manager.live", "runpod_manager.web.gemma_api", "model_lock"):
            self.assertEqual({n for n in demo if n == name or n.startswith(name + ".")}, set())
            self.assertIn(name, gemma)
        for name in ("runpod_manager.backend.simulated", "runpod_manager.demo", "runpod_manager.web.api"):
            self.assertEqual({n for n in gemma if n == name or n.startswith(name + ".")}, set())
            self.assertIn(name, demo)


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
