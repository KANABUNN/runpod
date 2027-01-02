"""復元した管理画面とJupyterLabの、起動・確認・終了。

どちらも 127.0.0.1 だけで待ち受ける。起動した処理の番号と時刻を記録し、同じ版が動いていれば
2つ目を起動しない。

管理画面には、デモと実モデル用の2種類がある。どちらも、起動しただけではAIを動かさない。
実モデル用の画面が起動した推論サーバーは、管理画面を終えるときに、残さずに終わらせる。
"""

import http.client
import json
import os
import secrets
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import problems, processes
from .area import Area, Version, read_json, write_json
from .japanese import LANGUAGE
from .kit import DEMO, GEMMA, MODE_LABELS
from .machine import HOST, Machine
from .runtime import INFERENCE, Runtime, base_environment, lab_environment

TRANSLATION = "@jupyterlab/translation-extension:plugin"
# 管理画面が名乗る名前。管理画面の側（runpod_manager/modes.py）と同じ
APPS = {DEMO: "runpod-manager-demo", GEMMA: "runpod-manager-gemma"}
# AIの処理が動いていない状態。「エラー」は、動いていても使えないので、終了を妨げる理由にはしない
_RESTING = {"stopped", "not_installed", "not_connected"}
_TAIL_CHARS = 3000


@dataclass(frozen=True)
class Choice:
    """起動のしかた。コマンドの指定で決まり、画面からは変えられない。"""

    # 管理画面の設定（配色の選択）を残す場所
    settings: Path
    mode: str = DEMO
    # 実モデル用で、準備を終えたモデルを読む場所
    models: Path | None = None
    # 予行演習で、代わりの推論サーバーの用意がある場所
    simulated: Path | None = None

    @property
    def label(self) -> str:
        return f"{MODE_LABELS[self.mode]}{'・模擬試験' if self.simulated else ''}"


def ask(
    port: int, method: str, path: str, headers: dict[str, str] | None = None, timeout: float = 10
) -> tuple[int, bytes]:
    """このPC（コンテナー）の中のサーバーにだけ問い合わせる。"""
    connection = http.client.HTTPConnection(HOST, port, timeout=timeout)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


class Service:
    id: str
    label: str
    option: str
    default_port: int
    # 起動してから応答するまで待つ上限。初回は、読み込みとウイルス検査で長くかかる
    start_seconds: float

    def __init__(self, area: Area) -> None:
        self.area = area
        self._record = area.run / f"{self.id}.json"
        self._log = area.logs / f"{self.id}.log"
        # この実行の中で起動した処理。終わったあとの後始末に使う
        self._process: subprocess.Popen | None = None

    # --- いまの状態 ----------------------------------------------------

    @property
    def running(self) -> dict[str, Any] | None:
        """動いているときの記録（版、ポート、番号）。止まっていれば None。"""
        found = read_json(self._record) or {}
        shape = {"release": str, "port": int, "pid": int, "started": str}
        if any(type(found.get(name)) is not kind for name, kind in shape.items()):
            return None
        return found if processes.alive(found["pid"], found["started"]) else None

    def _facts(self, choice: Choice) -> dict[str, Any]:
        """版とポートのほかに、違っていれば起動し直すもの。記録にも残す。"""
        return {}

    def suits(self, running: dict[str, Any], version: Version, port: int, choice: Choice) -> bool:
        """動いているものが、頼まれたものと同じか。"""
        wanted = {"release": version.name, "port": port, **self._facts(choice)}
        return all(running.get(name) == value for name, value in wanted.items())

    def url(self, port: int) -> str:
        raise NotImplementedError

    def answers(self, port: int) -> bool:
        raise NotImplementedError

    def verify(self, port: int, version: Version, choice: Choice, *, fresh: bool) -> str:
        """応答するだけでなく、期待どおりの状態で動いているか。分かったことを返す。

        `fresh` は、いま起動したものか。前から動いていたものなら、利用者が使っている途中のことがある。
        """
        raise NotImplementedError

    def conditions(self) -> str:
        """状態の表示に添える、そのサービスだけの説明。"""
        return ""

    def in_use(self) -> problems.Problem | None:
        """いま止めると、利用者の作業が失われるなら、止めずに断る理由。"""
        return None

    # --- 起動と終了 ----------------------------------------------------

    def _launch(self, runtime: Runtime, port: int, choice: Choice) -> subprocess.Popen:
        raise NotImplementedError

    def _ask_to_stop(self, running: dict[str, Any]) -> None:
        raise NotImplementedError

    def start(self, version: Version, port: int, choice: Choice) -> str:
        """起動し、応答と状態を確かめる。確かめられなければ、終了させてから理由を伝える。"""
        try:
            process = self._process = self._launch(Runtime(version.folder), port, choice)
            record = {"release": version.name, "port": port, "pid": process.pid, **self._facts(choice)}
            write_json(self._record, {**record, "started": processes.started(process.pid) or ""})
            end = time.monotonic() + self.start_seconds
            while not self.answers(port):
                if process.poll() is not None:
                    raise problems.start_failed(self.label, f"終了コード {process.returncode}", self._tail())
                if time.monotonic() > end:
                    detail = f"{self.start_seconds:g}秒待っても応答がない"
                    raise problems.start_failed(self.label, detail, self._tail())
                time.sleep(0.1)
            return self.verify(port, version, choice, fresh=True)
        except (OSError, ValueError, LookupError, TypeError, http.client.HTTPException) as error:
            self.stop()
            if isinstance(error, OSError) and problems.is_disk_full(error):
                raise problems.disk_full(problems.START, self.area.root, error) from None
            raise problems.start_failed(self.label, problems.original(error), self._tail()) from None
        except BaseException:
            self.stop()
            raise

    def stop(self) -> bool:
        """終了を頼み、終わらなければ終わらせる。終わったことを確かめられたら True。"""
        if running := self.running:
            pid, started = running["pid"], running["started"]
            gone = self._agrees_to_stop(running) and processes.wait_until_gone(pid, started, 10)
            if not gone and not processes.terminate(pid, started):
                return False
        if self._process:
            # 起動した記録を書けずに失敗したときは、まだ動いている
            if self._process.poll() is None:
                self._process.kill()
            self._process.wait()
            self._process = None
        self._record.unlink(missing_ok=True)
        return True

    def _agrees_to_stop(self, running: dict[str, Any]) -> bool:
        """応答があれば、終了を頼む。"""
        try:
            if not self.answers(running["port"]):
                return False
            self._ask_to_stop(running)
        except (OSError, ValueError, http.client.HTTPException, subprocess.SubprocessError):
            return False
        return True

    def _tail(self) -> str:
        try:
            return self._log.read_text(encoding="utf-8", errors="replace")[-_TAIL_CHARS:].strip()
        except OSError:
            return ""


class ManagerService(Service):
    id = "manager"
    label = "管理画面"
    option = "--manager-port"
    default_port = 8790
    start_seconds = 60
    # 終了を頼んでから待つ上限。動いている推論サーバーが終わるまで、管理画面が最大60秒待つ
    stop_seconds = 75

    @property
    def running(self) -> dict[str, Any] | None:
        found = super().running
        # 0.3.1 までの復元処理が書いた記録には、種類がない
        return {"mode": DEMO, "simulated": None, **found} if found else None

    def _facts(self, choice: Choice) -> dict[str, Any]:
        return {"mode": choice.mode, "simulated": str(choice.simulated) if choice.simulated else None}

    def url(self, port: int) -> str:
        return f"http://{HOST}:{port}/"

    def _command(self, runtime: Runtime, port: int, *more: str) -> list[str]:
        return [
            str(runtime.python), "-X", "utf8", "-s", "-m", "runpod_manager", "--port", str(port), *more,
        ]  # fmt: skip

    def _launch(self, runtime: Runtime, port: int, choice: Choice) -> subprocess.Popen:
        # 前の管理画面が強制終了されていると、推論サーバーだけが残り、GPUとポートを使い続けていることがある
        if not self._end_inference():
            raise problems.stop_failed(["前回の推論サーバー"])
        options = ["--no-open", "--settings-dir", str(choice.settings)]
        # デモだけの版（0.3.1まで）は、種類の指定を知らない
        if choice.mode != DEMO:
            options += ["--mode", choice.mode, "--work-dir", str(runtime.inference)]
            options += ["--models-dir", str(choice.models)] if choice.models else []
            options += ["--rehearsal", str(choice.simulated)] if choice.simulated else []
        command = self._command(runtime, port, *options)
        return processes.spawn(command, cwd=runtime.manager, env=base_environment(), log=self._log)

    def _ping(self, port: int) -> str | None:
        """応答した管理画面の種類。管理画面でなければ None。"""
        try:
            app = json.loads(ask(port, "GET", "/api/ping")[1]).get("app")
        except (OSError, ValueError, AttributeError, http.client.HTTPException):
            return None
        return next((mode for mode, name in APPS.items() if name == app), None)

    def answers(self, port: int) -> bool:
        return self._ping(port) is not None

    def verify(self, port: int, version: Version, choice: Choice, *, fresh: bool) -> str:
        page = ask(port, "GET", "/")[1].decode("utf-8")
        meta = json.loads(ask(port, "GET", "/api/meta")[1])
        state = self._state(port)
        # 0.3.1 までの版は、種類を答えない。デモの状態があるかで見分ける
        shown = state.get("mode", DEMO if "demo" in state else "不明")
        wrong = []
        if not choice.mode == shown == self._ping(port) or ("demo" in state) != (choice.mode == DEMO):
            wrong.append(f"管理画面の種類が指定と違います（指定：{choice.mode}、実際：{shown}）")
        if bool(state.get("rehearsal")) != bool(choice.simulated):
            wrong.append("模擬試験の指定と、実際の接続先が違います")
        if '<html lang="ja"' not in page:
            wrong.append("日本語で表示されません")
        working = [s["name"] for s in state["services"] if s["state"] not in _RESTING]
        if working and fresh:
            wrong.append(f"起動していないはずのAIが動いています：{'、'.join(working)}")
        if wrong:
            raise problems.start_failed(self.label, "。".join(wrong), self._tail())
        if choice.mode == DEMO:
            about = f"デモの中で、架空のAIが動いています（{'、'.join(working)}）" if working else "AIは起動していません"
        else:
            about = f"{'AIが動いています' if working else 'AIは起動していません'}（{self._conditions(state)}）"
        return f"版 {meta['version']}。{choice.label}。{about}"

    @staticmethod
    def _state(port: int) -> dict[str, Any]:
        return json.loads(ask(port, "GET", "/api/state")[1])

    @staticmethod
    def _conditions(state: dict[str, Any]) -> str:
        """この画面からつながるAIの、名前と状態。"""
        return "、".join(f"{s['name']}：{s['label']}" for s in state["services"] if s["state"] != "not_connected")

    def conditions(self) -> str:
        """管理画面の種類と、つながるAIの状態。デモの架空のAIは出さない。"""
        running = self.running
        if not running:
            return ""
        label = f"{MODE_LABELS.get(running['mode'], running['mode'])}{'・模擬試験' if running['simulated'] else ''}"
        if running["mode"] == DEMO:
            return label
        try:
            return f"{label}（{self._conditions(self._state(running['port']))}）"
        except (OSError, ValueError, LookupError, TypeError, http.client.HTTPException):
            return label

    def in_use(self) -> problems.Problem | None:
        """実モデルの会話AIが動いているか。デモの架空のAIは、止めても何も失われない。"""
        running = self.running
        if not running or running["mode"] == DEMO:
            return None
        try:
            services = self._state(running["port"])["services"]
            names = [s["name"] for s in services if s["state"] not in {*_RESTING, "error"}]
        except (OSError, ValueError, LookupError, TypeError, http.client.HTTPException):
            return None
        return problems.ai_running(names) if names else None

    def _ask_to_stop(self, running: dict[str, Any]) -> None:
        runtime = Runtime(self.area.versions_folder / running["release"])
        subprocess.run(
            self._command(runtime, running["port"], "--stop"),
            cwd=runtime.manager,
            env=base_environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=self.stop_seconds,
        )

    def stop(self) -> bool:
        return super().stop() and self._end_inference()

    def _end_inference(self) -> bool:
        """管理画面が終わった後に残っている推論サーバーを、終わらせる。

        終わらせるのは、一時領域の展開先にある実行ファイルで動いているものだけ。
        """
        for folder in self.area.versions_folder.glob(f"*/{INFERENCE}"):
            for pid in processes.running_in(folder):
                start = processes.started(pid)
                if start and not processes.terminate(pid, start):
                    return False
            for left in folder.glob("run-*"):
                # 起動の途中で強制終了されたときに残る、一時鍵の置き場所
                shutil.rmtree(left, ignore_errors=True)
        return True


class LabService(Service):
    id = "jupyterlab"
    label = "JupyterLab"
    option = "--jupyter-port"
    default_port = 8890
    start_seconds = 180

    @property
    def _token_file(self) -> Path:
        return self.area.run / "jupyterlab-token"

    @property
    def token(self) -> str:
        """接続に必要な合言葉。起動するたびに変え、記録やログには書かない。"""
        try:
            return self._token_file.read_text(encoding="ascii")
        except OSError:
            return ""

    def url(self, port: int) -> str:
        return f"http://{HOST}:{port}/lab"

    def ask(self, port: int, method: str, path: str) -> tuple[int, bytes]:
        return ask(port, method, path, {"Authorization": f"token {self.token}"}, timeout=30)

    def _launch(self, runtime: Runtime, port: int, choice: Choice) -> subprocess.Popen:
        for folder in ("config", "data", "runtime", "settings", "workspaces", "ipython"):
            (self.area.jupyter / folder).mkdir(exist_ok=True)
        self._token_file.unlink(missing_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with open(os.open(self._token_file, flags, 0o600), "w", encoding="ascii") as file:
            file.write(secrets.token_urlsafe(24))
        options = {
            "ServerApp.ip": HOST,
            "ServerApp.port": port,
            # 使用中なら別の番号で起動するのではなく、失敗させて知らせる
            "ServerApp.port_retries": 0,
            "ServerApp.root_dir": self.area.notebooks,
            # 外部への問い合わせ（お知らせ、更新の確認、拡張機能の検索）をしない
            "LabApp.news_url": "",
            "LabApp.check_for_updates_class": "jupyterlab.NeverCheckForUpdate",
            "LabApp.extension_manager": "readonly",
            # PCに入っているnpmを呼び出して、個人用のフォルダーに記録を作るのを防ぐ
            "LanguageServerManager.autodetect": False,
        }
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            options["ServerApp.allow_root"] = True  # Podのコンテナーでは、管理者として動く
        command = [runtime.python, "-I", "-X", "utf8", "-m", "jupyterlab", "--no-browser"]
        command += [f"--{name}={value}" for name, value in options.items()]
        environment = lab_environment(self.area, runtime) | {"JUPYTER_TOKEN_FILE": str(self._token_file)}
        return processes.spawn(command, cwd=self.area.notebooks, env=environment, log=self._log)

    def answers(self, port: int) -> bool:
        try:
            return self.ask(port, "GET", "/api/status")[0] == 200
        except (OSError, http.client.HTTPException):
            return False

    def kernels(self, port: int) -> int:
        """動いているカーネル（ノートブックの計算）の数。"""
        try:
            return json.loads(self.ask(port, "GET", "/api/status")[1])["kernels"]
        except (OSError, ValueError, LookupError, TypeError, http.client.HTTPException):
            return 0

    def in_use(self) -> problems.Problem | None:
        running = self.running
        count = self.kernels(running["port"]) if running else 0
        return problems.notebooks_running(count) if count else None

    def verify(self, port: int, version: Version, choice: Choice, *, fresh: bool) -> str:
        setting = json.loads(self.ask(port, "GET", f"/lab/api/settings/{quote(TRANSLATION, safe='@/:')}")[1])
        chosen = setting["settings"].get("locale")
        default = setting["schema"]["properties"]["locale"]["default"]
        packs = json.loads(self.ask(port, "GET", "/lab/api/translations/")[1])["data"]
        if default != LANGUAGE or LANGUAGE not in packs:
            detail = f"日本語が選ばれていません。既定の言語：{default}、導入済みの言語：{'、'.join(packs)}"
            raise problems.start_failed(self.label, detail, self._tail())
        if chosen not in (None, LANGUAGE):
            return f"表示言語は、利用者の設定で {chosen} が選ばれています"
        return f"表示言語は {packs[LANGUAGE]['nativeName']}"

    def _ask_to_stop(self, running: dict[str, Any]) -> None:
        self.ask(running["port"], "POST", "/api/shutdown")

    def stop(self) -> bool:
        stopped = super().stop()
        if stopped:
            self._token_file.unlink(missing_ok=True)
        return stopped


class Services:
    """2つのサービスを、版の切り替えと、失敗したときの後戻りまで含めて扱う。"""

    def __init__(self, area: Area, machine: Machine) -> None:
        self.area = area
        self._machine = machine
        self.manager = ManagerService(area)
        self.lab = LabService(area)
        self.all: tuple[Service, ...] = (self.manager, self.lab)

    def port(self, service: Service, wanted: int | None) -> int:
        """指定がなければ、動いているときの番号を引き継ぐ。"""
        running = service.running
        return wanted or (running["port"] if running else service.default_port)

    def check_ports(self, ports: dict[Service, int]) -> None:
        for service, port in ports.items():
            running = service.running
            if (running and running["port"] == port) or self._machine.port_is_free(port):
                continue
            problem = problems.port_in_use(service.label, port, service.option)
            if not running and processes.running_in(self.area.versions_folder):
                problem.next = ("前回の起動の残りが使っている可能性があります。{me} stop を実行してください。", *problem.next)
            raise problem

    def bring_up(
        self,
        version: Version,
        ports: dict[Service, int],
        choice: Choice,
        started: Callable[[Service, int, str, bool], None],
    ) -> None:
        """`version` で動いている状態にする。動いているものは、そのまま使う。

        新しい版を起動できなければ、止めた版を起動し直してから、理由を伝える。
        `started` には、いま起動したのか、前から動いていたのかも渡す。
        """
        kept, replaced = [], {}
        for service, port in ports.items():
            if running := service.running:
                if service.suits(running, version, port, choice) and service.answers(port):
                    kept.append(service)
                else:
                    replaced[service] = running
        self._stop(list(replaced))
        try:
            for service, port in ports.items():
                if service in kept:
                    started(service, port, service.verify(port, version, choice, fresh=False), False)
                else:
                    started(service, port, service.start(version, port, choice), True)
        except BaseException as error:
            back = self._go_back(replaced, choice) if isinstance(error, Exception) else {}
            if back and isinstance(error, problems.Problem):
                names = "、".join(f"{label} {release}" for label, release in back.items())
                error.effect = f"前の版（{names}）を起動し直しました。いままでどおり使えます。"
                error.next = problems.after_going_back(next(iter(back.values())))
            raise

    def _go_back(self, replaced: dict[Service, dict[str, Any]], choice: Choice) -> dict[str, str]:
        """止めた版を、前と同じ種類で起動し直す。起動できたものの、サービスと版の名前を返す。"""
        back = {}
        for service, running in replaced.items():
            old = self.area.version(running["release"])
            if old is None:
                continue
            service.stop()
            simulated = running.get("simulated")
            before = replace(
                choice, mode=running.get("mode", DEMO), simulated=Path(simulated) if simulated else None
            )
            try:
                service.start(old, running["port"], before)
            except problems.Problem:
                continue
            back[service.label] = old.name
        return back

    def vacate(self, name: str) -> None:
        """作り直す版で動いているものがあれば、先に終了させる。"""
        self._stop([s for s in self.all if (running := s.running) and running["release"] == name])

    def _stop(self, services: list[Service]) -> None:
        """終了させる。JupyterLabの計算か、会話AIが動いていれば、何も止めずに断る。"""
        for service in services:
            if problem := service.in_use():
                raise problem
        for service in services:
            if not service.stop():
                raise problems.stop_failed([service.label])

    def stop_all(self) -> list[str]:
        """すべて終了させ、終了を確かめられなかったものの名前を返す。"""
        left = [service.label for service in self.all if not service.stop()]
        for pid in processes.running_in(self.area.versions_folder):
            start = processes.started(pid)
            if start and not processes.terminate(pid, start):
                left.append(f"処理 {pid}")
        return left
