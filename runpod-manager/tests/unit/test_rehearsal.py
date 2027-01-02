"""予行演習の操作。復元そのものは、ほかの試験で確かめる。"""

import contextlib
import io
import json
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from rehearsal.__main__ import main
from rehearsal.stage import PORTS, Stage
from restore.japanese import GUIDE, make_notebooks
from restore.kit import RESTORER
from runpod_manager.modes import Mode
from runpod_manager.web import launcher
from tests.live import free_port, other_server
from tests.restoring import Restoring, snapshot, unreadable, without_real_software

_RUN = Stage.run
# 取り消しになる答え。None は、答えを入力できない場所から呼ばれたとき
REFUSALS = ("n", "", None)


class Rehearsal(Restoring):
    def setUp(self) -> None:
        super().setUp()
        self.stage = Stage(self.folder / "予行 演習")
        self.stage.folder.mkdir()
        self.persistent.rename(self.stage.persistent)
        self.stage.config.write_text(json.dumps({"volume_id": self.volume_id}), encoding="utf-8")
        self.used: list[list[str]] = []

        def run(stage: Stage, name: str, *more: str) -> int:
            self.used.append(stage.command(name, *more))
            # 起動まではせず、復元処理を呼ぶところまでを確かめる
            return 0 if name in ("start", "check") else subprocess.run(self.used[-1], capture_output=True).returncode

        replaced = mock.patch.object(Stage, "run", run)
        replaced.start()
        self.addCleanup(replaced.stop)

    def run_main(self, *arguments: str, answer: str | Callable[[str], str] | None = None) -> tuple[int, str]:
        """予行演習のコマンドを1つ実行し、終了コードと表示を返す。`answer` は、尋ねられたときの答えか、答えるまでにすること。"""
        shown = io.StringIO()
        replies = EOFError if answer is None else [answer] if isinstance(answer, str) else answer
        asked = mock.patch("builtins.input", side_effect=replies)
        with asked, contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            try:
                code = main([*arguments, "--folder", str(self.stage.folder)])
            except SystemExit as stopped:
                code = stopped.code
        return code, shown.getvalue()

    def make_work(self) -> Path:
        """復元した直後と同じ作業フォルダー。中には、配布したままの案内だけがある。"""
        with self.stage.area.locked():
            make_notebooks(self.stage.area)
        return self.stage.area.notebooks

    def assert_refused(self, *expected: str) -> None:
        """取り消すと、ファイルも、動いているサービスも、前のまま変わらない。"""
        before = snapshot(self.stage.folder)
        for answer in REFUSALS:
            with self.subTest(answer=answer):
                code, text = self.run_main("reset", answer=answer)
                self.assertEqual(code, 1, text)
                for part in (*expected, "何も消していません"):
                    self.assertIn(part, text)
        self.assertEqual(snapshot(self.stage.folder), before)
        self.assertEqual(self.used, [], "取り消したのに、サービスを終了させる処理を呼んでいます")

    def test_ports_are_kept(self) -> None:
        """案内に出たとおりに番号を変えると、次からも同じ番号を使う。誤った番号は残さない"""
        self.assertEqual(self.run_main("start", "--manager-port", "8801")[0], 0)
        self.assertEqual(self.run_main("start", "--jupyter-port", "8901")[0], 0)
        for wrong in ("80", "x", "70000"):
            code, text = self.run_main("start", "--manager-port", wrong)
            self.assertEqual(code, 2)
            self.assertIn("1024〜65535", text)
        self.assertEqual(self.run_main("check")[0], 0)
        names = ("--manager-port", "--jupyter-port")
        found = [tuple(int(command[command.index(name) + 1]) for name in names) for command in self.used]
        self.assertEqual(found, [(8801, PORTS["jupyter_port"]), (8801, 8901), (8801, 8901)])

    def test_kind_of_screen(self) -> None:
        """第4回T02：管理画面の種類は、付けたときだけ復元処理に渡す。代わりの推論サーバーは、頼んだときだけ、専用の場所に用意する"""
        place = self.stage.folder / "simulated-chat"
        before = snapshot(self.stage.folder)
        self.assertEqual(self.run_main("start")[0], 0)
        self.assertEqual(self.run_main("check", "--mode", "gemma", "--simulate-chat")[0], 0)
        code, text = self.run_main("start", "--simulate-chat")
        self.assertEqual((code, "--mode gemma と一緒に" in text), (2, True), text)
        self.assertEqual(snapshot(self.stage.folder), before, "頼んでいないのに、代わりのモデルを作っています")

        given = ("--mode", "gemma", "--simulate-chat")
        self.assertEqual(self.run_main("start", *given)[0], 0)
        lock = json.loads((place / "rehearsal.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["port"], 18080, "本物の番号（8080）と取り違えるおそれがあります")
        added = set(snapshot(self.stage.persistent)) - {name.removeprefix("persistent/") for name in before}
        self.assertEqual({name.rpartition("/")[0] for name in added}, {
            "models/gemma-rehearsal/rehearsal", "models/llama-rehearsal/rehearsal",
        })  # fmt: skip
        # 動いている間に作り直すと、届いた内容の控えが消える
        (place / "requests.jsonl").write_text("{}\n", encoding="utf-8")
        self.assertEqual(self.run_main("switch", self.release, *given)[0], 1)  # まだ復元していない
        self.assertEqual((place / "requests.jsonl").read_text(encoding="utf-8"), "{}\n")

        words = [command[4 : command.index("--rehearsal")] for command in self.used]
        self.assertEqual(words, [
            [], ["--mode", "gemma"], [*given, str(place)], [self.release, *given, str(place)],
        ])  # fmt: skip

    def test_chat_cleans_up_only_its_own(self) -> None:
        """第4回T02：会話の模擬試験は、もとからあるファイルに触れず、自分で作った場所だけを片付ける"""
        mine = self.stage.folder / "chat" / "大切なメモ.txt"
        mine.parent.mkdir()
        mine.write_text("消さないでください", encoding="utf-8")
        before = snapshot(self.stage.folder)
        port, other = free_port(), other_server(0)
        opened, results = threading.Event(), []
        with mock.patch.object(launcher, "open_browser", lambda _: opened.set()):
            used = threading.Thread(target=lambda: results.append(self.run_main("chat", "--chat-port", str(port))))
            used.start()
            self.assertTrue(opened.wait(20))
            self.assertEqual(launcher.running_mode(port), Mode.GEMMA)
            self.assertNotEqual(snapshot(self.stage.folder), before)
            self.assertEqual(launcher.stop(port), 0)
            used.join(20)
        self.assertEqual([code for code, _ in results], [0], results)
        self.assertEqual(snapshot(self.stage.folder), before)

        # ほかのソフトが番号を使っているときは、この操作で使える項目の名前を案内する
        with other:
            code, text = self.run_main("chat", "--chat-port", str(other.getsockname()[1]))
        self.assertEqual((code, "--chat-port" in text), (1, True), text)
        self.assertEqual(snapshot(self.stage.folder), before)

    def test_not_prepared(self) -> None:
        """準備の前に起動しようとしたら、何も作らずに、先にすることを伝える"""
        self.stage.config.unlink()
        before = snapshot(self.stage.folder)
        for more in ((), ("--manager-port", "8801"), ("--mode", "gemma", "--simulate-chat")):
            code, text = self.run_main("start", *more)
            self.assertEqual(code, 1)
            self.assert_explained(text, "用意がありません", "prepare を実行してください")
        self.assertEqual(snapshot(self.stage.folder), before)

    def test_reset_asks_about_user_files(self) -> None:
        """復元02：空にする前に、作業フォルダーの自分のファイルを示して確かめる。永続領域には触れない"""
        before = snapshot(self.stage.persistent)
        self.assertIn("もともと空", self.run_main("reset")[1])
        work = self.make_work()
        # JupyterLabが自動で作る控えは数えない。名前の似た、自分のフォルダーは数える
        for name in ("自分の ノート.ipynb", ".ipynb_checkpoints/自動の控え.ipynb", "旧.ipynb_checkpoints/古い メモ.txt"):
            (work / name).parent.mkdir(exist_ok=True)
            (work / name).write_text("大切", encoding="utf-8")
        self.assert_refused("2件のファイル", "自分の ノート.ipynb", "旧.ipynb_checkpoints/古い メモ.txt")
        # 終了できなかったときも、消さない
        ready = snapshot(self.stage.folder)
        with mock.patch.object(Stage, "run", return_value=1):
            self.assertEqual(self.run_main("reset", answer="y")[0], 1)
        self.assertEqual(snapshot(self.stage.folder), ready)
        code, text = self.run_main("reset", answer="y")
        self.assertEqual(code, 0, text)
        self.assertNotIn(GUIDE, text, "配布したままの案内を、利用者のファイルに数えています")
        self.assertEqual(list(self.stage.temporary.iterdir()), [])
        # 配布したままの案内だけなら、尋ねない
        self.make_work()
        code, text = self.run_main("reset")
        self.assertEqual(code, 0, text)
        self.assertNotIn("y を入力", text)
        self.assertEqual(list(self.stage.temporary.iterdir()), [])
        self.assertEqual(snapshot(self.stage.persistent), before)

    def test_reset_asks_about_a_changed_guide(self) -> None:
        """復元02：書き換えた案内と、同じ名前の別のファイルは、名前を示して確かめる。取り消せば何も変わらない"""
        kept = snapshot(self.stage.persistent)
        guide = self.make_work() / GUIDE
        original = guide.read_bytes()
        changed = {
            "書き足した": original + "\n追記\n".encode(),
            "1文字だけ変えた": original.replace("手".encode(), "足".encode(), 1),
            "終わりの1文字を消した": original[:-1],
            "中身を空にした": b"",
            "同じ名前の別の内容": "自分のメモ".encode("utf-16"),
        }
        for case, data in changed.items():
            self.assertNotEqual(data, original)
            guide.write_bytes(data)
            with self.subTest(case=case):
                self.assert_refused("1件のファイル", GUIDE)
        self.assertEqual(self.run_main("reset", answer="y")[0], 0)
        self.assertEqual(list(self.stage.temporary.iterdir()), [])
        self.assertEqual(snapshot(self.stage.persistent), kept)

    def test_reset_counts_the_changed_guide_too(self) -> None:
        """復元02：ほかのファイルと一緒なら、書き換えた案内も数に入れる。件数が多くても、案内の名前は隠れない"""
        work = self.make_work()
        with (work / GUIDE).open("ab") as file:
            file.write("\n追記\n".encode())
        (work / "復元 日本語メモ.txt").write_text("大切", encoding="utf-8")
        self.assert_refused("2件のファイル", GUIDE, "復元 日本語メモ.txt")
        for number in range(1, 12):
            (work / f"{number:02}.txt").write_text("x", encoding="utf-8")
        self.assert_refused("13件のファイル", GUIDE, "ほか3件")
        if work.with_name("NOTEBOOKS").exists():  # 大文字と小文字を区別しないWindowsでは、名前が少し違っても同じ場所
            work.rename(work.with_name("Notebooks"))
            self.assert_refused("13件のファイル", GUIDE)

    def test_reset_stops_when_it_cannot_read(self) -> None:
        """復元02：案内やフォルダーを読み取れなければ、尋ねずに中止し、原因と次の操作を示す。何も変わらない"""
        work = self.make_work()
        (work / "復元 日本語メモ.txt").write_text("大切", encoding="utf-8")
        (work / "資料").mkdir()
        (work / "資料" / "表.csv").write_text("1,2", encoding="utf-8")
        before = snapshot(self.stage.folder)
        for path in (work / GUIDE, work / "資料", work):
            with self.subTest(path=path.name):
                with unreadable(path):
                    code, text = self.run_main("reset", answer="y")
                self.assertEqual(code, 1, text)
                self.assert_explained(text, path.name, "読み取れない", "何も消していません", "もう一度", "PermissionError")
                self.assertNotIn("y を入力", text)
        self.assertEqual(snapshot(self.stage.folder), before)
        self.assertEqual(self.used, [], "中止したのに、サービスを終了させる処理を呼んでいます")

    def test_reset_keeps_what_was_not_shown(self) -> None:
        """復元02：確かめている間に書き換えた案内や増えたファイルは、消す直前に見つけ、何も消さずに止まる"""
        work = self.make_work()
        guide, original = work / GUIDE, (work / GUIDE).read_bytes()
        shown = work / "復元 日本語メモ.txt"

        def change(_: object) -> str:
            guide.write_bytes(original + "\n追記\n".encode())
            (work / "新しいメモ.txt").write_text("大切", encoding="utf-8")
            return "y"

        def refused(done: tuple[int, str]) -> None:
            code, text = done
            self.assertEqual(code, 1, text)
            self.assert_explained(
                text, "確かめている間に", GUIDE, "新しいメモ.txt", "何も消していません", "終了した状態", "もう一度"
            )
            self.assertEqual((guide.stat().st_size > len(original), (work / "新しいメモ.txt").exists()), (True, True))

        shown.write_text("消してよい", encoding="utf-8")
        refused(self.run_main("reset", answer=change))
        self.assertTrue(shown.exists())
        self.assertEqual([command[3] for command in self.used], ["stop"])
        # 尋ねずに進んだときも、終了させている間の保存を見逃さない
        for path in (shown, work / "新しいメモ.txt"):
            path.unlink()
        guide.write_bytes(original)
        with mock.patch.object(Stage, "run", lambda stage, name: change(name) and 0):
            refused(self.run_main("reset"))
        # 見せたファイルが減っただけなら、そのまま進む
        code, text = self.run_main("reset", answer=lambda _: (work / "新しいメモ.txt").unlink() or "y")
        self.assertEqual(code, 0, text)
        self.assertEqual(list(self.stage.temporary.iterdir()), [])

    def test_interruption_is_explained_once(self) -> None:
        """復元05：Ctrl+C のときは、復元処理が片付けて案内するのを待ち、同じ案内を重ねない"""
        process = mock.Mock(**{"wait.side_effect": [KeyboardInterrupt(), 130]})
        with mock.patch.object(Stage, "run", _RUN), mock.patch("rehearsal.stage.subprocess.Popen", return_value=process):
            self.assertEqual(self.run_main("start"), (130, ""))
        process.kill.assert_not_called()

    def test_unexpected_failures_are_explained(self) -> None:
        """書き込めないときや、想定していない失敗でも、英語のままにせず、原因と次の操作を示す"""
        with mock.patch("rehearsal.stage.write_json", side_effect=PermissionError(13, "だめ")):
            code, text = self.run_main("start", "--manager-port", "8801")
        self.assertEqual(code, 1)
        self.assert_explained(text, "予行演習の用意", "読み書きに失敗しました", "だめ")
        with mock.patch("rehearsal.stage.prepare", side_effect=ValueError("謎")):
            code, text = self.run_main("prepare")
        self.assertEqual(code, 1)
        text, _, raw = text.partition("  原文 ")
        self.assert_explained(text, "予行演習の用意", "想定していない問題", "ValueError")
        self.assertIn("ValueError: 謎", raw)

    def test_wrong_places(self) -> None:
        """復元04：復元処理を取り出せないときも、ない、空、別の場所、番号の違い、読み取り不能を区別し、何も作らない"""
        place, kept = self.stage.persistent, self.stage.folder / "控え"
        place.rename(kept)

        def refused(*expected: str) -> None:
            before = snapshot(self.stage.folder)
            for name in ("check", "start"):
                code, text = self.run_main(name)
                self.assertEqual(code, 1, text)
                self.assert_explained(text, "復元元の点検", *expected)
            self.assertEqual(snapshot(self.stage.folder), before)
            self.assertFalse(self.stage.temporary.exists())

        refused("見つかりません", "空のフォルダーを作って進めないで", "prepare を実行して")
        self.assertFalse(place.exists(), "永続領域の代わりのフォルダーを作っています")
        place.write_bytes(b"x")
        refused("フォルダーではなくファイル")
        place.unlink()
        place.mkdir()
        refused("空のフォルダーです", "prepare を実行して")
        (place / "写真.png").write_bytes(b"x")
        refused("目印（setup/volume.json）がありません", "（--folder）")
        (place / "setup").mkdir()
        (place / "setup" / "volume.json").write_text('{"volume_id": "0a1b-2c3d-4e5f"}', encoding="utf-8")
        refused("識別番号が、指定と違います", "rehearsal.json の volume_id")
        with mock.patch("restore.kit.os.scandir", side_effect=PermissionError(13, "Permission denied")):
            refused("ありますが、読み取れません", "Permission denied")
        self.assertEqual(self.used, [])

    def test_restored_copy_is_used_without_the_source(self) -> None:
        """永続領域がなくなっても、終了と状態の確認はできる。壊れた版のものは使わない"""
        with without_real_software():
            self.temporary = self.stage.temporary
            self.persistent = self.stage.persistent
            self.assertEqual(self.run_command("start")[0], 0)
        [version] = self.stage.area.versions()
        self.stage.persistent.rename(self.stage.folder / "控え")
        for name in ("status", "stop", "url", "switch"):
            self.assertEqual(self.stage.restorer(name), version.folder / RESTORER)
        self.assertEqual(self.run_main("stop")[0], 0)
        self.assertEqual(self.run_main("start")[0], 1)
        with (version.folder / RESTORER).open("ab") as file:
            file.write(b"x")
        code, text = self.run_main("stop")
        self.assertEqual(code, 1)
        self.assert_explained(text, "見つかりません")

    def test_broken_restorer_is_not_used(self) -> None:
        """復元05：壊れている復元処理は動かさず、使える版のものを使う"""
        older = self.release
        with mock.patch.object(self, "persistent", self.stage.persistent):
            newer = self.add_release("2")
        releases = self.stage.kit.releases_folder
        self.assertEqual(self.stage.restorer("start"), releases / newer / RESTORER)
        self.assertEqual(self.stage.restorer("start", older), releases / older / RESTORER)
        with (releases / newer / RESTORER).open("ab") as file:
            file.write(b"x")
        self.assertEqual(self.stage.restorer("start"), releases / older / RESTORER)
        (releases / older / RESTORER).unlink()
        code, text = self.run_main("start")
        self.assertEqual(code, 1)
        self.assert_explained(text, "壊れていない版がありません", "prepare を実行してください")
