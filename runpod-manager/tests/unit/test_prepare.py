"""復元用の一式の準備。決めた取得元からだけ取り、前からあるものを上書きしない。"""

import contextlib
import hashlib
import io
import json
import os
import re
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

import prepare.__main__ as command
from prepare import bundle
from prepare.bundle import Bundle, entry_script, manager_files, restorer_files
from prepare.fetch import HOSTS, _allowed, _open, _SafeRedirect, fetch
from prepare.place import Place
from prepare.sources import Item, Sources
from restore.kit import CHECKSUMS, Kit
from restore.problems import Problem
from tests.restoring import TARGETS, Restoring, SmallSources, add_release, snapshot


class Table(unittest.TestCase):
    """取得元の固定表（sources.json）。"""

    def setUp(self) -> None:
        self.sources = Sources()

    def test_every_file_is_fixed(self) -> None:
        """復元01：すべての配布物に、版、容量、ハッシュ値、ライセンスがあり、決めた取得元だけを使う"""
        items = self.sources.items(list(TARGETS))
        self.assertGreater(len(items), 100)
        self.assertEqual(len({item.file for item in items}), len(items))
        for item in items:
            with self.subTest(file=item.file):
                self.assertTrue(_allowed(item.url), item.url)
                self.assertRegex(item.sha256, r"\A[0-9a-f]{64}\Z")
                self.assertGreater(item.size, 0)
                self.assertRegex(item.file, r"\A[0-9A-Za-z][0-9A-Za-z._+-]*\Z")
        for component in self.sources.components(list(TARGETS)):
            self.assertTrue(component.version and component.license.strip(), component)

    def test_versions_match(self) -> None:
        """復元06：JupyterLabと日本語パックは同じ系列で、どちらの環境でも同じ版"""
        for target in TARGETS:
            found = {c.name.lower(): c.version for c in self.sources.components([target])}
            lab, pack = found["jupyterlab"], found["jupyterlab-language-pack-ja-jp"]
            self.assertEqual(lab.split(".")[:2], pack.split(".")[:2])
            files = [item.file for item in self.sources.packages(target)]
            for name, version in found.items():
                if name in ("python",) or "源ノ角" in name:
                    continue
                stem = f"{re.sub(r'[-_.]+', '_', name)}-{version}-"
                self.assertTrue(any(re.sub(r"[-_.]+(?=.*-\d)", "_", f.lower()).startswith(stem) or f.lower().startswith(stem) for f in files), stem)


class Fetching(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="runpod-manager-unit-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name) / "取得済み"
        self.data = {name: name.encode() * 1000 for name in ("a.whl", "b.whl")}
        self.items = [
            Item(name, f"https://files.pythonhosted.org/{name}", len(data), hashlib.sha256(data).hexdigest())
            for name, data in self.data.items()
        ]
        self.opened: list[str] = []

    def open(self, url: str) -> io.BytesIO:
        self.opened.append(url)
        return io.BytesIO(self.data[url.rpartition("/")[2]])

    def fetch(self, **options: object) -> tuple[int, int]:
        return fetch(self.items, self.folder, open_url=self.open, **options)

    def test_only_what_is_missing(self) -> None:
        """復元03：取得済みのものは取り直さず、壊れているものだけを取り直す"""
        self.assertEqual(self.fetch(), (2, 10_000))
        self.assertEqual(self.fetch(), (0, 0))
        self.assertEqual(self.fetch(offline=True), (0, 0))
        (self.folder / "a.whl").write_bytes(b"x")
        self.opened.clear()
        self.assertEqual(self.fetch()[0], 1)
        self.assertEqual(self.opened, [self.items[0].url])

    def test_wrong_content_is_not_kept(self) -> None:
        """復元05：取得したものが固定表と違えば、残さずに止まる。大きすぎるものは最後まで受け取らない"""
        right = self.data["a.whl"]
        for wrong in (right[:-1], right[:-1] + b"?", b"", right * 2000):
            with self.subTest(size=len(wrong)):
                self.data["a.whl"] = wrong
                with self.assertRaises(Problem) as caught:
                    self.fetch()
                self.assertIn("一致しません", caught.exception.cause)
                self.assertIn(self.items[0].url, caught.exception.next[1])
                self.assertEqual({p.name for p in self.folder.iterdir()} - {"b.whl"}, set())

    def test_offline_lists_what_is_needed(self) -> None:
        """復元01：接続しない指定では、足りないファイルのアドレスを示し、手で用意できる"""
        with self.assertRaises(Problem) as caught:
            self.fetch(offline=True)
        self.assertEqual(self.opened, [])
        for item in self.items:
            self.assertIn(item.url, caught.exception.raw)
            (self.folder / item.file).write_bytes(self.data[item.file])
        self.assertEqual(self.fetch(offline=True), (0, 0))

    def test_connection_failure(self) -> None:
        """復元05：通信に失敗したら、書きかけを残さず、もう一度実行すればよいと分かる"""

        class Cut(io.BytesIO):
            def read(self, size: int = -1) -> bytes:
                raise ConnectionResetError("切れた")

        for broken in (mock.Mock(side_effect=urllib.error.URLError("名前を解決できない")), lambda url: Cut()):
            with self.assertRaises(Problem) as caught:
                fetch(self.items, self.folder, open_url=broken)
            self.assertEqual(caught.exception.code, "FETCH_FAILED")
            self.assertIn("取り直しません", caught.exception.next[0])
            self.assertEqual(list(self.folder.iterdir()), [])

    def test_only_known_hosts(self) -> None:
        """復元07：決めた取得元以外へは、転送されても接続しない"""
        for url in (
            "http://files.pythonhosted.org/a", "https://example.com/a", "https://files.pythonhosted.org.example.com/a",
            "https://user@github.com/a", "https://github.com:8443/a", "file:///etc/passwd", "ftp://github.com/a",
        ):  # fmt: skip
            with self.subTest(url=url):
                self.assertFalse(_allowed(url))
                with self.assertRaises(urllib.error.URLError):
                    _open(url)
                with self.assertRaises(urllib.error.URLError):
                    _SafeRedirect().redirect_request(mock.Mock(), None, 302, "", {}, url)
        self.assertTrue(all(_allowed(f"https://{host}/a") for host in HOSTS))


class Contents(unittest.TestCase):
    def test_only_the_program_is_included(self) -> None:
        """復元07：管理画面の本体だけを入れる。設定、起動記録、控え、知らない種類のファイルは入れない"""
        files = manager_files()
        self.assertIn("runpod_manager/web/server.py", files)
        self.assertIn("runpod_manager/static/index.html", files)
        self.assertEqual({name.partition("/")[0] for name in files}, {"runpod_manager", "model_lock"})
        # 取得する側と起動する側に、同じ固定表が入る。模擬試験と準備の部品は、どちらにも入らない
        restorer = restorer_files()
        self.assertEqual({name.partition("/")[0] for name in restorer}, {"restore", "model_setup", "model_lock", "__main__.py"})
        for name in ("model_lock/__init__.py", "model_lock/gemma.json"):
            self.assertEqual(files[name], restorer[name])
        self.assertFalse([n for n in files if "__pycache__" in n or "/." in n or "settings" in n and "views" not in n])
        with tempfile.TemporaryDirectory(prefix="runpod-manager-unit-") as folder:
            package = Path(folder) / "package"
            (package / "__pycache__").mkdir(parents=True)
            (package / "__pycache__" / "a.pyc").write_bytes(b"x")
            (package / "a.py").write_bytes(b"x")
            self.assertEqual(set(bundle._sources_in(package, {".py"})), {"package/a.py"})
            for name in (".env", "会話履歴.txt", "key.pem", ".secret.py"):
                (package / name).write_bytes(b"x")
                with self.subTest(name=name), self.assertRaises(Problem) as caught:
                    bundle._sources_in(package, {".py"})
                self.assertIn(name, caught.exception.cause)
                (package / name).unlink()

    def test_no_secrets_or_personal_places(self) -> None:
        """復元07：一式に入れるソースに、鍵の形をした文字列や、このPCの場所、メールアドレスがない"""
        # 伏せ字の試験に使う、架空の鍵。本物の鍵ではない
        known = {"runpod_manager/core/redact.py", "runpod_manager/demo/faults.py", "runpod_manager/demo/runtime.py"}
        key = re.compile(rb"rpa_[0-9A-Za-z]{20,}|hf_[0-9A-Za-z]{20,}|AKIA[0-9A-Z]{16}|sk-[0-9A-Za-z_-]{20,}|BEGIN [A-Z ]*PRIVATE KEY")
        place = re.compile(rb"[A-Z]:\\Users\\\w|/home/\w+/|[\w.]+@[\w-]+\.(?:com|jp|net)")
        for name, data in {**manager_files(), **restorer_files(), "restore.sh": entry_script()}.items():
            with self.subTest(name=name):
                if name not in known:
                    self.assertIsNone(key.search(data), name)
                self.assertIsNone(place.search(data), name)

    def test_same_content_makes_the_same_archives(self) -> None:
        """復元02：同じ中身からは、いつ作っても同じ部品と同じ見分けの値ができる"""
        made = []
        for _ in range(2):
            with tempfile.TemporaryDirectory(prefix="runpod-manager-unit-") as folder:
                downloads, work = Path(folder) / "downloads", Path(folder) / "work"
                work.mkdir()
                one = Bundle(SmallSources(downloads), list(TARGETS), downloads, work)
                made.append(({name: path.read_bytes() for name, path in one.files.items()}, one.content))
        self.assertEqual(made[0], made[1])

    def test_entry_script_is_for_linux(self) -> None:
        """復元01：Linuxの入口は、改行がLFで、関数にまとめて最後に呼ぶ"""
        script = entry_script()
        self.assertTrue(script.startswith(b"#!/bin/sh\n"))
        self.assertNotIn(b"\r", script)
        self.assertTrue(script.rstrip().endswith(b'main "$@"\nexit'))
        with zipfile.ZipFile(io.BytesIO(_zipped(restorer_files()))) as archive:
            self.assertIn("__main__.py", archive.namelist())


def _zipped(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class Placing(Restoring):
    def test_missing_place_is_not_made(self) -> None:
        """復元04：準備の保存先がなければ、同じ名前の空のフォルダーを作らずに止まる"""
        place = self.folder / "ないボリューム"
        with self.assertRaises(Problem) as caught:
            Place(place).open(new=True)
        self.assertEqual(caught.exception.code, "PLACE_MISSING")
        self.assertFalse(place.exists())

    def test_other_files_are_not_mixed_in(self) -> None:
        """復元04：目印のない、中身のあるフォルダーには、指定されない限り書き込まない"""
        place = self.folder / "別の用途"
        place.mkdir()
        (place / "大切.txt").write_text("x", encoding="utf-8")
        before = snapshot(place)
        with self.assertRaises(Problem) as caught:
            Place(place).open(new=False)
        self.assertIn("--new", caught.exception.next[1])
        self.assertEqual(snapshot(place), before)
        self.assertRegex(Place(place).open(new=True), r"\A[0-9a-f]{4}(-[0-9a-f]{4}){2}\Z")
        self.assertTrue((place / "大切.txt").exists())

    def test_broken_mark(self) -> None:
        """復元04：目印が壊れていれば、番号を付け直さずに止まる"""
        (self.kit.setup / "volume.json").write_bytes(b"{")
        before = snapshot(self.persistent)
        with self.assertRaises(Problem) as caught:
            Place(self.persistent).open(new=True)
        self.assertEqual(caught.exception.code, "VOLUME_ID_BROKEN")
        self.assert_untouched(before)

    def test_again_changes_nothing(self) -> None:
        """復元03：同じ中身なら新しい版を作らず、利用者の設定、モデル、識別番号を変えない"""
        theme = self.kit.settings / "manager" / "appearance.json"
        theme.write_text('{"theme": "dark"}', encoding="utf-8")
        before = snapshot(self.persistent)
        with tempfile.TemporaryDirectory(prefix="runpod-manager-unit-") as downloads:
            self.assertEqual(add_release(self.persistent, Path(downloads)), (self.volume_id, self.release))
        self.assert_untouched(before)
        new = self.add_release("2")
        self.assertTrue(new.startswith("0002-"), new)
        after = snapshot(self.persistent)
        self.assertEqual({name: after[name] for name in before}, before, "前からあったものが変わっています")

    def test_damaged_release_is_made_again(self) -> None:
        """復元05：前の版が壊れていれば、上書きせず、新しい番号で作り直す"""
        old = self.release
        part = self.release_folder / "manager.zip"
        part.write_bytes(part.read_bytes()[:-1])
        broken = part.read_bytes()
        with tempfile.TemporaryDirectory(prefix="runpod-manager-unit-") as downloads:
            _, new = add_release(self.persistent, Path(downloads))
        self.assertGreater(new, old)
        self.assertEqual(part.read_bytes(), broken)
        self.assertEqual(self.kit.choose(None)[0].name, new)

    def test_interrupted_writing(self) -> None:
        """復元05：書き込みの途中で止まった版は使われず、次は別の番号で作る。前の版はそのまま使える"""
        old = self.release
        real, count = command.Place.add, 0

        def stop_at_third(path: Path, source: object) -> str:
            nonlocal count
            count += 1
            if count == 3:
                raise KeyboardInterrupt
            return write(path, source)

        from restore import store

        write = store.write_file
        with mock.patch.object(store, "write_file", stop_at_third), self.assertRaises(KeyboardInterrupt):
            self.add_release("2")
        place = Place(self.persistent)
        [left] = place.unfinished()
        self.assertFalse((self.kit.releases_folder / left / CHECKSUMS).exists())
        release, skipped = self.kit.choose(None)
        self.assertEqual((release.name, skipped), (old, [left]))
        self.assertGreater(self.add_release("2"), left)
        self.assertIs(command.Place.add, real)

    def test_only_plain_writing_is_used(self) -> None:
        """復元05：永続領域では、名前の変更、ロック、権限の変更、リンクを使わない"""
        root = os.path.normcase(self.persistent)

        def watched(name: str):  # noqa: ANN202
            real = getattr(os, name)

            def run(*args: object, **kwargs: object) -> object:
                if any(os.path.normcase(str(a)).startswith(root) for a in args if isinstance(a, str | Path)):
                    raise AssertionError(f"永続領域で {name} を使っています：{args}")
                return real(*args, **kwargs)

            return mock.patch.object(os, name, run)

        with contextlib.ExitStack() as stack:
            for name in ("rename", "replace", "chmod", "link", "symlink", "remove", "unlink", "rmdir"):
                stack.enter_context(watched(name))
            self.add_release("2")
            from runpod_manager.web.appearance import Appearance

            with self.assertRaises(AssertionError):
                os.replace(self.persistent / "a", self.persistent / "b")
            appearance = Appearance(self.kit.settings / "manager")
            with self.assertRaisesRegex(AssertionError, "unlink"):
                appearance.choose("dark")  # 使うのは、控えを消すときの削除だけ
        self.assertEqual(Kit(self.persistent).choose(None)[0].name, self.release)

    def test_command(self) -> None:
        """復元01：準備のコマンドは、想定していない失敗でも、英語のままにせず、原因と次の操作を示す"""

        def run(*more: str, error: Exception | None = None) -> str:
            shown = io.StringIO()
            with contextlib.redirect_stdout(shown), mock.patch.object(command, "fetch", side_effect=error):
                self.assertEqual(command.main(["--to", str(self.folder / "ない"), *more]), 1)
            return shown.getvalue()

        self.assert_explained(run(), "保存先のフォルダー", "作らずに")
        known = ("--to", str(self.persistent))
        self.assert_explained(run(*known, error=PermissionError(13, "だめ")), "読み書きに失敗しました", "権限", "だめ")
        text, _, raw = run(*known, error=ValueError("謎")).partition("  原文 ")
        self.assert_explained(text, "想定していない問題", "ValueError", "もう一度実行")
        self.assertIn("ValueError: 謎", raw)
        lines = json.loads((self.release_folder / "manifest.json").read_bytes())
        self.assertEqual(lines["release"], self.release)
