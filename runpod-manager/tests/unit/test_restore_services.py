"""起動と終了。二重に起動せず、失敗したら前の版に戻し、認証情報を引き継がない。"""

import errno
import http.client
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from restore import processes, services
from restore.area import INSTALLED, Area, Version, remove, write_json
from restore.machine import HOST, Machine
from restore.problems import Problem
from restore.runtime import Runtime, base_environment, lab_environment
from restore.services import Choice, LabService, ManagerService, Service, Services, ask
from tests.restoring import Restoring, free_port, without_real_software

CHOICE = Choice(Path())
# 試験用の小さなサーバー。引数は、ポートと振る舞い
_SERVER = """
import signal, sys, threading, time
from http.server import BaseHTTPRequestHandler, HTTPServer
port, way = int(sys.argv[1]), sys.argv[2]
print('はじめの記録', flush=True)
if way == 'dies': sys.exit(3)
if way == 'silent': time.sleep(60)
if way == 'stubborn' and hasattr(signal, 'SIGTERM'): signal.signal(signal.SIGTERM, signal.SIG_IGN)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'pong')
    def do_POST(self):
        self.do_GET()
        if way != 'stubborn': threading.Thread(target=self.server.shutdown).start()
    def log_message(self, *args): pass
HTTPServer(('127.0.0.1', port), Handler).serve_forever()
"""


class Echo(Service):
    option = "--port"
    start_seconds = 10

    def __init__(self, area: Area, id: str = "echo", label: str = "試験用サービス") -> None:
        self.id, self.label = id, label
        super().__init__(area)
        self.default_port = free_port()
        # 版ごとの振る舞い
        self.ways: dict[str, str] = {}
        self.launched: list[str] = []

    def url(self, port: int) -> str:
        return f"http://{HOST}:{port}/"

    def _launch(self, runtime: Runtime, port: int, choice: Choice) -> subprocess.Popen:
        name = runtime.folder.name
        self.launched.append(name)
        command = [sys.executable, "-I", "-X", "utf8", "-c", _SERVER, str(port), self.ways.get(name, "")]
        return processes.spawn(command, cwd=self.area.root, env=base_environment(), log=self._log)

    def answers(self, port: int) -> bool:
        try:
            return ask(port, "GET", "/", timeout=2)[1] == b"pong"
        except OSError:
            return False

    def verify(self, port: int, version: Version, choice: Choice, *, fresh: bool) -> str:
        if self.ways.get(version.name) == "wrong":
            raise Problem("WRONG", "起動", "表示が違います", ("直す",))
        return "応答あり"

    def _ask_to_stop(self, running: dict[str, Any]) -> None:
        ask(running["port"], "POST", "/stop", timeout=2)


class Running(unittest.TestCase):
    def setUp(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="runpod-manager-unit-"))
        self.addCleanup(remove, folder)
        self.area = Area(folder / "一時 領域")
        with self.area.locked():
            pass
        self.versions = [self.make_version("0001-1"), self.make_version("0002-2")]

    def make_version(self, name: str) -> Version:
        folder = self.area.versions_folder / name
        folder.mkdir()
        write_json(folder / INSTALLED, {"release": name, "content": name, "files": {}})
        version = self.area.version(name)
        assert version
        return version

    def echo(self, *names: str) -> Echo:
        service = Echo(self.area, *names)
        self.addCleanup(service.stop)
        return service


class OneService(Running):
    def test_start_and_stop(self) -> None:
        """復元03：起動した処理を番号と時刻で覚え、終了を確かめる"""
        service = self.echo()
        self.assertIsNone(service.running)
        self.assertEqual(service.start(self.versions[0], service.default_port, CHOICE), "応答あり")
        running = service.running
        self.assertEqual((running["release"], running["port"]), ("0001-1", service.default_port))
        self.assertTrue(service.stop())
        self.assertIsNone(service.running)
        self.assertFalse(processes.alive(running["pid"], running["started"]))
        self.assertTrue(service.stop(), "止まっているものを止めると、失敗しています")

    def test_failures_are_explained(self) -> None:
        """復元05：起動の途中で終わった、応答がない、表示が違うの、どれも理由と記録を示して片付ける"""
        for way, expected in (("dies", "終了コード 3"), ("silent", "応答がない"), ("wrong", "表示が違います")):
            with self.subTest(way=way):
                service = self.echo()
                service.ways["0001-1"] = way
                service.start_seconds = 2 if way == "silent" else 10
                with self.assertRaises(Problem) as caught:
                    service.start(self.versions[0], service.default_port, CHOICE)
                self.assertIn(expected, caught.exception.cause)
                if way != "wrong":
                    self.assertIn("はじめの記録", caught.exception.raw)
                self.assertIsNone(service.running)

    def test_nothing_is_left_when_it_cannot_be_recorded(self) -> None:
        """復元05：起動した記録を書けないときや、応答が読めないときも、起動したものを残さずに説明する"""
        full = OSError(errno.ENOSPC, "No space left on device")
        for name, target, error, expected in (
            ("記録", "write_json", full, "DISK_FULL"),
            ("記録", "write_json", PermissionError(13, "だめ"), "START_FAILED"),
            ("応答", "verify", ValueError("読めない応答"), "START_FAILED"),
            ("応答", "verify", http.client.BadStatusLine("x"), "START_FAILED"),
        ):
            with self.subTest(name=name, error=error):
                service, made = self.echo(), []
                launch = service._launch
                service._launch = lambda *given, launch=launch, made=made: made.append(launch(*given)) or made[0]
                place = services if target == "write_json" else service
                with mock.patch.object(place, target, side_effect=error), self.assertRaises(Problem) as caught:
                    service.start(self.versions[0], service.default_port, CHOICE)
                self.assertEqual(caught.exception.code, expected)
                self.assertEqual(caught.exception.stage, "起動")
                self.assertIsNotNone(made[0].poll(), "起動したものが動いたままです")
                self.assertIsNone(service.running)

    def test_stubborn_process_is_ended(self) -> None:
        """終了の依頼に応じない処理も、終わらせる"""
        service = self.echo()
        service.ways["0001-1"] = "stubborn"
        service.start(self.versions[0], service.default_port, CHOICE)
        running = service.running
        with mock.patch.object(processes, "wait_until_gone", _patiently(processes.wait_until_gone, 0.5)):
            self.assertTrue(service.stop())
        self.assertFalse(processes.alive(running["pid"], running["started"]))

    def test_reused_number_is_not_ours(self) -> None:
        """番号が同じでも、起動した時刻が違えば、別のソフトとして扱い、終わらせない"""
        service = self.echo()
        me = {"release": "0001-1", "port": 1, "pid": os.getpid(), "started": "別の時刻"}
        write_json(self.area.run / "echo.json", me)
        self.assertIsNone(service.running)
        self.assertTrue(service.stop())
        for broken in ({}, {"pid": "x", "started": 1}, {"pid": -1, "started": "x"}, {"pid": 10**30, "started": "x"}):
            write_json(self.area.run / "echo.json", broken)
            self.assertIsNone(service.running, broken)

    def test_processes(self) -> None:
        """動いている処理を、番号、時刻、実行ファイルの場所で見分ける"""
        child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(60)"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        start = processes.started(child.pid)
        self.assertTrue(start)
        self.assertTrue(processes.alive(child.pid, start))
        self.assertFalse(processes.alive(child.pid, start + "0"))
        self.assertNotIn(os.getpid(), processes.running_in(Path(sys.executable).parent))
        self.assertNotIn(child.pid, processes.running_in(self.area.root))
        self.assertTrue(processes.terminate(child.pid, start))
        child.wait()
        self.assertFalse(processes.alive(child.pid, start))
        self.assertIsNone(processes.started(2**22 + 1))


def _patiently(real: Callable[..., bool], seconds: float) -> Callable[..., bool]:
    return lambda pid, start, _: real(pid, start, seconds)


class Both(Running):
    def setUp(self) -> None:
        super().setUp()
        self.services = Services(self.area, Machine())
        self.manager, self.lab = self.echo("manager", "管理画面"), self.echo("jupyterlab", "JupyterLab")
        # 断るかどうかの判断は、本物のJupyterLabと同じものを使う
        self.lab.kernels = lambda port: 0
        self.lab.in_use = lambda: LabService.in_use(self.lab)
        self.services.manager, self.services.lab = self.manager, self.lab
        self.services.all = (self.manager, self.lab)
        self.ports = {service: service.default_port for service in self.services.all}

    def bring_up(self, version: Version) -> list[tuple[str, bool]]:
        shown: list[tuple[str, bool]] = []
        self.services.bring_up(
            version, self.ports, CHOICE, lambda service, port, detail, fresh: shown.append((service.label, fresh))
        )
        return shown

    def test_second_start_uses_what_is_running(self) -> None:
        """復元03：同じ版が動いていれば、2つ目を起動しない。片方だけ止まっていれば、それだけ起動する"""
        self.assertEqual(self.bring_up(self.versions[0]), [("管理画面", True), ("JupyterLab", True)])
        first = [service.running["pid"] for service in self.services.all]
        self.assertEqual(self.bring_up(self.versions[0]), [("管理画面", False), ("JupyterLab", False)])
        self.assertEqual([service.running["pid"] for service in self.services.all], first)
        self.lab.stop()
        self.assertEqual(self.bring_up(self.versions[0]), [("管理画面", False), ("JupyterLab", True)])
        self.assertEqual(self.manager.running["pid"], first[0])

    def test_unanswering_service_is_replaced(self) -> None:
        """復元03：動いていても応答しないものは、終わらせてから起動し直す。応答するものは、そのまま使う"""
        self.bring_up(self.versions[0])
        first, answers = self.manager.running, self.manager.answers
        self.manager.answers = lambda port: self.manager.running != first and answers(port)
        self.assertEqual(self.bring_up(self.versions[0]), [("管理画面", True), ("JupyterLab", False)])
        self.assertFalse(processes.alive(first["pid"], first["started"]))

    def test_update_that_does_not_start_goes_back(self) -> None:
        """復元05：新しい版を起動できなければ、動いていた前の版を起動し直してから伝える"""
        self.bring_up(self.versions[0])
        self.lab.ways["0002-2"] = "dies"
        with self.assertRaises(Problem) as caught:
            self.bring_up(self.versions[1])
        self.assertIn("前の版（管理画面 0001-1、JupyterLab 0001-1）を起動し直しました", caught.exception.effect)
        self.assertIn("いまは前の版で使えます", caught.exception.next[0])
        self.assertIn("{me} start --release 0001-1", caught.exception.next[1])
        self.assertEqual([s.running["release"] for s in self.services.all], ["0001-1", "0001-1"])
        self.assertTrue(all(service.answers(port) for service, port in self.ports.items()))
        self.lab.ways.clear()
        self.bring_up(self.versions[1])
        self.assertEqual([s.running["release"] for s in self.services.all], ["0002-2", "0002-2"])

    def test_running_notebooks_are_not_lost(self) -> None:
        """計算の途中のノートブックがあれば、版の切り替えも作り直しも、何も止めずに断る"""
        self.bring_up(self.versions[0])
        self.lab.kernels = lambda port: 2
        for change in (lambda: self.bring_up(self.versions[1]), lambda: self.services.vacate("0001-1")):
            with self.assertRaises(Problem) as caught:
                change()
            self.assertEqual(caught.exception.code, "NOTEBOOKS_RUNNING")
            self.assertIn("2件", caught.exception.cause)
            self.assertEqual([s.running["release"] for s in self.services.all], ["0001-1", "0001-1"])

    def test_port_used_by_other_software(self) -> None:
        """復元04：ほかのソフトが使っているポートでは始めない。自分が使っているポートは、そのまま使う"""
        self.bring_up(self.versions[0])
        self.services.check_ports(self.ports)
        self.services.stop_all()
        other = self.echo("other", "ほか")
        other.start(self.versions[0], self.manager.default_port, CHOICE)
        with self.assertRaises(Problem) as caught:
            self.services.check_ports(self.ports)
        self.assertEqual(caught.exception.code, "PORT_IN_USE")
        self.assertIn(f"--port {self.manager.default_port + 1}", caught.exception.next[0])

    def test_ports_are_remembered(self) -> None:
        """番号を指定しなければ、動いているときの番号を使う"""
        self.assertEqual(self.services.port(self.manager, None), self.manager.default_port)
        self.bring_up(self.versions[0])
        self.manager.default_port = 1
        self.assertEqual(self.services.port(self.manager, None), self.ports[self.manager])
        self.assertEqual(self.services.port(self.manager, 9999), 9999)


class Environment(Running):
    SECRETS = {
        "RUNPOD_API_KEY": "x", "RUNPOD_POD_ID": "x", "HF_TOKEN": "x", "AWS_SECRET_ACCESS_KEY": "x",
        "JUPYTER_PASSWORD": "x", "JUPYTER_TOKEN": "x", "SSH_AUTH_SOCK": "x", "GITHUB_TOKEN": "x",
        "PYTHONPATH": "x", "PYTHONSTARTUP": "x", "JUPYTER_CONFIG_PATH": "x", "PIP_INDEX_URL": "x",
    }  # fmt: skip

    def test_secrets_are_not_handed_over(self) -> None:
        """認証情報の入った環境変数を、管理画面にもJupyterLabにも渡さない"""
        runtime = Runtime(self.versions[0].folder)
        with mock.patch.dict(os.environ, self.SECRETS):
            for environment in (base_environment(), lab_environment(self.area, runtime)):
                self.assertEqual(set(environment) & set(self.SECRETS), set())
                self.assertEqual(environment["PYTHONUTF8"], "1")
                log = self.area.logs / "env.log"
                code = "import json, os; print(json.dumps(list(os.environ)))"
                child = processes.spawn(
                    [sys.executable, "-I", "-c", code], cwd=self.area.root, env=environment, log=log
                )
                self.assertEqual(child.wait(20), 0)
                self.assertEqual(set(json.loads(log.read_text())) & set(self.SECRETS), set())

    def test_jupyter_uses_only_the_temporary_area(self) -> None:
        """復元06：JupyterLabが読み書きする場所を、すべて一時領域の中にする"""
        environment = lab_environment(self.area, Runtime(self.versions[0].folder))
        places = {name: value for name, value in environment.items() if name.startswith(("JUPYTER", "IPYTHON"))}
        self.assertEqual(len(places), 6)
        for name, value in places.items():
            self.assertTrue(Path(value).is_relative_to(self.area.root), name)


class Lab(Running):
    def launch(self) -> tuple[list[str], dict[str, str]]:
        self.area.notebooks.mkdir()
        lab = LabService(self.area)
        with mock.patch.object(processes, "spawn") as spawn:
            lab._launch(Runtime(self.versions[0].folder), 8890, CHOICE)
        return [str(part) for part in spawn.call_args.args[0]], spawn.call_args.kwargs["env"]

    def test_only_this_machine_can_connect(self) -> None:
        """復元06：JupyterLabは127.0.0.1だけで待ち受け、外部への問い合わせをしない"""
        command, _ = self.launch()
        for option in (
            "--ServerApp.ip=127.0.0.1", "--ServerApp.port=8890", "--ServerApp.port_retries=0", "--LabApp.news_url=",
            "--LabApp.check_for_updates_class=jupyterlab.NeverCheckForUpdate", "--LabApp.extension_manager=readonly",
            "--LanguageServerManager.autodetect=False",
        ):  # fmt: skip
            self.assertIn(option, command)
        self.assertFalse([part for part in command if "password" in part or "0.0.0.0" in part or "allow_origin" in part])

    def test_token_is_kept_in_a_private_file(self) -> None:
        """合言葉は毎回変わり、コマンドや環境変数には現れない"""
        command, environment = self.launch()
        lab = LabService(self.area)
        token = lab.token
        self.assertGreaterEqual(len(token), 32)
        self.assertNotIn(token, " ".join([*command, *environment.values()]))
        self.assertEqual(Path(environment["JUPYTER_TOKEN_FILE"]).read_text(encoding="ascii"), token)
        if os.name != "nt":
            self.assertEqual(Path(environment["JUPYTER_TOKEN_FILE"]).stat().st_mode & 0o777, 0o600)
        self.area.notebooks.rmdir()
        self.launch()
        self.assertNotEqual(lab.token, token)
        self.assertTrue(lab.stop())
        self.assertEqual(lab.token, "", "終了したのに、合言葉が残っています")

    def test_language_is_verified(self) -> None:
        """復元06：日本語で表示される状態かを、起動したJupyterLabに問い合わせて確かめる"""

        def answer(default: str, chosen: str | None, packs: list[str]) -> Callable[..., tuple[int, bytes]]:
            def ask(self: LabService, port: int, method: str, path: str) -> tuple[int, bytes]:
                if path.endswith("/translations/"):
                    data: Any = {"data": {name: {"nativeName": f"言語 {name}"} for name in packs}}
                else:
                    schema = {"properties": {"locale": {"default": default}}}
                    data = {"settings": {"locale": chosen} if chosen else {}, "schema": schema}
                return 200, json.dumps(data).encode()

            return ask

        lab = LabService(self.area)
        for default, chosen, packs, expected in (
            ("ja_JP", None, ["en", "ja_JP"], "言語 ja_JP"),
            ("ja_JP", "en", ["en", "ja_JP"], "利用者の設定で en"),
            ("default", None, ["en", "ja_JP"], None),
            ("ja_JP", None, ["en"], None),
        ):
            with self.subTest(default=default, chosen=chosen), mock.patch.object(LabService, "ask", answer(default, chosen, packs)):
                if expected:
                    self.assertIn(expected, lab.verify(1, self.versions[0], CHOICE, fresh=True))
                else:
                    with self.assertRaises(Problem) as caught:
                        lab.verify(1, self.versions[0], CHOICE, fresh=True)
                    self.assertIn("日本語が選ばれていません", caught.exception.cause)


class RealManager(Restoring):
    def test_restored_manager_runs(self) -> None:
        """復元01：一式から取り出した管理画面が、デモ表示のまま動き、AIを起動せず、終了できる"""
        with without_real_software():
            self.assertEqual(self.run_command("start")[0], 0)
        [version] = self.area.versions()
        with mock.patch.object(services, "Runtime", _with_this_python):
            manager = ManagerService(self.area)
            self.addCleanup(manager.stop)
            port = free_port()
            detail = manager.start(version, port, Choice(self.kit.settings / "manager"))
            self.assertIn("デモ・実機未接続。AIは起動していません", detail)
            page = ask(port, "GET", "/")[1].decode()
            self.assertIn('<html lang="ja"', page)
            started = time.monotonic()
            self.assertTrue(manager.stop())
            self.assertLess(time.monotonic() - started, 8, "終了の依頼ではなく、時間切れで終わらせています")
        self.assertIsNone(manager.running)
        self.assertFalse(list((version.folder / "manager" / ".runtime").glob("*.json")), "停止用の合言葉が残っています")

    def test_display_and_state_are_verified(self) -> None:
        """復元01・第4回T02：応答があっても、日本語でない、種類が違う、AIが動いているのどれかなら、起動できたとみなさない"""
        japanese = b'<html lang="ja" data-theme="auto">'
        stopped = {"id": "chat", "name": "会話", "state": "stopped", "label": "停止中"}
        ready = {"id": "image", "name": "画像生成", "state": "ready", "label": "利用可能"}
        absent = {"id": "chat", "name": "会話", "state": "not_installed", "label": "未導入"}
        unconnected = {"id": "tts", "name": "音声", "state": "not_connected", "label": "未接続"}
        demo = {"demo": {}, "services": [stopped]}
        gemma = {"mode": "gemma", "rehearsal": False, "services": [absent, unconnected]}
        manager = ManagerService(self.area)
        for name, mode, app, page, state, expected in (
            ("デモ（0.3.1までの版）", "demo", "demo", japanese, demo, "デモ・実機未接続。AIは起動していません"),
            ("デモ", "demo", "demo", japanese, {"mode": "demo", **demo}, "デモ・実機未接続。AIは起動していません"),
            ("実モデル用", "gemma", "gemma", japanese, gemma, "実モデル用。AIは起動していません（会話：未導入）"),
            ("日本語でない", "demo", "demo", b"<html>", demo, None),
            ("デモの状態がない", "demo", "demo", japanese, {"services": [stopped]}, None),
            ("AIが動いている", "demo", "demo", japanese, {"demo": {}, "services": [stopped, ready]}, None),
            ("デモを頼んだのに実モデル用", "demo", "gemma", japanese, gemma, None),
            ("実モデル用を頼んだのにデモ", "gemma", "demo", japanese, {"mode": "demo", **demo}, None),
            ("実モデル用なのにデモの状態がある", "gemma", "gemma", japanese, {**gemma, "demo": {}}, None),
            ("頼んでいない模擬試験", "gemma", "gemma", japanese, {**gemma, "rehearsal": True}, None),
            ("実モデル用でAIが動いている", "gemma", "gemma", japanese, {**gemma, "services": [ready]}, None),
        ):
            answers = {
                "/": page,
                "/api/ping": json.dumps({"app": f"runpod-manager-{app}"}).encode(),
                "/api/meta": b'{"version": "1"}',
                "/api/state": json.dumps(state).encode(),
            }
            given = mock.patch.object(services, "ask", lambda port, method, path, answers=answers: (200, answers[path]))
            with self.subTest(name), given:
                choice = Choice(Path(), mode=mode)
                if expected:
                    self.assertEqual(manager.verify(1, None, choice, fresh=True), f"版 1。{expected}")
                else:
                    with self.assertRaises(Problem) as caught:
                        manager.verify(1, None, choice, fresh=True)
                    self.assertEqual(caught.exception.code, "START_FAILED")


def _with_this_python(folder: Path) -> Runtime:
    runtime = Runtime(folder)
    runtime.python = Path(sys.executable)
    return runtime
