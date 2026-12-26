"""JupyterLabの設定の控え。頼まれたときだけ永続領域に書き、前の控えを上書きしない。"""

import shutil
from pathlib import Path
from unittest import mock

from restore import store
from restore.area import remove
from tests.restoring import Restoring, snapshot, without_real_software

THEME = "@jupyterlab/apputils-extension/themes.jupyterlab-settings"


class Settings(Restoring):
    def setUp(self) -> None:
        super().setUp()
        self.start()
        self.live = self.area.jupyter / "settings"
        self.copies = self.kit.settings / "jupyterlab"

    def start(self) -> str:
        with without_real_software():
            code, text = self.run_command("start")
        self.assertEqual(code, 0, text)
        return text

    def write(self, text: str, name: str = THEME) -> Path:
        path = self.live / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_saved_and_brought_back(self) -> None:
        """復元02：控えた設定は、一時領域を作り直しても戻る。前の控えも残る"""
        code, text = self.run_command("save-settings")
        self.assertEqual((code, list(self.copies.iterdir())), (0, []), "控える設定がないのに、書いています")
        self.write('{"theme": "暗い"}')
        (self.live / "無関係な.txt").write_text("x", encoding="utf-8")
        code, text = self.run_command("save-settings")
        self.assertEqual(code, 0, text)
        self.assertIn("1件）を、控え 0001 として", text)
        first = snapshot(self.copies)
        code, text = self.run_command("save-settings")
        self.assertIn("変わっていない", text)
        self.assertEqual(snapshot(self.copies), first)
        self.write('{"theme": "明るい"}')
        self.assertIn("控え 0002", self.run_command("save-settings")[1])
        self.assertEqual({k: v for k, v in snapshot(self.copies).items() if k.startswith("0001/")}, first)

        remove(self.temporary)
        self.assertIn("控え 0002 から戻しました", self.start())
        self.assertEqual((self.live / THEME).read_text(encoding="utf-8"), '{"theme": "明るい"}')
        self.assertFalse((self.live / "無関係な.txt").exists())
        self.write('{"theme": "変更中"}')
        self.assertNotIn("戻しました", self.start())
        self.assertIn("変更中", (self.live / THEME).read_text(encoding="utf-8"), "使っている設定を上書きしています")

    def test_broken_copy_is_skipped(self) -> None:
        """復元05：書きかけや壊れた控えは使わず、その前の控えを使う"""
        for number in ("1", "2", "3"):
            self.write(number)
            self.run_command("save-settings")
        (self.copies / "0003" / "checksums.txt").unlink()
        (self.copies / "0002" / THEME).write_text("x", encoding="utf-8")
        remove(self.temporary)
        self.assertIn("控え 0001 から戻しました", self.start())
        self.assertEqual((self.live / THEME).read_text(encoding="utf-8"), "1")
        self.write("4")
        self.assertIn("控え 0004", self.run_command("save-settings")[1])

    def test_detached_volume(self) -> None:
        """復元04：ボリュームが外れていれば、同じ名前の空の場所に控えを書かない"""
        self.write("x")
        moved = self.folder / "外れたボリューム"
        self.persistent.rename(moved)
        self.persistent.mkdir()
        code, text = self.run_command("save-settings")
        self.assertEqual(code, 1)
        self.assert_explained(text, "空のフォルダー")
        self.assertEqual(list(self.persistent.iterdir()), [])
        self.persistent.rmdir()
        moved.rename(self.persistent)
        shutil.rmtree(self.kit.settings)
        code, text = self.run_command("save-settings")
        self.assertEqual(code, 1)
        self.assert_explained(text, "控えられませんでした", "前の控えは、そのまま残っています")
        self.assertFalse(self.kit.settings.exists())

    def test_unreadable_copies(self) -> None:
        """復元04：控えの場所を読み取れなければ、なかったことにせず、理由を伝えて止まる"""
        self.write("x")
        remove(self.copies)
        self.copies.write_text("フォルダーではない", encoding="utf-8")
        remove(self.temporary)
        with without_real_software():
            code, text = self.run_command("start")
        self.assertEqual(code, 1)
        self.assert_explained(text, "読み取れません", str(self.copies))

    def test_write_is_checked(self) -> None:
        """復元05：書いたものを読み直して、違っていれば完了とみなさない"""
        self.write("x")
        with mock.patch.object(store, "sha256", return_value="0" * 64):
            code, text = self.run_command("save-settings")
        self.assertEqual(code, 1)
        self.assert_explained(text, "控えられませんでした", "読み直すと、内容が違っています")
        self.assertFalse((self.copies / "0001" / "checksums.txt").exists())
        self.assertIn("控え 0002", self.run_command("save-settings")[1])
