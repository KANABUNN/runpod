"""予行演習の操作。復元そのものは、ほかの試験で確かめる。"""

import contextlib
import io
import json
import subprocess
from unittest import mock

from rehearsal.__main__ import main
from rehearsal.stage import PORTS, Stage
from restore.japanese import GUIDE
from restore.kit import RESTORER
from tests.restoring import Restoring, snapshot, without_real_software

_RUN = Stage.run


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

    def run_main(self, *arguments: str, answer: str | None = None) -> tuple[int, str]:
        """予行演習のコマンドを1つ実行し、終了コードと表示を返す。`answer` は、尋ねられたときの答え。"""
        shown = io.StringIO()
        asked = mock.patch("builtins.input", side_effect=[answer] if answer else EOFError)
        with asked, contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            try:
                code = main([*arguments, "--folder", str(self.stage.folder)])
            except SystemExit as stopped:
                code = stopped.code
        return code, shown.getvalue()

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

    def test_not_prepared(self) -> None:
        """準備の前に起動しようとしたら、何も作らずに、先にすることを伝える"""
        self.stage.config.unlink()
        before = snapshot(self.stage.folder)
        for more in ((), ("--manager-port", "8801")):
            code, text = self.run_main("start", *more)
            self.assertEqual(code, 1)
            self.assert_explained(text, "用意がありません", "prepare を実行してください")
        self.assertEqual(snapshot(self.stage.folder), before)

    def test_reset_asks_about_user_files(self) -> None:
        """復元02：空にする前に、作業フォルダーの自分のファイルを示して確かめる。永続領域には触れない"""
        before = snapshot(self.stage.persistent)
        self.assertIn("もともと空", self.run_main("reset")[1])
        with self.stage.area.locked():
            self.stage.area.notebooks.mkdir()
        (self.stage.area.notebooks / GUIDE).write_text("案内", encoding="utf-8")
        mine = self.stage.area.notebooks / "自分の ノート.ipynb"
        mine.write_text("大切", encoding="utf-8")
        # 答えを入力できない場所から呼ばれたとき（None）も、消さない
        for answer in ("n", None):
            code, text = self.run_main("reset", answer=answer)
            self.assertEqual((code, mine.read_text(encoding="utf-8")), (1, "大切"))
            self.assertIn("自分の ノート.ipynb", text)
            self.assertIn("何も消していません", text)
            self.assertNotIn(GUIDE, text)
        self.assertEqual(self.run_main("reset", answer="y")[0], 0)
        self.assertEqual(list(self.stage.temporary.iterdir()), [])
        # 起動時に作られる案内だけなら、尋ねない
        with self.stage.area.locked():
            self.stage.area.notebooks.mkdir()
        (self.stage.area.notebooks / GUIDE).write_text("案内", encoding="utf-8")
        code, text = self.run_main("reset")
        self.assertEqual(code, 0)
        self.assertNotIn("y を入力", text)
        self.assertEqual(snapshot(self.stage.persistent), before)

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
