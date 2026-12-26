"""配色の選択の保存と、ページへの反映（合格条件 T13・T15 の内部）。"""

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import runpod_manager
from runpod_manager.demo.runtime import DemoRuntime
from runpod_manager.web.api import Api
from runpod_manager.web.appearance import FILE_NAME, THEMES, Appearance
from tests.support import START, Demo

INDEX = Path(runpod_manager.__file__).parent / "static" / "index.html"


class Saved(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="runpod-manager-unit-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "設定"

    def test_next_start_uses_the_same_choice(self) -> None:
        """T13：選んだ配色だけをファイルに残し、次の起動でも使う"""
        first = Appearance(self.folder)
        self.assertEqual(first.view(), {"theme": "auto", "saved": True})
        self.assertFalse(self.folder.exists(), "選ぶ前から、保存先を作っています")
        for theme in ("dark", "light", "auto", "dark"):
            first.choose(theme)
            self.assertEqual(first.view(), {"theme": theme, "saved": True})
            self.assertEqual(Appearance(self.folder).theme, theme)
        [kept] = self.folder.iterdir()
        self.assertEqual(kept.name, FILE_NAME)
        self.assertEqual(json.loads(kept.read_text(encoding="utf-8")), {"theme": "dark"})

    def test_broken_files_fall_back_to_automatic(self) -> None:
        """T13：壊れたファイルや知らない値でも起動でき、「自動」になる。選び直せば直る"""
        self.folder.mkdir()
        file = self.folder / FILE_NAME
        for content in (
            b"", b"{", b"[]", b"null", b'"dark"', b'{"theme": "blue"}', b'{"theme": ["dark"]}',
            b'{"theme": {"a": 1}}', b'{"theme": null}', b"\xff\xfe\x00", b"[" * 100_000, b"9" * 5000,
        ):  # fmt: skip
            with self.subTest(content=content[:20]):
                file.write_bytes(content)
                broken = Appearance(self.folder)
                self.assertEqual(broken.theme, "auto")
                broken.choose("light")
                self.assertEqual(Appearance(self.folder).theme, "light")

    def test_folder_that_cannot_be_written(self) -> None:
        """T13：保存できなくても選んだ配色で動き、引き継げないことが分かる"""
        self.folder.write_text("フォルダーではなく、ファイル", encoding="utf-8")
        appearance = Appearance(self.folder)
        appearance.choose("dark")
        self.assertEqual(appearance.view(), {"theme": "dark", "saved": False})
        api = Api(DemoRuntime(), appearance)
        result = api.command("appearance", {"theme": "light"})
        self.assertIn("次回の起動には引き継げません", result["message"])
        self.assertEqual(result["state"]["appearance"], {"theme": "light", "saved": False})
        self.assertTrue(self.folder.is_file(), "もとからあったファイルを変えています")

    def test_interrupted_while_saving(self) -> None:
        """復元05：保存の途中で終了しても、前か新しい選択のどちらかで起動でき、次の保存で片付く"""
        real = Path.write_text
        for stop_at, expected in ((1, "light"), (2, "dark")):
            with self.subTest(stop_at=stop_at):
                appearance = Appearance(self.folder)
                appearance.choose("light")
                count = 0

                def torn(path: Path, text: str, *, stop_at: int = stop_at, **options: str) -> int:
                    nonlocal count
                    count += 1
                    if count < stop_at:
                        return real(path, text, **options)
                    real(path, text[: len(text) // 2], **options)
                    raise KeyboardInterrupt

                with mock.patch.object(Path, "write_text", torn), self.assertRaises(KeyboardInterrupt):
                    appearance.choose("dark")
                again = Appearance(self.folder)
                self.assertEqual(again.theme, expected)
                again.choose("dark")
                self.assertEqual([path.name for path in self.folder.iterdir()], [FILE_NAME])

    def test_volume_that_is_gone(self) -> None:
        """復元04：ボリュームが外れていても、同じ名前の空のフォルダーを作らず、保存できないことを伝える"""
        appearance = Appearance(self.folder / "manager")
        appearance.choose("dark")
        self.assertEqual(appearance.view(), {"theme": "dark", "saved": False})
        self.assertFalse(self.folder.exists())


class Page(unittest.TestCase):
    def test_page_is_painted_before_it_is_sent(self) -> None:
        """T13：ページを返す時点で配色が決まっていて、開いた直後に別の色で光らない"""
        page = INDEX.read_bytes()
        appearance = Appearance()
        self.assertEqual(appearance.paint(page), page)
        for theme in ("light", "dark"):
            appearance.choose(theme)
            painted = appearance.paint(page).decode("utf-8")
            self.assertIn(f'<html lang="ja" data-theme="{theme}">', painted)
            self.assertIn(f'<meta name="color-scheme" content="{theme}">', painted)
            self.assertNotIn("light dark", painted)

    def test_every_color_has_both_looks(self) -> None:
        """T13：色は基準のファイルにだけ書き、明暗の両方を決めている。画面全体の色反転は使わない"""
        folder = INDEX.parent / "css"
        sheets = {p.name: re.sub(r"/\*.*?\*/", "", p.read_text(encoding="utf-8"), flags=re.DOTALL) for p in folder.glob("*.css")}
        color = re.compile(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?|oklch)\(")
        for name, text in sheets.items():
            self.assertNotIn("invert(", text)
            self.assertNotIn("prefers-color-scheme", text)
            if name != "base.css":
                with self.subTest(sheet=name):
                    self.assertEqual(color.findall(text), [])
        # 明暗で変えない色は、黒地に見せる料金メーターだけ
        fixed = re.findall(r"--([\w-]+):\s*#", sheets["base.css"])
        self.assertTrue(all("taxi" in name for name in fixed), fixed)


class Command(unittest.TestCase):
    def test_only_three_choices(self) -> None:
        """T12：配色は3つの選択だけ。ほかの値や余分な項目は受け付けない"""
        demo = Demo()
        for payload in ({"theme": "blue"}, {"theme": None}, {"theme": ["dark"]}, {}, {"theme": "dark", "text": "メモ"}):
            with self.subTest(payload=payload):
                error = demo.refused("appearance", **payload)
                self.assertEqual((error.code, error.status), ("INVALID_INPUT", 400))
        self.assertEqual(demo.state["appearance"]["theme"], "auto")
        self.assertEqual(set(THEMES), {"auto", "light", "dark"})

    def test_nothing_else_changes(self) -> None:
        """T15：停止予告中・処理中に変えても、残り時間、料金、処理、ログは変わらず、操作にも数えない"""
        for preset in ("idle_notice", "image_busy", "reserved", "unsaved", "monitor_lost"):
            with self.subTest(preset=preset):
                demo = Demo()
                demo.run("demo/prepare", preset=preset)
                before = self.rest(demo)
                for theme in ("dark", "light"):
                    demo.run("appearance", theme=theme)
                    self.assertEqual(self.rest(demo), before)

    @staticmethod
    def rest(demo: Demo) -> dict[str, object]:
        state = demo.state
        del state["sequence"], state["appearance"]
        return {**state, "logs": demo.logs}

    def test_choice_stays_after_the_demo_is_reset(self) -> None:
        """配色はデモの状態ではないので、「デモを初期化」では戻らない"""
        demo = Demo()
        demo.run("appearance", theme="dark")
        demo.run("demo/reset")
        self.assertEqual(demo.state["appearance"]["theme"], "dark")
        self.assertEqual(demo.runtime.clock.wall_now(), START)


if __name__ == "__main__":
    unittest.main()
