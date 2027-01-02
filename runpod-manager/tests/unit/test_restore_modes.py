"""復元処理から、管理画面の種類を選んで起動する。会話AIは、復元だけでは動かず、終了すると残らない。

小さな一式から取り出した本物の管理画面を、試験を動かしているPythonと、代わりの推論サーバーで動かす。
"""

import http.client
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import Any
from unittest import mock

from model_lock import load
from rehearsal import chat
from restore import cli, processes, services
from restore.machine import HOST, Machine
from restore.problems import Problem
from restore.runtime import INFERENCE
from restore.services import APPS, Choice, Services
from runpod_manager.modes import APP_IDS, MODE_LABELS
from tests.restoring import Restoring, free_port, snapshot, without_real_software
from tests.unit.test_restore_services import Echo, _with_this_python


class Asking(Restoring):
    """どの種類で起動するかの指定。"""

    def test_names_agree_with_the_manager(self) -> None:
        """第4回T02：復元処理が確かめる名前は、管理画面が名乗る名前と同じ"""
        self.assertEqual(APPS, {mode.value: name for mode, name in APP_IDS.items()})
        self.assertEqual(services.MODE_LABELS, {mode.value: label for mode, label in MODE_LABELS.items()})

    def test_default_is_the_demo(self) -> None:
        """第4回T02：指定がなければデモ、`--mode gemma` を付けたときだけ実モデル用。どちらもAIは起動しない"""
        chosen: list[Choice] = []
        with without_real_software(chosen=chosen):
            code, text = self.run_command("start")
            self.assertEqual(code, 0, text)
            self.assertIn("デモ・実機未接続（--mode demo）。AIは起動しない", text)
            self.assertNotIn("Podの料金", text)
            code, text = self.run_command("start", mode="gemma")
            self.assertEqual(code, 0, text)
            self.assertIn("実モデル用（--mode gemma）。AIは起動しない", text)
            self.assertIn("この操作では起動しません", text)
            self.assertIn("AIを終了しても、Podの料金は続きます", text)
            self.assertEqual(self.run_command("switch", self.release, mode="gemma")[0], 0)
            self.assertEqual(self.run_command("switch", self.release)[0], 0)
        self.assertEqual([choice.mode for choice in chosen], ["demo", "gemma", "gemma", "demo"])
        for choice in chosen:
            self.assertEqual((choice.models, choice.simulated), (self.kit.models, None))

    def test_old_release_has_only_the_demo(self) -> None:
        """第4回T02：デモしかない版に `--mode gemma` を指定すると、何も書き込まずに断る"""
        self.rewrite_list(lambda table: table.pop("modes"))
        before = snapshot(self.persistent)
        with without_real_software() as called:
            for command in ("check", "start"):
                code, text = self.run_command(command, mode="gemma")
                self.assertEqual((code, called), (1, []))
                self.assert_explained(text, self.release, "実モデル用", "--mode を付けずに")
                self.assertFalse(self.temporary.exists())
            self.assertEqual(self.run_command("start")[0], 0)
            called.clear()
            code, text = self.run_command("switch", self.release, mode="gemma")
            self.assertEqual((code, called), (1, []))
            self.assert_explained(text, self.release, "実モデル用")
        self.assert_untouched(before)


class Running(Restoring):
    """復元した管理画面を、実際に動かす。"""

    def setUp(self) -> None:
        super().setUp()
        with without_real_software():
            self.assertEqual(self.run_command("start")[0], 0)
        [self.version] = self.area.versions()
        python = mock.patch.object(services, "Runtime", _with_this_python)
        python.start()
        self.addCleanup(python.stop)
        self.services = Services(self.area, Machine())
        self.manager = self.services.manager
        self.lab = Echo(self.area, "jupyterlab", "JupyterLab")
        self.services.lab, self.services.all = self.lab, (self.manager, self.lab)
        self.addCleanup(self.services.stop_all)
        self.ports = {self.manager: free_port(), self.lab: free_port()}
        self.chat_port = free_port()
        self.simulated = self.folder / "模擬 推論"
        self.demo = Choice(self.kit.settings / "manager", models=self.kit.models)
        self.gemma = Choice(self.kit.settings / "manager", "gemma", self.kit.models)
        self.rehearsal = Choice(self.kit.settings / "manager", "gemma", self.kit.models, self.simulated)

    def bring_up(self, choice: Choice) -> dict[str, tuple[bool, str]]:
        shown: dict[str, tuple[bool, str]] = {}
        self.services.bring_up(
            self.version,
            self.ports,
            choice,
            lambda service, port, detail, fresh: shown.update({service.label: (fresh, detail)}),
        )
        return shown

    def ask(self, method: str, path: str, **values: Any) -> dict[str, Any]:
        """管理画面に、画面と同じ要求を送る。"""
        connection = http.client.HTTPConnection(HOST, self.ports[self.manager], timeout=10)
        self.addCleanup(connection.close)
        body = json.dumps(values) if method == "POST" else None
        connection.request(method, path, body, {"Content-Type": "application/json"} if body else {})
        answer = connection.getresponse()
        data = answer.read()
        connection.close()
        self.assertEqual(answer.status, 200, data)
        return json.loads(data)

    @property
    def chat(self) -> dict[str, Any]:
        return next(s for s in self.ask("GET", "/api/state")["services"] if s["id"] == "chat")

    def start_chat(self) -> None:
        self.ask("POST", "/api/ai/start", service="chat", instance=self.ask("GET", "/api/state")["instance"])
        end = time.monotonic() + 20
        while self.chat["state"] != "ready":
            self.assertLess(time.monotonic(), end, self.chat)
            time.sleep(0.05)

    def status(self) -> str:
        shown = StringIO()
        arguments = ["status", "--temporary", str(self.temporary)]
        with redirect_stdout(shown), mock.patch.object(cli, "Services", lambda *_: self.services):
            self.assertEqual(cli.main(arguments), 0)
        return shown.getvalue()

    def test_mode_changes_only_the_manager(self) -> None:
        """第4回T02：種類を変えると管理画面だけを起動し直し、JupyterLabは続ける。モデルの場所は変わらない"""
        before = snapshot(self.persistent)
        self.assertEqual(self.bring_up(self.demo)["管理画面"][0], True)
        lab, first = self.lab.running, self.manager.running
        shown = self.bring_up(self.gemma)
        self.assertEqual((shown["管理画面"][0], shown["JupyterLab"][0]), (True, False))
        self.assertIn("実モデル用。AIは起動していません（会話・画像認識：未導入）", shown["管理画面"][1])
        self.assertEqual(self.lab.running, lab)
        self.assertFalse(processes.alive(first["pid"], first["started"]))
        self.assertEqual(self.ask("GET", "/api/ping")["app"], "runpod-manager-gemma")
        # 同じ種類なら、そのまま使う
        second = self.manager.running
        self.assertEqual(self.bring_up(self.gemma)["管理画面"][0], False)
        self.assertEqual(self.manager.running, second)
        self.assertIn("実モデル用（会話・画像認識：未導入）", self.status())
        # 復元と起動だけでは、推論サーバーを展開も起動もしない
        self.assertFalse((self.version.folder / INFERENCE).exists())
        self.assertTrue(Machine().port_is_free(self.chat_port))
        self.assertIn("デモ・実機未接続", self.bring_up(self.demo)["管理画面"][1])
        self.assertEqual(self.ask("GET", "/api/ping")["app"], "runpod-manager-demo")
        self.assertEqual(self.services.stop_all(), [])
        self.assert_untouched(before)

    def test_failed_change_goes_back_to_the_same_mode(self) -> None:
        """第4回T02：実モデル用の画面を起動できなければ、前のデモを起動し直してから伝える"""
        self.bring_up(self.demo)
        broken = Choice(self.demo.settings, "gemma", self.kit.models, self.folder / "ない用意")
        with self.assertRaises(Problem) as caught:
            self.bring_up(broken)
        self.assertEqual(caught.exception.code, "START_FAILED")
        self.assertIn("前の版（管理画面", caught.exception.effect)
        self.assertEqual(self.ask("GET", "/api/ping")["app"], "runpod-manager-demo")
        self.assertEqual(self.manager.running["mode"], "demo")

    def test_ai_is_not_lost_and_not_left(self) -> None:
        """第4回T11：会話AIが動いている間は切り替えを断る。全サービスの停止では、推論サーバーもポートも残さない"""
        chat.build(self.simulated, port=self.chat_port, models=self.kit.models)
        shown = self.bring_up(self.rehearsal)
        self.assertIn("実モデル用・模擬試験。AIは起動していません（会話・画像認識：停止中）", shown["管理画面"][1])
        self.assertTrue(Machine().port_is_free(self.chat_port))
        self.start_chat()
        self.assertFalse(Machine().port_is_free(self.chat_port))
        first = [service.running for service in self.services.all]
        for change in (
            lambda: self.bring_up(self.demo),
            lambda: self.bring_up(self.gemma),
            lambda: self.services.vacate(self.version.name),
        ):
            with self.assertRaises(Problem) as caught:
                change()
            self.assertEqual(caught.exception.code, "AI_RUNNING")
            self.assertIn("会話・画像認識", caught.exception.cause)
            self.assertEqual([service.running for service in self.services.all], first)
        # 同じ指定なら、AIを止めずに、そのまま使える
        shown = self.bring_up(self.rehearsal)
        self.assertEqual(shown["管理画面"][0], False)
        self.assertIn("AIが動いています（会話・画像認識：利用可能）", shown["管理画面"][1])
        self.assertIn("実モデル用・模擬試験（会話・画像認識：利用可能）", self.status())
        started = time.monotonic()
        self.assertEqual(self.services.stop_all(), [])
        self.assertLess(time.monotonic() - started, 20, "終了の依頼ではなく、時間切れで終わらせています")
        self.assertEqual([service.running for service in self.services.all], [None, None])
        for port in (*self.ports.values(), self.chat_port):
            self.assertTrue(Machine().port_is_free(port), port)
        self.assertEqual(list((self.version.folder / INFERENCE).glob("run-*")), [], "一時鍵の場所が残っています")

    def test_ending_the_ai_keeps_jupyterlab(self) -> None:
        """第4回T11：画面からAIだけを終了しても、管理画面とJupyterLabは続く。推論用のポートは空く"""
        chat.build(self.simulated, port=self.chat_port, models=self.kit.models)
        self.bring_up(self.rehearsal)
        self.start_chat()
        first = [service.running for service in self.services.all]
        instance = self.ask("GET", "/api/state")["instance"]
        self.ask("POST", "/api/ai/end", service="chat", instance=instance)
        end = time.monotonic() + 20
        while self.chat["state"] != "stopped":
            self.assertLess(time.monotonic(), end, self.chat)
            time.sleep(0.05)
        self.assertEqual([service.running for service in self.services.all], first)
        self.assertTrue(self.lab.answers(self.ports[self.lab]))
        self.assertTrue(Machine().port_is_free(self.chat_port))

    def test_leftover_inference_server_is_ended(self) -> None:
        """第4回T11：管理画面が強制終了されて残った推論サーバーは、次の起動か終了のときに終わらせる"""
        for name, clean in (("終了", self.manager.stop), ("起動", lambda: self.bring_up(self.gemma))):
            with self.subTest(name):
                left = self.leftover(self.version.folder / INFERENCE / "server" / load().server.revision)
                other = self.leftover(self.folder / "ほかの場所")
                start = processes.started(left.pid)
                self.assertEqual(processes.running_in(self.version.folder / INFERENCE), [left.pid])
                key = self.version.folder / INFERENCE / "run-0123456789abcdef" / "key"
                key.parent.mkdir()
                key.write_text("前の起動の鍵", encoding="utf-8")
                clean()
                left.wait(10)
                self.assertFalse(processes.alive(left.pid, start))
                self.assertFalse(key.parent.exists(), "一時鍵が残っています")
                self.assertIsNone(other.poll(), "関係のない処理まで終わらせています")

    def leftover(self, folder: Path) -> subprocess.Popen:
        """入力を待ち続けるだけの、OSに付いている小さなプログラムを、推論サーバーの名前で置いて動かす。"""
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            source, name = Path(os.environ["SYSTEMROOT"]) / "System32" / "sort.exe", "llama-server.exe"
        else:
            source, name = Path(shutil.which("sort") or "/usr/bin/sort").resolve(), "llama-server"
        if not (folder / name).exists():
            shutil.copy(source, folder / name)
        child = subprocess.Popen(
            [str(folder / name)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        assert child.stdin
        for cleanup in (child.stdin.close, child.wait, child.kill):
            self.addCleanup(cleanup)
        end = time.monotonic() + 5
        while not processes.started(child.pid):
            self.assertLess(time.monotonic(), end)
        return child


class Bundled(Restoring):
    """一式から取り出したものだけで動くか。入れ忘れがあれば、ここで分かる。"""

    def run_apart(self, *command: str) -> str:
        """このプロジェクトのフォルダーが見えない場所で動かす。"""
        done = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", *command], cwd=self.folder, capture_output=True, encoding="utf-8", timeout=60
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def test_preparation_runs_from_the_archive(self) -> None:
        """第4回T11：モデルの準備は、一式の中の本体だけで動く。点検だけなら、何も書き込まない"""
        before = snapshot(self.persistent)
        places = ("--persistent", str(self.persistent), "--temporary", str(self.temporary), "--volume-id", self.volume_id)
        text = self.run_apart(str(self.release_folder / "restore.pyz"), "model", *places, "--rehearsal", "--offline")
        for file in (*load().server.files, *load().model.files):
            self.assertIn(file.name, text)
            self.assertIn(f"{file.bytes:,} バイト", text)
            self.assertIn(file.sha256, text)
        self.assertIn("まだ取得していない", text)
        self.assertFalse(self.temporary.exists())
        self.assert_untouched(before)

    def test_manager_has_every_part_of_both_modes(self) -> None:
        """第4回T11：一式の中の管理画面だけで、デモも実モデル用も組み立てられる"""
        with without_real_software():
            self.assertEqual(self.run_command("start")[0], 0)
        [version] = self.area.versions()
        code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from runpod_manager.modes import Mode
from runpod_manager.web import launcher
import model_lock, runpod_manager
for module in (model_lock, runpod_manager):
    assert Path(module.__file__).is_relative_to(Path(sys.argv[1])), module.__file__
for mode in Mode:
    api = launcher.build_api(mode, Path(sys.argv[2]) / "設定", launcher.Connection(work=Path(sys.argv[2]) / "推論"))
    print(mode.value, api.state()["services"][0]["label"])
    api.runtime.close()
"""
        text = self.run_apart("-c", code, str(version.folder / "manager"), str(self.folder))
        self.assertEqual(text.split(), ["demo", "停止中", "gemma", "未導入"])
