"""試験ごとの専用フォルダーと、測った値の記録。"""

import http.client
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from prepare.__main__ import DOWNLOADS
from rehearsal.stage import PROJECT, Stage
from restore import processes
from restore.area import remove
from tests.e2e.cdp import Page
from tests.e2e.screen import AppServer
from tests.restoring import free_port

FACT = "@@fact "
# 1つ前の版（0.3.1）のソース。第4回の変更を始めた時点の、統合済みの main
OLD_COMMIT = "1979f6d8ba2489de334809378aa2f9e77559b774"
# 画面の画像を残すときに、試験の処理へ伝えるための環境変数
SHOTS = "RESTORATION_SHOTS"
MENUS = ["ファイル", "編集", "表示", "実行", "カーネル", "タブ", "設定", "ヘルプ"]
# 文字コードの違いで壊れやすい文字、環境依存の文字、4バイトの文字を含める
TEXT = "こんにちは、世界。\n空白 と「記号」〜−①㈱髙﨑𠮷\n≒ 唾"
NOTE_CODE = "名前 = '日本語 の 出力'\nprint(名前, open('日本語 メモ（試験）.txt', encoding='utf-8').read()[:5])"
NOTE_OUTPUT = ["日本語 の 出力 こんにちは"]


def fact(key: str, value: str) -> None:
    """測った値を、報告に載せるために書き出す。"""
    print(FACT + json.dumps({"key": key, "value": value}), flush=True)


@dataclass
class Result:
    code: int
    text: str
    seconds: float


class Sandbox:
    """1つの試験だけが使う、空の予行演習。日本語と空白を含む場所に作る。"""

    def __init__(self) -> None:
        self._root = Path(tempfile.mkdtemp(prefix="runpod-manager-restore-")).resolve()
        self.folder = self._root / "復元 試験"
        self.folder.mkdir()
        self.stage = Stage(self.folder)
        self.persistent = self.stage.persistent
        self.temporary = self.stage.temporary
        self.area = self.stage.area
        self.ports = {"manager_port": free_port(), "jupyter_port": free_port()}
        self.stage.config.write_text(json.dumps(self.ports), encoding="utf-8")
        self.release = self.stage.prepare(offline=True, downloads=DOWNLOADS)

    @property
    def manager_url(self) -> str:
        return f"http://127.0.0.1:{self.ports['manager_port']}/"

    @property
    def lab_url(self) -> str:
        return self.run("url").text.strip()

    def command(self, name: str, *more: str) -> list[str]:
        command = self.stage.command(name, *more)
        return [command[0], "-X", "utf8", *command[1:]]

    def run(self, name: str, *more: str) -> Result:
        return run(self.command(name, *more))

    def script(self, name: str, *more: str, path: str | None = None, given: str = "") -> Result:
        """利用者と同じように、PowerShellから rehearsal.ps1 を実行する。

        `path` は、ソフトを探す場所。`given` は、尋ねられたときに入力する文。空なら、入力できない場所からの実行になる。
        """
        parts = [PROJECT / "rehearsal.ps1", name, *more, "--folder", self.folder]
        quoted = " ".join(f"'{part}'" for part in parts)
        # 表示をUTF-8で受け取る
        line = f"[Console]::OutputEncoding = [Text.Encoding]::UTF8; & {quoted}; exit $LASTEXITCODE"
        powershell = shutil.which("powershell") or "powershell"
        return run([powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", line], path=path, given=given)

    def close(self) -> list[str]:
        """終了させて消す。残ったものがあれば、その説明を返す。"""
        left = []
        if self.area.root.exists():
            stopped = self.run("stop")
            if stopped.code:
                left.append(stopped.text)
        if pids := processes.running_in(self._root):
            left.append(f"終了しない処理：{pids}")
        try:
            remove(self._root)
        except OSError as error:
            left.append(f"消せないフォルダー：{error}")
        return left


def run(command: list[str], *, path: str | None = None, given: str = "") -> Result:
    started = time.perf_counter()
    source = {"input": given.encode()} if given else {"stdin": subprocess.DEVNULL}
    done = subprocess.run(
        command, **source, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300,
        env={**os.environ, "PYTHONUTF8": "1"} | ({} if path is None else {"PATH": path}),
    )  # fmt: skip
    return Result(done.returncode, done.stdout.decode("utf-8", errors="replace"), time.perf_counter() - started)


def killed_at(command: list[str], stage: str, delay: float, *, group: signal.Signals | None = None) -> str:
    """`stage` の工程が始まって `delay` 秒たったところで、強制終了する。終わるまでの表示を返す。

    `group` は、Linuxで、呼び出した処理のまとまり全体に送る合図。端末のCtrl+Cは SIGINT になる。
    """
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        start_new_session=group is not None,
    )  # fmt: skip
    shown = b""
    # 工程の名前は行の先頭に、終わる前に表示される
    mark = re.compile(rf"^  {re.escape(stage)} +", re.MULTILINE)
    try:
        while chunk := os.read(process.stdout.fileno(), 65536):
            shown += chunk
            if mark.search(shown.decode("utf-8", errors="ignore").replace("\r", "")):
                time.sleep(delay)
                break
        else:
            raise AssertionError(f"{stage} の工程が始まりません：\n{shown.decode('utf-8', errors='replace')}")
        if process.poll() is not None:
            raise AssertionError(f"強制終了する前に終わりました：\n{shown.decode('utf-8', errors='replace')}")
        if group is not None:
            os.killpg(process.pid, group)
            shown += process.stdout.read()
    finally:
        process.kill()
        process.wait()
        process.stdout.close()
    return shown.decode("utf-8", errors="replace")


def folder_size(folder: Path) -> tuple[int, int]:
    """ファイルの数と、大きさの合計。ほかのファイルを指す別名は、二重に数えないように除く。"""
    sizes = [path.stat().st_size for path in folder.rglob("*") if path.is_file() and not path.is_symlink()]
    return len(sizes), sum(sizes)


def newest_record(logs: Path) -> dict:
    """いちばん新しい実行の記録。"""
    return json.loads(max(logs.glob("restore-*.json")).read_text(encoding="utf-8"))


def add_old_release(persistent: Path, target: str) -> str:
    """0.3.1 の版を、そのときのソースと準備の処理で作って置く。いまのコードは使わない。"""
    packed = subprocess.run(["git", "archive", "--format=tar", OLD_COMMIT], cwd=PROJECT, capture_output=True)
    if packed.returncode:
        raise unittest.SkipTest(f"0.3.1 のソース（{OLD_COMMIT[:7]}）を、gitの履歴から取り出せない")
    with tempfile.TemporaryDirectory(prefix="runpod-manager-old-") as folder:
        with tarfile.open(fileobj=io.BytesIO(packed.stdout)) as archive:
            archive.extractall(folder, filter="data")
        done = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "prepare", "--to", str(persistent), "--target", target,
             "--downloads", str(DOWNLOADS), "--offline"],
            cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
        )  # fmt: skip
    if done.returncode:
        raise AssertionError(done.stdout + done.stderr)
    return re.search(r"版 (\S+) を準備しました", done.stdout).group(1)


class ChatManager:
    """復元して動いている、実モデル用の管理画面。画面と同じ要求を送る。"""

    def __init__(self, port: int) -> None:
        self.port = port

    def ask(self, path: str, **values: Any) -> dict[str, Any]:
        """値があれば操作、なければ読み取り。"""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            body = json.dumps(values) if values else None
            headers = {"Content-Type": "application/json"} if body else {}
            connection.request("POST" if body else "GET", f"/api/{path}", body, headers)
            response = connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise AssertionError(f"{path}：{response.status} {data.decode('utf-8', errors='replace')}")
            return json.loads(data)
        finally:
            connection.close()

    @property
    def state(self) -> dict[str, Any]:
        return self.ask("state")

    @property
    def chat(self) -> str:
        """会話AIの状態の、画面での呼び名。"""
        return next(s["label"] for s in self.state["services"] if s["id"] == "chat")

    def run(self, command: str, **values: Any) -> dict[str, Any]:
        return self.ask(command, instance=self.state["instance"], **values)

    def until(self, done: Callable[[], Any], seconds: float = 60) -> None:
        end = time.monotonic() + seconds
        while not done():
            if time.monotonic() > end:
                raise AssertionError(f"{seconds:g}秒待っても進みません：{self.chat}、{self.state['failures']}")
            time.sleep(0.1)

    def start(self) -> None:
        self.run("ai/start", service="chat")
        self.until(lambda: self.chat == "利用可能")

    def end(self) -> None:
        self.run("ai/end", service="chat")
        self.until(lambda: self.chat == "停止中")

    def say(self, message: str) -> str:
        """1件を送り、返答が終わるまで待って、その文章を返す。"""
        fields = self.ask("meta")["forms"]["chat"]["fields"]
        params = {f["key"]: f["default"] for f in fields if f["kind"] == "number"} | {"system": "", "images": []}
        job = self.run(
            "jobs/submit", session="restoration", conversation=self.state["workspace"]["conversation"],
            request_id=f"request-{time.monotonic_ns()}", service="chat", params={**params, "message": message},
        )["data"]["job"]  # fmt: skip

        def answer() -> dict[str, Any]:
            return next(m for m in self.state["workspace"]["messages"] if m["job"] == job and m["role"] == "assistant")

        self.until(lambda: answer()["state"] != "writing")
        return answer()["text"]


class RestoredServer(AppServer):
    """復元して動いている管理画面。起動と終了は、復元処理が行う。"""

    def __init__(self, port: int) -> None:
        self.port = port
        self.url = f"http://127.0.0.1:{port}/"


def shot(page: Page, name: str) -> None:
    """報告書に載せる画像。`--shots` を付けたときだけ残す。"""
    if os.environ.get(SHOTS):
        page.screenshot(PROJECT / "docs" / "screenshots" / name)
