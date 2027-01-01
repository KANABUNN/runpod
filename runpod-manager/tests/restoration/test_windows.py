"""Windowsでの通し試験。利用者と同じ `rehearsal.ps1` から、本物の一式を復元する。"""

import http.client
import json
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from prepare.bundle import manager_files
from rehearsal import chat
from restore import processes
from restore.japanese import GUIDE
from restore.machine import Machine
from restore.runtime import INFERENCE
from tests.e2e.cdp import Chrome
from tests.e2e.screen import Screen
from tests.restoration.lab_screen import LabScreen
from tests.restoration.support import (
    MENUS, NOTE_CODE, NOTE_OUTPUT, TEXT, ChatManager, RestoredServer, Sandbox, fact, folder_size, killed_at, newest_record,
    run, shot,
)  # fmt: skip
from tests.restoring import MIB, free_port, snapshot, unreadable

THEMES = "@jupyterlab/apputils-extension:themes"


def personal_places() -> dict[str, object]:
    """普段使いのJupyterやIPythonの設定がある場所。中身ごと比べる。"""
    home, roaming, common = (Path(os.environ[name]) for name in ("USERPROFILE", "APPDATA", "PROGRAMDATA"))
    places = (home / ".jupyter", home / ".ipython", roaming / "jupyter", common / "jupyter", roaming / "jupyterlab-desktop")
    return {str(place): snapshot(place) if place.is_dir() else place.exists() for place in places}


def ask(url: str, method: str, path: str, body: object = None, token: str = "") -> object:
    host = url.split("/")[2]
    connection = http.client.HTTPConnection(host, timeout=20)
    try:
        headers = {"Content-Type": "application/json", **({"Authorization": f"token {token}"} if token else {})}
        connection.request(method, path, None if body is None else json.dumps(body), headers)
        response = connection.getresponse()
        data = response.read()
        if response.status >= 400:
            raise AssertionError(f"{path}：{response.status} {data[:300]!r}")
        return json.loads(data) if data else None
    finally:
        connection.close()


class OnWindows(unittest.TestCase):
    box: Sandbox

    @classmethod
    def setUpClass(cls) -> None:
        if os.name != "nt":
            raise unittest.SkipTest("Windows用の試験")
        cls.personal = personal_places()
        cls.box = Sandbox()

    @classmethod
    def tearDownClass(cls) -> None:
        if left := cls.box.close():
            raise AssertionError(f"後片付けが終わっていません：{left}")

    def assert_explained(self, text: str, *expected: str) -> None:
        for part in ("中止しました。", "失敗した工程", "原因", "影響", "次の操作", *expected):
            self.assertIn(part, text)
        self.assertNotIn("Traceback", text.partition("  原文 ")[0])

    def running(self) -> dict[str, dict | None]:
        """起動の記録にある処理のうち、いまも動いているもの。"""
        found = {}
        for path in self.box.area.run.glob("*.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            found[path.stem] = record if processes.alive(record["pid"], record["started"]) else None
        return found


class Lifecycle(OnWindows):
    """1から順に、続きとして行う。"""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.chrome = Chrome()
        cls.addClassCleanup(cls.chrome.close)

    def screen(self) -> Screen:
        return Screen(self.chrome.new_page(), RestoredServer(self.box.ports["manager_port"]))

    def lab(self) -> LabScreen:
        lab = LabScreen(self.chrome.new_page(), self.box.lab_url)
        lab.open()
        return lab

    def test_1_first_start(self) -> None:
        """復元01：空の一時領域から復元し、日本語の管理画面とJupyterLabが開く"""
        box = self.box
        before = snapshot(box.persistent)
        self.assertFalse(box.temporary.exists())
        done = box.script("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("使えるようになりました", done.text)
        self.assertRegex(done.text, r"模擬 +復元元の接続")
        self.assertRegex(done.text, r"模擬 +GPU")
        self.assertEqual(snapshot(box.persistent), before, "永続領域が変わっています")

        record = newest_record(box.area.logs)
        fact("Windows／初回の復元と起動", f"{record['seconds']:.1f}秒")
        for step in record["steps"]:
            fact(f"Windows／初回の内訳／{step['name']}", f"{step['seconds']:.1f}秒")
        count, size = folder_size(box.temporary)
        fact("Windows／復元後の一時領域", f"{size / MIB:,.0f} MiB（{count:,}ファイル）")
        manifest = json.loads((box.stage.kit.releases_folder / box.release / "manifest.json").read_bytes())
        fact("Windows／必要な空き容量の見込み", f"{manifest['targets']['windows-amd64']['needed_bytes'] / MIB:,.0f} MiB")
        self.assertLess(size, manifest["targets"]["windows-amd64"]["needed_bytes"])

        screen = self.screen()
        screen.open()
        self.assertEqual(screen.page.evaluate("document.documentElement.lang"), "ja")
        self.assertIn("デモ・実機未接続", screen.page.evaluate("document.body.innerText"))
        self.assertEqual({state["state"] for state in ask(screen.url, "GET", "/api/state")["services"]}, {"stopped"})
        shot(screen.page, "55-restored-manager.png")
        lab = self.lab()
        self.assertEqual(lab.menus, MENUS)
        self.assertEqual(lab.files, [GUIDE])

    def test_2_japanese(self) -> None:
        """復元06：JupyterLabの日本語メニュー、フォント、日本語名と空白を含むファイルの保存と開き直し、計算"""
        lab = self.lab()
        for selector in ("#jp-MainMenu .lm-MenuBar-itemLabel", ".jp-DirListing-itemText"):
            self.assertTrue(lab.fonts(selector), "日本語を描いたフォントが分かりません")
        fact("Windows／画面の日本語を描いたフォント", "、".join(lab.fonts("#jp-MainMenu .lm-MenuBar-itemLabel")))
        name, note = "日本語 メモ（試験）.txt", "日本語 ノート 1.ipynb"
        lab.new_from_launcher("テキストファイル")
        lab.write_text(TEXT)
        lab.save_as(name)
        self.assertEqual((self.box.area.notebooks / name).read_text(encoding="utf-8"), TEXT)
        lab.close_tab()
        lab.open_file(name)
        lab.wait_for_text(TEXT)

        lab.new_from_launcher("Python 3 (ipykernel)")
        self.assertEqual(lab.run_cell(NOTE_CODE), NOTE_OUTPUT)
        lab.save_as(note)
        shot(lab.page, "56-restored-jupyterlab.png")
        lab.close_tab()
        lab.open_file(note)
        self.assertEqual(lab.outputs(), NOTE_OUTPUT)
        self.assertIn(note, lab.files)
        saved = json.loads((self.box.area.notebooks / note).read_text(encoding="utf-8"))
        self.assertIn("名前", "".join(saved["cells"][0]["source"]))
        self.assertEqual(personal_places(), self.personal, "普段使いの設定が変わっています")

    def test_3_only_this_machine(self) -> None:
        """復元07：管理画面もJupyterLabも127.0.0.1だけで待ち受け、外部と通信していない"""
        table = subprocess.run(["netstat", "-ano"], capture_output=True, text=True, errors="replace").stdout
        rows = [line.split() for line in table.splitlines()]
        numbers = {str(pid) for pid in processes.running_in(self.box.area.versions_folder)}
        self.assertGreaterEqual(len(numbers), 2)
        mine = [row for row in rows if row and row[-1] in numbers and row[0].startswith("TCP")]
        self.assertTrue(mine)
        for row in mine:
            self.assertTrue(row[1].startswith("127.0.0.1:"), row)
            self.assertTrue(row[2].startswith(("127.0.0.1:", "0.0.0.0:0")), row)

    def test_4_again(self) -> None:
        """復元03：そのまま再実行しても、取り直し、二重起動、設定の初期化が起きない"""
        box = self.box
        screen = self.screen()
        screen.open("settings")
        screen.theme("dark")
        screen.page.wait("document.documentElement.dataset.theme === 'dark'")
        theme = box.stage.kit.settings / "manager" / "appearance.json"
        self.assertEqual(json.loads(theme.read_text(encoding="utf-8")), {"theme": "dark"})
        before, running = snapshot(box.persistent), self.running()
        built = (box.area.versions_folder / box.release / "installed.json").stat().st_mtime_ns
        notes = snapshot(box.area.notebooks)
        done = box.script("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(done.text.count("起動済み"), 2, done.text)
        self.assertIn("取り込みと導入はしない", done.text)
        self.assertEqual(self.running(), running, "別の処理として起動し直しています")
        self.assertEqual((box.area.versions_folder / box.release / "installed.json").stat().st_mtime_ns, built)
        self.assertEqual(snapshot(box.persistent), before)
        self.assertEqual(snapshot(box.area.notebooks), notes)
        fact("Windows／そのままの再実行", f"{newest_record(box.area.logs)['seconds']:.1f}秒")

        stopped = box.script("stop")
        self.assertEqual(stopped.code, 0, stopped.text)
        self.assertEqual(self.running(), {})
        done = box.script("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertNotIn("起動済み", done.text)
        fact("Windows／終了してからの再起動（復元済み）", f"{newest_record(box.area.logs)['seconds']:.1f}秒")

    def test_5_recreated(self) -> None:
        """復元02：一時領域だけを空にしても、同じ一式から再現できる。設定とモデルは変わらない"""
        box = self.box
        lab = box.stage.area.run / "jupyterlab-token"
        url, token = f"http://127.0.0.1:{box.ports['jupyter_port']}/", lab.read_text(encoding="ascii")
        chosen = '{"theme": "JupyterLab Dark"} // 利用者の設定'
        ask(url, "PUT", f"/lab/api/settings/{THEMES}", {"raw": chosen}, token)
        saved = box.script("save-settings")
        self.assertEqual(saved.code, 0, saved.text)
        self.assertIn("控え 0001", saved.text)
        first = json.loads((box.area.versions_folder / box.release / "installed.json").read_text(encoding="utf-8"))
        before = snapshot(box.persistent)
        self.assertIn("models/ダミーモデル（試験用） 本物ではありません/ダミー 重み1.safetensors", before)

        emptied = box.script("reset", "--yes")
        self.assertEqual(emptied.code, 0, emptied.text)
        self.assertEqual(list(box.temporary.iterdir()), [])
        self.assertEqual(self.running(), {})
        done = box.script("start")
        self.assertEqual(done.code, 0, done.text)
        fact("Windows／一時領域を空にしてからの復元と起動", f"{newest_record(box.area.logs)['seconds']:.1f}秒")
        self.assertEqual(snapshot(box.persistent), before, "永続領域が変わっています")
        second = json.loads((box.area.versions_folder / box.release / "installed.json").read_text(encoding="utf-8"))
        self.assertEqual(second["files"], first["files"], "1回目と違うものができています")

        screen = self.screen()
        screen.open()
        self.assertEqual(screen.page.evaluate("document.documentElement.dataset.theme"), "dark")
        token = lab.read_text(encoding="ascii")
        self.assertEqual(ask(url, "GET", f"/lab/api/settings/{THEMES}", None, token)["raw"], chosen)
        self.assertEqual(self.lab().menus, MENUS)

    def test_6_stop(self) -> None:
        """復元07：終了すると、起動したものも合言葉も残らない。普段使いの設定は変わらない"""
        done = self.box.script("stop")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(processes.running_in(self.box.folder), [])
        self.assertEqual([p.name for p in self.box.area.run.iterdir()], [])
        self.assertIn("停止中", self.box.script("status").text)
        self.assertEqual(personal_places(), self.personal, "普段使いの設定が変わっています")

    def test_7_nothing_to_lose(self) -> None:
        """復元02：復元処理が置いたままの案内しかなければ、尋ねずに空にする。永続領域は変わらない"""
        box = self.box
        self.assertEqual([path.name for path in box.area.notebooks.iterdir()], [GUIDE])
        before = snapshot(box.persistent)
        done = box.script("reset")
        self.assertEqual(done.code, 0, done.text)
        self.assertNotIn("y を入力", done.text)
        self.assertEqual(list(box.temporary.iterdir()), [])
        self.assertEqual(snapshot(box.persistent), before, "永続領域が変わっています")


class Reset(OnWindows):
    """空にする前の確認。JupyterLabの画面で案内を書き換えてから、利用者と同じ操作で試す。"""

    def state(self) -> tuple[object, ...]:
        """取り消す前後で比べるもの。動いている処理、復元した版、作業フォルダーと永続領域の中身。"""
        shown = self.box.run("status").text
        self.assertEqual(shown.count("起動中"), 2, shown)
        self.assertNotIn("応答がありません", shown)
        area = self.box.area
        return self.running(), area.versions(), snapshot(area.notebooks), snapshot(self.box.persistent)

    def test_asks_before_emptying(self) -> None:
        """復元02：書き換えた案内は、名前を示して確かめる。取り消しても、読めずに中止しても、サービスとファイルは前のまま"""
        box, other = self.box, "復元 日本語メモ（追試）.txt"
        done = box.script("start")
        self.assertEqual(done.code, 0, done.text)
        with Chrome() as chrome:
            lab = LabScreen(chrome.new_page(), box.lab_url)
            lab.open()
            lab.open_file(GUIDE)
            lab.write_text("大切な追記")
            lab.save()
        guide = box.area.notebooks / GUIDE
        self.assertIn("大切な追記", guide.read_text(encoding="utf-8"))

        before = self.state()
        for given in ("n\n", "\n", ""):
            with self.subTest(given=given):
                done = box.script("reset", given=given)
                self.assertEqual(done.code, 1, done.text)
                for part in ("1件のファイル", GUIDE, "何も消していません"):
                    self.assertIn(part, done.text)
                self.assertEqual(self.state(), before)
        with unreadable(guide):
            done = box.script("reset", given="y\n")
        self.assertEqual(done.code, 1, done.text)
        self.assert_explained(done.text, GUIDE, "読み取れない", "何も消していません", "PermissionError")
        self.assertEqual(self.state(), before)

        url, token = f"http://127.0.0.1:{box.ports['jupyter_port']}/", (box.area.run / "jupyterlab-token").read_text("ascii")
        ask(url, "PUT", f"/api/contents/{quote(other)}", {"type": "file", "format": "text", "content": TEXT}, token)
        before = self.state()
        done = box.script("reset", given="n\n")
        self.assertEqual(done.code, 1, done.text)
        for part in ("2件のファイル", GUIDE, other):
            self.assertIn(part, done.text)
        self.assertEqual(self.state(), before)

        kept = snapshot(box.persistent)
        for part in ("setup/settings/manager/appearance.json", "setup/releases/", "models/ダミーモデル（試験用）"):
            self.assertTrue(any(name.startswith(part) for name in kept), f"比べる対象に {part} がありません")
        done = box.script("reset", given="y\n")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(list(box.temporary.iterdir()), [])
        self.assertEqual(processes.running_in(box.folder), [])
        self.assertEqual(snapshot(box.persistent), kept, "永続領域が変わっています")


class Faults(OnWindows):
    def refused(self, *expected: str, more: tuple[str, ...] = ()) -> None:
        box = self.box
        before = snapshot(box.folder)
        done = run([*box.command("start"), *more])
        self.assertEqual(done.code, 1, done.text)
        self.assert_explained(done.text, *expected)
        self.assertEqual(snapshot(box.folder), before)
        self.assertFalse(box.temporary.exists(), "一時領域を作っています")

    def test_wrong_places(self) -> None:
        """復元04：見つからない・空・別の場所・識別番号の違い・読み取り不能を区別し、書き込みを始めない"""
        folder = self.box.folder
        empty, other, missing = folder / "空の 場所", folder / "別の 場所", folder / "ない 場所"
        empty.mkdir()
        other.mkdir()
        (other / "写真.png").write_bytes(b"x")
        self.refused("見つかりません", more=("--persistent", str(missing)))
        self.assertFalse(missing.exists())
        self.refused("空のフォルダー", more=("--persistent", str(empty)))
        self.refused("目印（setup/volume.json）がありません", more=("--persistent", str(other)))
        self.refused("識別番号が、指定と違います", more=("--volume-id", "aaaa-bbbb-cccc"))
        # 利用者の操作でも同じになるか。復元処理も永続領域にあるので、入口の側で見分ける
        kept = folder / "控え"
        self.box.persistent.rename(kept)
        for expected in ("見つかりません", "空のフォルダー"):
            before = snapshot(folder)
            done = self.box.script("start")
            self.assertEqual(done.code, 1, done.text)
            self.assert_explained(done.text, expected, "prepare を実行して")
            self.assertEqual(snapshot(folder), before)
            self.assertEqual(self.box.persistent.exists(), expected == "空のフォルダー")
            self.box.persistent.mkdir(exist_ok=True)
        self.box.persistent.rmdir()
        kept.rename(self.box.persistent)
        with unreadable(self.box.persistent / "setup"):
            done = self.box.script("start")
        self.assertEqual(done.code, 1, done.text)
        self.assert_explained(done.text, "ありますが、読み取れません", "PermissionError")
        self.assertFalse(self.box.temporary.exists())

    def test_without_python(self) -> None:
        """復元05：Pythonがない、または古いときは、何も作らずに、導入の方法を示す"""
        system = Path(os.environ["SYSTEMROOT"]) / "System32"
        old = self.box.folder / "古いPythonの代わり"
        old.mkdir()
        (old / "python.cmd").write_text("@exit /b 1\n", encoding="ascii")
        before = snapshot(self.box.persistent)
        for path in (str(system), f"{old};{system}"):
            with self.subTest(path=path):
                done = self.box.script("start", path=path)
                self.assertEqual(done.code, 1, done.text)
                self.assertIn("Python 3.12 以上が見つかりません。", done.text)
                self.assertIn("https://www.python.org/downloads/", done.text)
        self.assertEqual(snapshot(self.box.persistent), before)
        self.assertFalse(self.box.temporary.exists())

    def test_damage_and_space(self) -> None:
        """復元05：配布物の欠落・破損と容量不足は、復元を始める前に原因と対処が分かる"""
        release = self.box.stage.kit.releases_folder / self.box.release
        python = release / "python-windows-amd64.tar.gz"
        data = python.read_bytes()
        python.write_bytes(data[: len(data) // 2])
        self.refused("python-windows-amd64.tar.gz", "一覧表と一致しません", "prepare を実行して")
        middle = len(data) // 2
        python.write_bytes(data[:middle] + bytes([data[middle] ^ 1]) + data[middle + 1 :])
        done = self.box.run("check")
        self.assertEqual(done.code, 1)
        self.assertIn("中身のハッシュ値が違います", done.text)
        python.write_bytes(data)
        self.assertEqual(self.box.run("check").code, 0)
        self.refused("空きが足りません", "空きは 100 MiB", more=("--simulate-free-mib", "100"))


class Interrupted(OnWindows):
    # 強制終了する工程と、始まってから待つ秒数
    moments = (("展開", 1.0), ("JupyterLabと日本語パックの導入", 5.0))

    def test_killed_and_retried(self) -> None:
        """復元05：展開中と導入中に強制終了しても、半端な版を起動せず、次の実行で復元できる"""
        self.kill_and_retry()

    def kill_and_retry(self) -> None:
        box = self.box
        before = snapshot(box.persistent)
        for stage, delay in self.moments:
            killed_at(box.command("start"), stage, delay)
            with self.subTest(stage=stage):
                self.assertTrue((box.area.versions_folder / box.release).is_dir(), "強制終了が早すぎます")
                self.assertEqual(box.area.versions(), [], "半端な版を、完成したものとして扱っています")
                status = box.run("status")
                self.assertEqual(status.text.count("停止中"), 2, status.text)
                self.assertNotIn(box.release, status.text)
                refused = box.run("switch", box.release)
                self.assertEqual(refused.code, 1)
                self.assert_explained(refused.text, "すぐに使える版")
        done = box.run("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual({name: row["release"] for name, row in self.running().items()}, {
            "manager": box.release, "jupyterlab": box.release,
        })  # fmt: skip
        self.assertEqual(snapshot(box.persistent), before)
        self.assertEqual(list(box.area.work.iterdir()), [])


class InterruptedLate(Interrupted):
    moments = (("日本語表示の確認", 1.0),)

    def test_killed_and_retried(self) -> None:
        """復元05：日本語の確認中に強制終了しても、半端な版を起動せず、次の実行で復元できる"""
        self.kill_and_retry()


class BrokenUpdate(OnWindows):
    def test_goes_back_to_the_working_version(self) -> None:
        """復元05：新しい版が起動しなければ、動いていた正常版に戻り、原因と切り替え方が分かる"""
        box = self.box
        good = box.release
        done = box.run("start")
        self.assertEqual(done.code, 0, done.text)
        files = manager_files()
        files["runpod_manager/web/launcher.py"] = "raise RuntimeError('試験用の故障')\n".encode()
        with mock.patch("prepare.bundle.manager_files", return_value=files):
            bad = box.stage.prepare(offline=True)
        self.assertGreater(bad, good)
        before = snapshot(box.persistent)
        done = box.run("start")
        self.assertEqual(done.code, 1, done.text)
        self.assert_explained(
            done.text, "試験用の故障", f"前の版（管理画面 {good}、JupyterLab {good}）を起動し直しました",
            "いまは前の版で使えます", f"start --release {good}",
        )  # fmt: skip
        self.assertEqual({name: row["release"] for name, row in self.running().items()}, {"manager": good, "jupyterlab": good})
        state = ask(box.manager_url, "GET", "/api/state")
        self.assertIn("demo", state)
        self.assertEqual(box.area.current["release"], good)
        # 終了したあとでも、一時領域に残っている正常版へ、すぐに切り替えられる
        self.assertEqual(box.run("stop").code, 0)
        done = box.run("switch", good)
        self.assertEqual(done.code, 0, done.text)
        fact("Windows／残っている正常版への切り替え", f"{newest_record(box.area.logs)['seconds']:.1f}秒")
        self.assertEqual(snapshot(box.persistent), before, "永続領域が変わっています")


class ChatMode(OnWindows):
    """実モデル用の画面。1から順に、続きとして行う。推論サーバーとモデルは、模擬試験用の代わり。"""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.chat_port = free_port()
        # 前もって用意しておくと、予行演習は、これをそのまま使う
        chat.build(cls.box.folder / "simulated-chat", port=cls.chat_port, models=cls.box.stage.kit.models)
        cls.manager = ChatManager(cls.box.ports["manager_port"])
        cls.before = snapshot(cls.box.persistent)

    def test_1_restored_without_starting_the_ai(self) -> None:
        """第4回T11：一式から復元した実モデル用の画面が開く。復元と起動だけでは、会話AIも推論サーバーも動かない"""
        box = self.box
        done = box.script("start", "--mode", "gemma", "--simulate-chat")
        self.assertEqual(done.code, 0, done.text)
        self.assertRegex(done.text, r"合格 +管理画面の種類 +実モデル用（--mode gemma）。AIは起動しない")
        self.assertIn("実モデル用・模擬試験。AIは起動していません（会話・画像認識：停止中）", done.text)
        self.assertIn("AIを終了しても、Podの料金は続きます", done.text)
        self.assertEqual(self.manager.state["mode"], "gemma")
        self.assertTrue(Machine().port_is_free(self.chat_port))
        self.assertFalse((box.area.versions_folder / box.release / INFERENCE).exists())
        with Chrome() as chrome:
            screen = Screen(chrome.new_page(), RestoredServer(box.ports["manager_port"]))
            screen.open()
            shown = screen.page.evaluate("document.body.innerText")
        self.assertIn("模擬試験", shown)
        self.assertNotIn("デモ・実機未接続", shown)

    def test_2_ending_the_ai(self) -> None:
        """第4回T11：復元したものだけで会話AIが動き、返答する。AIを終了しても、管理画面とJupyterLabは続く"""
        before = self.running()
        self.manager.start()
        self.assertFalse(Machine().port_is_free(self.chat_port))
        self.assertIn("日本語で返事をしてください", self.manager.say("日本語で返事をしてください"))
        self.manager.end()
        self.assertTrue(Machine().port_is_free(self.chat_port))
        self.assertEqual(self.running(), before)
        self.assertEqual(self.box.run("status").text.count("起動中"), 2)

    def test_3_stopping_everything(self) -> None:
        """第4回T11：会話AIが動いている間の切り替えは断る。全サービスの停止では、推論サーバーもポートも残らない"""
        self.manager.start()
        before = self.running()
        done = self.box.script("start")
        self.assertEqual(done.code, 1, done.text)
        self.assert_explained(done.text, "AIが動いています（会話・画像認識）", "--mode gemma", "stop を実行")
        self.assertEqual((self.running(), self.manager.chat), (before, "利用可能"))
        done = self.box.script("stop")
        self.assertEqual(done.code, 0, done.text)
        fact("Windows／会話AI（模擬）を動かしたままの全サービスの終了", f"{done.seconds:.1f}秒")
        self.assertEqual(processes.running_in(self.box.folder), [])
        for port in (*self.box.ports.values(), self.chat_port):
            self.assertTrue(Machine().port_is_free(port), port)

    def test_4_default_is_still_the_demo(self) -> None:
        """第4回T11：次に何も付けずに起動すると、デモに戻る。永続領域は、最初から最後まで変わらない"""
        done = self.box.script("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("デモ・実機未接続。AIは起動していません", done.text)
        self.assertIn("demo", self.manager.state)
        self.assertEqual(snapshot(self.box.persistent), self.before, "永続領域が変わっています")
