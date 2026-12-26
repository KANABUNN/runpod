"""復元元と版の点検。間違った場所には、何も書き始めない。"""

import contextlib
import json
import shutil
from typing import Any
from unittest import mock

from restore import FORMAT
from restore.kit import CHECKSUMS, MANIFEST, is_inside, read_checksums, read_manifest, write_checksums
from restore.machine import Machine
from restore.problems import Problem
from tests.restoring import Restoring, snapshot, without_real_software


class Place(Restoring):
    def refused(self, *expected: str, during: Any = contextlib.nullcontext(), **changed: str) -> None:
        """`start` が断られ、復元元も一時領域も変わらない。"""
        before = snapshot(self.folder)
        with without_real_software() as called, during:
            code, text = self.run_command("start", **changed)
        self.assertEqual(code, 1, text)
        self.assert_explained(text, *expected, "一時領域への書き込みは、始めていません")
        self.assertEqual(called, [])
        self.assertEqual(snapshot(self.folder), before)
        self.assertFalse(self.temporary.exists(), "一時領域を作っています")

    def test_missing(self) -> None:
        """復元04：復元元が見つからなければ、同じ名前の空のフォルダーを作らずに止まる"""
        place = self.folder / "ないフォルダー"
        self.refused("見つかりません", "マウントされていない", persistent=str(place))
        self.assertFalse(place.exists())

    def test_empty(self) -> None:
        """復元04：空のフォルダーを、マウントされていない状態として見分ける"""
        place = self.folder / "空"
        place.mkdir()
        self.refused("空のフォルダー", "マウントされていないか", "新しいボリュームなら", persistent=str(place))
        self.assertEqual(list(place.iterdir()), [])

    def test_file(self) -> None:
        """復元04：フォルダーではなくファイルを指定したことが分かる"""
        place = self.folder / "ファイル"
        place.write_text("x", encoding="utf-8")
        self.refused("フォルダーではなくファイル", persistent=str(place))

    def test_other_volume(self) -> None:
        """復元04：目印のない、別のボリュームを見分ける"""
        place = self.folder / "別のボリューム"
        (place / "models").mkdir(parents=True)
        (place / "models" / "other.bin").write_bytes(b"x")
        self.refused("目印（setup/volume.json）がありません", persistent=str(place))

    def test_wrong_id(self) -> None:
        """復元04：識別番号が違えば、指定した番号と実際の番号を並べて示す"""
        self.refused("aaaa-bbbb-cccc", self.volume_id, "別のボリューム", volume_id="aaaa-bbbb-cccc")

    def test_broken_id(self) -> None:
        """復元04：目印のファイルが壊れていれば、番号の違いとは別の原因として示す"""
        for data in (b"", b"{", b"[]", b"null", b'{"volume_id": 5}', b'{"volume_id": "../x"}', b"\xff\xfe", b"[" * 9999):
            with self.subTest(data=data[:20]):
                (self.kit.setup / "volume.json").write_bytes(data)
                self.refused("壊れていて、保存先の識別番号を読み取れません")

    def test_unreadable(self) -> None:
        """復元04：権限や接続の問題で読めないときは、「ない」「空」とは別の原因として示す"""
        denied = mock.patch("restore.kit.os.scandir", side_effect=PermissionError(13, "Permission denied"))
        self.refused("ありますが、読み取れません", "Permission denied", during=denied)
        gone = mock.patch("restore.kit.Path.open", side_effect=OSError(5, "Input/output error"))
        self.refused("ありますが、読み取れません", "Input/output error", during=gone)

    def test_not_mounted(self) -> None:
        """復元04：予行演習でないときは、本物のマウントでなければ始めない"""
        before = snapshot(self.folder)
        with without_real_software(), mock.patch.object(Machine, "mounted", lambda self, path: None):
            code, text = self.run_command("start", rehearsal=False)
        self.assertEqual(code, 1)
        self.assert_explained(text, "ボリュームがマウントされていません", "--rehearsal")
        self.assertEqual(snapshot(self.folder), before)
        with without_real_software(), mock.patch.object(Machine, "mounted", lambda self, path: "fuse.試験"):
            code, text = self.run_command("start", rehearsal=False)
        self.assertEqual(code, 0, text)
        self.assertIn("マウントされている（fuse.試験）", text)
        self.assertNotIn("模擬", text)

    def test_models_are_never_read(self) -> None:
        """復元02：モデルの場所は、あることだけを確かめる。なくても作らずに続ける"""
        shutil.rmtree(self.kit.models)
        with without_real_software():
            code, text = self.run_command("start")
        self.assertEqual(code, 0, text)
        self.assertIn("作らずに続ける", text)
        self.assertFalse(self.kit.models.exists())


class Releases(Restoring):
    def refused(self, *expected: str, written: bool = False, more: tuple[str, ...] = ()) -> str:
        before = snapshot(self.persistent)
        with without_real_software() as called:
            code, text = self.run_command("start", *more)
        self.assertEqual(code, 1, text)
        self.assert_explained(text, *expected)
        self.assertNotIn("bring_up", called)
        self.assert_untouched(before)
        self.assertEqual(self.area.versions(), [])
        if not written:
            self.assertFalse(self.temporary.exists(), "一時領域を作っています")
        return text

    def test_unfinished_release_is_not_used(self) -> None:
        """復元05：準備が途中で止まった版は使わず、その前の版で復元できる"""
        old = self.release
        self.add_release("2")
        checksums = self.release_folder / CHECKSUMS
        whole = checksums.read_text(encoding="utf-8")
        for name, text in {"なし": None, "途中まで": whole[: len(whole) // 2], "最後の1字がない": whole[:-1]}.items():
            with self.subTest(checksums=name):
                checksums.unlink(missing_ok=True)
                if text is not None:
                    checksums.write_text(text, encoding="utf-8", newline="\n")
                with without_real_software():
                    code, shown = self.run_command("check")
                self.assertEqual(code, 0, shown)
                self.assertIn(old, shown)
                self.assertIn(f"準備が途中で止まっているため、使わない：{self.release}", shown)
        self.refused("準備が途中で止まっています", more=("--release", self.release))
        self.refused("復元元にありません", old, more=("--release", "0009-9.9.9"))

    def test_nothing_ready(self) -> None:
        """復元04：使える版が1つもなければ、途中の版があることも含めて示す"""
        (self.release_folder / CHECKSUMS).unlink()
        self.refused("準備が完了した版がありません", self.release)

    def test_broken_list(self) -> None:
        """復元05：一覧表が壊れていれば、中身を信じずに止まる"""
        manifest = self.release_folder / MANIFEST
        data = manifest.read_bytes()
        manifest.write_bytes(data.replace(b"Windows", b"windows"))
        self.refused("一覧表が壊れています", "ハッシュ値と一致しません")
        manifest.unlink()
        self.refused(f"{MANIFEST} がありません")

    def test_inconsistent_lists(self) -> None:
        """復元05：2つの一覧の食い違い、部品の記載漏れ、書庫の中のファイルの違いがあれば、版を作らずに止まる"""
        def without_font(table: dict) -> None:
            table["parts"] = [part for part in table["parts"] if part["id"] != "japanese"]

        def other_inside(table: dict) -> None:
            [manager] = [part for part in table["parts"] if part["id"] == "manager"]
            manager["files"][0]["sha256"] = "0" * 64

        checksums = self.release_folder / CHECKSUMS
        kept = {path: path.read_bytes() for path in (checksums, self.release_folder / MANIFEST)}
        listed = read_checksums(checksums.read_text(encoding="utf-8"))
        checksums.write_text(write_checksums(self.release, listed | {"manager.zip": "0" * 64}), encoding="utf-8", newline="\n")
        self.refused("一覧表が壊れています", "manager.zip のハッシュ値が、2つの一覧で違います")
        for change, expected, written in (
            (without_font, "japanese の記載がありません", False),
            (other_inside, "が、一覧表と一致しません", True),
        ):
            for path, data in kept.items():
                path.write_bytes(data)
            self.rewrite_list(change)
            self.refused(expected, written=written)

    def test_missing_or_cut_parts(self) -> None:
        """復元05：配布物の欠落と、途中で切れたファイルは、書き込みを始める前に分かる"""
        part = self.release_folder / "manager.zip"
        data = part.read_bytes()
        part.write_bytes(data[:-1])
        self.refused("manager.zip", "一致しません", "大きさ")
        part.unlink()
        self.refused("manager.zip がありません")

    def test_same_size_damage(self) -> None:
        """復元05：大きさが同じ破損は、取り込むときに見つけ、版を作らずに止まる。直せば復元できる"""
        part = self.release_folder / "manager.zip"
        data = part.read_bytes()
        part.write_bytes(data[:50] + bytes([data[50] ^ 1]) + data[51:])
        self.refused("manager.zip", "中身のハッシュ値が違います", written=True)
        with without_real_software():
            code, text = self.run_command("check")
        self.assertEqual(code, 1, "点検で、中身の破損が見つかっていません")
        part.write_bytes(data)
        with without_real_software():
            code, text = self.run_command("start")
        self.assertEqual(code, 0, text)

    def test_older_release_is_suggested(self) -> None:
        """復元05：新しい版が壊れていれば、前の版から復元する方法も示し、そのとおりに復元できる"""
        old = self.release
        self.add_release("2")
        (self.release_folder / "manager.zip").unlink()
        text = self.refused("manager.zip がありません")
        self.assertIn(f"start --release {old}", text)
        with without_real_software():
            code, text = self.run_command("start", "--release", old)
        self.assertEqual(code, 0, text)
        self.assertEqual(self.area.current["release"], old)

    def test_wrong_machine(self) -> None:
        """復元04：対応していない環境や古いglibcでは、書き込む前に止まる"""
        with mock.patch.object(Machine, "target", None):
            self.refused("この環境", "動くものが入っていません")
        before = snapshot(self.folder)
        with without_real_software(), mock.patch.object(Machine, "target", "linux-x86_64"):
            with mock.patch.object(Machine, "glibc", (2, 17)):
                code, text = self.run_command("start")
            self.assertEqual(code, 1)
            self.assert_explained(text, "glibc 2.17")
            with mock.patch.object(Machine, "glibc", None):
                self.assertEqual(self.run_command("start")[0], 1)
        self.assertEqual(snapshot(self.folder), before)


class Lists(Restoring):
    def test_checksums_can_be_checked_by_hand(self) -> None:
        """一覧の形は sha256sum -c で確かめられる。途中で切れていれば、読まない"""
        table = {"b.zip": "b" * 64, "a.zip": "a" * 64}
        text = write_checksums("0001-1", table)
        self.assertEqual(text, f"# 0001-1\n{'a' * 64}  a.zip\n{'b' * 64}  b.zip\n# end 2\n")
        self.assertEqual(read_checksums(text), table)
        for end in range(len(text)):
            self.assertIsNone(read_checksums(text[:end]), f"{end}字で切れた一覧を読んでいます")
        self.assertIsNone(read_checksums(text.replace("# end 2", "# end 3")))
        self.assertIsNone(read_checksums(text + "余分\n"))

    def test_only_the_expected_shape_is_accepted(self) -> None:
        """一覧表に形の違うところがあれば、どこか分かる説明で断り、想定外の例外では止まらない"""
        good = json.loads((self.release_folder / MANIFEST).read_bytes())
        self.assertEqual(read_manifest(self.release, json.dumps(good).encode()).release, self.release)

        def places(value: object, path: tuple = ()):  # noqa: ANN202
            yield path
            if isinstance(value, dict):
                for key, inner in value.items():
                    yield from places(inner, (*path, key))
            elif isinstance(value, list) and value:
                yield from places(value[0], (*path, 0))

        # 読む側が使っていない、説明のための項目
        unused = {"license", "installed_files", "installed_bytes"}
        tried = 0
        for path in list(places(good)):
            if not path or path[-1] in unused or path[0] == "components" and path[-1] == "targets":
                continue
            if set(path) & {"targets"} and path[-1] == 0:
                continue
            for wrong in (None, -1, True, "", "../外", [], {}, [[]], 1.5):
                if path[-1] in ("target", "glibc") and wrong is None:
                    continue
                table = json.loads(json.dumps(good))
                inner = table
                for key in path[:-1]:
                    inner = inner[key]
                if type(inner[path[-1]]) is type(wrong) and wrong in ("", [], {}, "../外") and path[-1] not in ("path", "file"):
                    continue  # 形は合っている。中身の違いは、ハッシュ値で見つかる
                inner[path[-1]] = wrong
                with self.subTest(path=path, wrong=wrong):
                    tried += 1
                    with self.assertRaises(Problem) as caught:
                        read_manifest(self.release, json.dumps(table).encode())
                    self.assertIn(caught.exception.code, ("LIST_BROKEN", "FORMAT_UNKNOWN"))
        self.assertGreater(tried, 100)
        for data in (b"", b"\xff", b"[]", b"null", b"[" * 100_000):
            with self.assertRaises(Problem):
                read_manifest(self.release, data)
        good["format"] = FORMAT + 1
        with self.assertRaises(Problem) as caught:
            read_manifest(self.release, json.dumps(good).encode())
        self.assertEqual(caught.exception.code, "FORMAT_UNKNOWN")

    def test_paths_stay_inside(self) -> None:
        """展開先の外を指すファイル名を受け付けない"""
        for path in ("a", "a/b.txt", "日本語 名/の.txt"):
            self.assertTrue(is_inside(path), path)
        for path in ("", "/a", "../a", "a/../b", "a//b", "a/", "./a", "a\\b", "C:/a", "C:a", "a\0b"):
            self.assertFalse(is_inside(path), path)
