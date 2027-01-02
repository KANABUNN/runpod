"""新しい版を永続領域に加える操作。どこで止まっても、それまで使っていた版が使われ続ける。

「手元のPCの写し」で新しい版を作り、その版のフォルダーだけを「一時ディスク」へ取り出して、加える版とする。
反映を待つところは、時刻を進めるだけで、実際には待たない。
"""

import atexit
import contextlib
import errno
import functools
import hashlib
import inspect
import io
import itertools
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from restore import cli, release_problems, store
from restore import release as operation
from restore.kit import CHECKSUMS, MANIFEST, Kit, read_checksums, write_checksums
from restore.machine import Machine
from restore.problems import Problem, source_unreadable
from tests.restoring import Restoring, add_release, ready_made, snapshot, without_real_software

JAPANESE = re.compile(r"[ぁ-んァ-ン一-龥]")
# 表示に出る、そのまま実行できるコマンド。日本語の文の途中にあっても、続きの文は含めない
SHOWN = re.compile(r'sh (?:"[^"]*"|[!-~]+) (?:release|start)(?: (?:"[^"]*"|[!-~]+))+')
LIMIT = sum(operation._WAITS)
FULL = OSError(errno.ENOSPC, "No space left on device")
CUT = OSError(errno.EIO, "Input/output error")


@functools.cache
def on_pc() -> tuple[Path, str]:
    """手元のPCの写し。前からある版に、中身の違う新しい版を加えてある。1度だけ作り、試験ごとに取り出して使う。"""
    folder = Path(tempfile.mkdtemp(prefix="runpod-manager-unit-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    shutil.copytree(ready_made()[0] / "persistent", folder / "写し")
    _, name = add_release(folder / "写し", folder / "downloads", mark="2")
    return folder / "写し", name


class Clock:
    """待つ処理の代わり。時刻だけを進め、決めた時刻になったら、頼まれたことを行う。"""

    def __init__(self) -> None:
        self.now = 0
        self.waited: list[int] = []
        self._later: list[tuple[float, Callable[[], object]]] = []

    def at(self, time: float, act: Callable[[], object]) -> None:
        self._later.append((time, act))

    def sleep(self, seconds: int) -> None:
        self.now += seconds
        self.waited.append(seconds)
        for item in [item for item in self._later if item[0] <= self.now]:
            self._later.remove(item)
            item[1]()


class Adding(Restoring):
    """前からある版だけが入った永続領域と、送って展開した新しい版。"""

    def setUp(self) -> None:
        super().setUp()
        self.old = self.release
        copy, self.new = on_pc()
        self.sent = self.folder / "一時 ディスク" / "setup" / "releases" / self.new
        shutil.copytree(copy / "setup" / "releases" / self.new, self.sent)
        self.added = self.kit.releases_folder / self.new
        self.table = self.added / CHECKSUMS
        self.names = sorted(path.name for path in self.sent.iterdir())
        self.others = [name for name in self.names if name != CHECKSUMS]
        self.clock = Clock()
        self.before = self.state()

    # --- 実行 ---------------------------------------------------------

    def run_release(
        self, *words: str, entry: Path | None = None, rehearsal: bool = True, **changed: str
    ) -> tuple[int, str]:
        places = {"persistent": str(self.persistent), "temporary": str(self.temporary), "volume-id": self.volume_id}
        places |= {name.replace("_", "-"): value for name, value in changed.items()}
        given = [part for name, value in places.items() for part in (f"--{name}", value)]
        given += ["--entry", str(entry or self.sent / "restore.sh")]
        return self.run_words([*words, *given], rehearsal=rehearsal)

    def run_words(self, words: list[str], *, rehearsal: bool = True) -> tuple[int, str]:
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown), self.waiting():
            code = operation.main([*words, *(["--rehearsal"] if rehearsal else [])])
        return code, shown.getvalue()

    def waiting(self) -> Any:
        return mock.patch.object(operation.time, "sleep", self.clock.sleep)

    def refused(self, *words: str, expected: tuple[str, ...], **options: Any) -> str:
        """断られ、永続領域にも一時領域にも、何も書かれない。"""
        before = self.state()
        code, text = self.run_release(*words, **options)
        self.assertEqual(code, 1, text)
        self.assert_explained(text, *expected, "永続領域には、何も書き込んでいません。")
        self.assertEqual(self.state(), before)
        self.assertFalse(self.temporary.exists(), "一時領域を作っています")
        return text

    def follow(self, text: str, name: str, *, with_word: str = "") -> tuple[int, str]:
        """表示されたコマンドのうち、操作が `name` のものを、引数を変えずに実行する。"""
        found = [shlex.split(line) for line in SHOWN.findall(text)]
        [words] = [words for words in found if name in words and with_word in " ".join(words)]
        self.assertTrue(Path(words[1]).is_file(), f"案内した入口がありません：{words[1]}")
        if words[2] == "release":
            return self.run_words([*words[3:], "--entry", words[1]])
        shown = io.StringIO()
        with without_real_software(), contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            code = cli.main([*words[2:], "--rehearsal", "--entry", words[1]])
        return code, shown.getvalue()

    # --- 確かめること -----------------------------------------------------

    def state(self) -> dict[str, object]:
        """永続領域の、ファイル（更新日時と中身）とフォルダー。"""
        folders = {path.relative_to(self.persistent).as_posix(): None for path in self.persistent.rglob("*") if path.is_dir()}
        return {**folders, **snapshot(self.persistent)}

    def assert_existing_kept(self) -> None:
        """前からあるものは、更新日時も中身も変わらず、加える版のフォルダーのほかには、何も増えていない。"""
        inside = self.added.relative_to(self.persistent).as_posix()
        now = {name: value for name, value in self.state().items() if name != inside and not name.startswith(f"{inside}/")}
        self.assertEqual(now, self.before)

    def assert_chosen(self, name: str) -> None:
        """版を指定せずに起動したときに使われる版。前からある版は、指定すれば、いつでも使える。"""
        self.assertEqual(self.kit.choose(None)[0].name, name)
        old, _ = self.kit.choose(self.old)
        self.kit.check_parts(old, list(self.kit.manifest(old).parts))

    def assert_same_as_sent(self) -> None:
        self.assertEqual(
            {path.name: path.read_bytes() for path in self.added.iterdir()},
            {path.name: path.read_bytes() for path in self.sent.iterdir()},
        )

    def assert_way_back(self, text: str) -> None:
        """表示された案内のとおりに、前の版で起動できる。"""
        entry = str(self.kit.setup / "restore.sh")
        self.assertIn(f'sh "{entry}" start --release {self.old} ', text)
        code, started = self.follow(text, "start")
        self.assertEqual(code, 0, started)
        self.assertRegex(started, rf"合格 +使う版 +{re.escape(self.old)}（")
        self.assertIn("使えるようになりました", started)

    def assert_stuck(self, *expected: str) -> None:
        """途中で止まった後は、もう一度加えようとしても、点検しても、何も変えずに止まる。"""
        self.refused("add", expected=("同じ名前の版", "番号を1つ進めた版"))
        self.refused("check", expected=("同じ名前の版", "そろっていない", *expected))

    # --- 途中で止める -----------------------------------------------------

    @contextlib.contextmanager
    def writing(self, number: int, act: Callable[[Path, Path, Callable[[], str]], str]) -> Iterator[None]:
        """`number` 番目のファイルを書くところを、`act` に差し替える。"""
        real, count = store.add_file, itertools.count()

        def add_file(path: Path, source: Path) -> str:
            write = functools.partial(real, path, source)
            return act(path, source, write) if next(count) == number else write()

        with mock.patch.object(store, "add_file", add_file):
            yield

    def stopping(self, number: int, part: float | None, error: BaseException) -> Any:
        """`number` 番目のファイルで止める。`part` は、止まるまでに書く割合。None なら、ファイルも作らない。"""

        def act(path: Path, source: Path, write: Callable[[], str]) -> str:
            if part is not None:
                data = source.read_bytes()
                path.write_bytes(data[: int(len(data) * part)])
            raise error

        return self.writing(number, act)


class Normal(Adding):
    def test_check_writes_nothing(self) -> None:
        """第4回修正B：点検（check）は何も書き込まず、加えるためのコマンドを示す。そのとおりに実行すると、加わる"""
        for words in ((), ("check",)):
            code, text = self.run_release(*words)
            self.assertEqual(code, 0, text)
            self.assertIn("加えられます。何も書き込んでいません。", text)
            self.assertRegex(text, rf"合格 +送った一式 +{len(self.names)}件、.*中身まで照合表と一致")
            self.assertRegex(text, rf"合格 +前からある版 +{re.escape(self.old)}。.*中身まで照合表と一致")
            self.assertRegex(text, r"合格 +識別番号 +")
            self.assertRegex(text, r"合格 +永続領域の空き +")
            self.assertEqual(self.state(), self.before)
        self.assertFalse(self.temporary.exists())
        code, text = self.follow(text, "add")
        self.assertEqual(code, 0, text)
        self.assert_same_as_sent()
        self.assertEqual(self.clock.waited, [], "食い違いがないのに、待っています")

    def test_added(self) -> None:
        """第4回修正B：加え終わると、版を指定しない起動では新しい版が使われ、前からあるものは1バイトも変わらない"""
        self.assert_chosen(self.old)
        code, text = self.run_release("add")
        self.assertEqual(code, 0, text)
        self.assertIn(f"加え終わりました。{len(self.names)}件とも", text)
        self.assertIn(f"版を指定せずに起動すると、{self.new} が使われます。", text)
        self.assert_same_as_sent()
        self.assert_existing_kept()
        self.assert_chosen(self.new)
        with without_real_software():
            code, started = self.run_command("start")
        self.assertEqual(code, 0, started)
        self.assertRegex(started, rf"合格 +使う版 +{re.escape(self.new)}（")
        # 案内のとおりに前の版へ戻しても、加えた版は残る
        self.assert_way_back(text)
        self.assert_same_as_sent()
        code, again = self.run_release("check")
        self.assertEqual(code, 0, again)
        self.assertIn(f"加え終わっています。{len(self.names)}件とも、送った版と一致しました。何も書き込んでいません。", again)
        self.assertRegex(again, rf"合格 +前からある版 +{re.escape(self.old)}。.*中身まで照合表と一致")
        self.assert_existing_kept()

    def test_table_is_placed_last(self) -> None:
        """第4回修正B：照合表のほかを書き終え、すべてを置いた先から読み直した後に、照合表を最後に置き、もう一度読み直す"""
        events: list[tuple[str, str]] = []

        def watched(name: str, label: str) -> Any:
            real = getattr(store, name)

            def run(path: Path, *more: Any) -> Any:
                if path.is_relative_to(self.persistent):
                    events.append((label, path.relative_to(self.persistent).as_posix()))
                return real(path, *more)

            return mock.patch.object(store, name, run)

        with watched("add_file", "書く"), watched("sha256", "読む"), watched("drop_cache", "外す"):
            self.assertEqual(self.run_release("add")[0], 0)
        folder = self.added.relative_to(self.persistent).as_posix()
        written = [name for label, name in events if label == "書く"]
        self.assertEqual(written, [f"{folder}/{name}" for name in [*self.others, CHECKSUMS]])
        last, table = (events.index(("書く", name)) for name in written[-2:])
        existing = [name for name, value in self.before.items() if value and name.startswith("setup/")]
        for part, names in ((events[last:table], self.others), (events[table:], self.names)):
            read = sorted(name for label, name in part if label == "読む")
            self.assertEqual(read, sorted([*existing, *(f"{folder}/{name}" for name in names)]))
        # どれも、このPodのメモリーに残った写しではなく、保存先から読み直す
        for number, (label, name) in enumerate(events):
            if label == "読む":
                self.assertEqual(events[number - 1], ("外す", name))
        self.assertFalse([name for _, name in events if name.startswith("models/")], "モデルを読んでいます")

    def test_only_plain_writing_is_used(self) -> None:
        """第4回修正B：永続領域では、名前の変更、削除、権限の変更、リンクを使わない"""
        root = os.path.normcase(self.persistent)

        def watched(name: str) -> Any:
            real = getattr(os, name)

            def run(*args: object, **kwargs: object) -> object:
                if any(os.path.normcase(str(a)).startswith(root) for a in args if isinstance(a, str | Path)):
                    raise AssertionError(f"永続領域で {name} を使っています：{args}")
                return real(*args, **kwargs)

            return mock.patch.object(os, name, run)

        for stop, expected in ((self.stopping(3, 0.5, CUT), 1), (contextlib.nullcontext(), 0)):
            with self.subTest(expected=expected), contextlib.ExitStack() as stack:
                for name in ("rename", "replace", "chmod", "link", "symlink", "remove", "unlink", "rmdir"):
                    stack.enter_context(watched(name))
                stack.enter_context(stop)
                code, text = self.run_release("add")
                self.assertEqual(code, expected, text)
            if expected:  # 止まったときも、書きかけを片付けない
                self.assertEqual(len(list(self.added.iterdir())), 4)
                shutil.rmtree(self.added)
        self.assert_same_as_sent()

    def test_bundled_program(self) -> None:
        """第4回修正B：送った一式に入っている復元処理だけで、点検と追加ができる"""
        places = ("--persistent", self.persistent, "--temporary", self.temporary, "--volume-id", self.volume_id)
        for word, expected in (("check", "加えられます"), ("add", "加え終わりました"), ("check", "加え終わっています")):
            command = [sys.executable, "-I", "-X", "utf8", self.sent / "restore.pyz", "release", word, *places, "--rehearsal"]
            done = subprocess.run(command, capture_output=True, encoding="utf-8", timeout=60)
            self.assertEqual((done.returncode, done.stderr), (0, ""), done.stdout)
            self.assertIn(expected, done.stdout)
        self.assert_same_as_sent()
        self.assert_existing_kept()

    def test_named_release_is_added(self) -> None:
        """第4回修正B：送った一式にいくつ版があっても、加えるのは、名前を書いて実行した版"""
        newer = self.sent.with_name(self.new.replace("0002", "0003"))
        shutil.copytree(self.sent, newer)
        with mock.patch.object(sys, "argv", [str(newer / "restore.pyz")]):
            code, text = self.run_release("add")
        self.assertEqual(code, 0, text)
        self.assertEqual([release.name for release in self.kit.releases()], [self.new, self.old])


class Interrupted(Adding):
    def test_stopped_at_every_boundary(self) -> None:
        """第4回修正B：どのファイルの前、途中、直後で中断しても、前の版が使われ続ける。新しい版が選ばれるのは、全部そろったときだけ"""
        last = len(self.names) - 1
        for number, part in itertools.product(range(len(self.names)), (None, 0.5, 1)):
            with self.subTest(file=[*self.others, CHECKSUMS][number], part=part):
                with self.stopping(number, part, KeyboardInterrupt()):
                    code, text = self.run_release("add")
                self.assertEqual(code, 130, text)
                self.assertIn("中断しました。", text)
                self.assertEqual(self.table.exists(), (number, part) in ((last, 0.5), (last, 1)))
                complete = (number, part) == (last, 1)
                self.assert_existing_kept()
                self.assert_chosen(self.new if complete else self.old)
                self.assertIn("番号を1つ進めた版", text)
                if complete:
                    self.assertIn("版を指定せずに起動すると、この版が選ばれます。", text)
                    self.assert_same_as_sent()
                    self.refused("add", expected=("同じ名前の版", "照合表がある"))
                    self.assertEqual(self.follow(text, "check")[0], 0)
                else:
                    self.assertIn(f"いま、版を指定せずに起動すると、{self.old} が選ばれます。", text)
                    self.assert_stuck()
                shutil.rmtree(self.added)
        self.assertEqual(self.state(), self.before)

    def test_way_back_at_each_stage(self) -> None:
        """第4回修正B：新しい版の restore.sh がまだない段階でも、前からある入口から、案内のとおりに前の版で起動できる"""
        entry = self.others.index("restore.sh")
        for number, part in ((0, None), (entry, None), (entry, 0.5), (entry, 1), (len(self.others), None), (len(self.others), 0.5)):
            with self.subTest(number=number, part=part):
                with self.stopping(number, part, KeyboardInterrupt()):
                    code, text = self.run_release("add")
                self.assertEqual(code, 130, text)
                self.assertEqual((self.added / "restore.sh").exists(), number > entry or (number == entry and part is not None))
                self.assert_way_back(text)
                self.assert_existing_kept()
                shutil.rmtree(self.added)
                shutil.rmtree(self.temporary)

    def test_way_back_without_the_common_entry(self) -> None:
        """第4回修正B：共通の入口がなくなっていても、前の版のフォルダーにある入口を案内する"""
        (self.kit.setup / "restore.sh").unlink()
        with self.stopping(0, None, KeyboardInterrupt()):
            _, text = self.run_release("add")
        self.assertIn(f'sh "{self.kit.releases_folder / self.old / "restore.sh"}" start --release {self.old} ', text)
        self.assertEqual(self.follow(text, "start")[0], 0)

    def test_writing_fails(self) -> None:
        """第4回修正B：容量不足、接続の切断、想定外の失敗のどれでも、書いたものを残して止まり、消したり続けたりしない"""
        for number, (error, expected) in itertools.product(
            (0, len(self.others) // 2, len(self.others)),
            ((FULL, "空きがなくなり"), (CUT, "書き込めません"), (RuntimeError("謎"), "想定していない問題")),
        ):
            with self.subTest(number=number, error=error):
                with self.stopping(number, 0.5, error):
                    code, text = self.run_release("add")
                self.assertEqual(code, 1, text)
                head, _, raw = text.partition("  原文 ")
                self.assert_explained(head, expected, "の中だけです", "使わず、消さずに残してください", "前の版で使うときは")
                self.assertIn(str(error), raw)
                self.assertNotIn("もう一度実行してください", head)
                finishing = number == len(self.others)
                self.assertEqual("数分待ってから" in head, finishing)
                written = {path.name for path in self.added.iterdir()}
                self.assertEqual(written, {*[*self.others, CHECKSUMS][: number + 1]})
                self.assert_existing_kept()
                self.assert_chosen(self.old)
                self.assert_stuck()
                shutil.rmtree(self.added)

    def test_folder_is_not_made(self) -> None:
        """第4回修正B：フォルダーを作れなければ何も書かず、つながりを確かめてから、同じコマンドでやり直せる"""
        real = Path.mkdir

        def mkdir(path: Path, *args: Any, **kwargs: Any) -> None:
            if path == self.added:
                raise PermissionError(errno.EACCES, "Permission denied")
            real(path, *args, **kwargs)

        with mock.patch.object(Path, "mkdir", mkdir):
            text = self.refused("add", expected=("を作れません", "もう一度"))
        self.assertEqual(self.follow(text, "add")[0], 0)
        self.assert_chosen(self.new)

    def test_stopped_while_reading_again(self) -> None:
        """第4回修正B：読み直しや、反映を待っている間に中断しても、照合表を置く前なら前の版が使われる"""
        real, looks = operation._compare, 0

        def compare(*args: Any) -> list[str]:
            nonlocal looks
            looks += 1
            if looks == stop:
                raise KeyboardInterrupt
            return real(*args)

        # 1回目は送った一式、2回目は照合表を置く前、3回目は置いた後
        for stop, chosen in ((1, self.old), (2, self.old), (3, self.new)):
            with self.subTest(stop=stop):
                looks = 0
                with mock.patch.object(operation, "_compare", compare):
                    code, text = self.run_release("add")
                self.assertEqual(code, 130, text)
                self.assertEqual(self.table.exists(), stop == 3)
                self.assert_existing_kept()
                self.assert_chosen(chosen)
                shutil.rmtree(self.added, ignore_errors=True)

        def broken(path: Path, source: Path, write: Callable[[], str]) -> str:
            path.write_bytes(b"")
            return hashlib.sha256(source.read_bytes()).hexdigest()

        with self.writing(0, broken), mock.patch.object(self.clock, "sleep", side_effect=KeyboardInterrupt):
            code, text = self.run_release("add")
        self.assertEqual(code, 130, text)
        self.assertFalse(self.table.exists())
        self.assert_chosen(self.old)
        self.assert_stuck()

    def test_next_number_after_stopping(self) -> None:
        """第4回修正B：途中で止まったら、番号を1つ進めた版を作って加えられる。止まった版は残り、使われない"""
        with self.stopping(3, 0.5, KeyboardInterrupt()):
            self.run_release("add")
        left = snapshot(self.added)
        # 手元のPCの写しに、永続領域と同じ名前のフォルダーを作ってから、準備し直す
        copy = self.folder / "PCの写し"
        shutil.copytree(ready_made()[0] / "persistent", copy)
        (copy / "setup" / "releases" / self.new).mkdir()
        _, name = add_release(copy, self.folder / "取得済み", mark="2")
        self.assertEqual(name, self.new.replace("0002", "0003"))
        again = self.sent.with_name(name)
        shutil.copytree(copy / "setup" / "releases" / name, again)
        code, text = self.run_release("add", entry=again / "restore.sh")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, rf"注意 +前からある版 +{re.escape(self.new)}。準備が途中で止まっているため、使われない")
        self.assert_chosen(name)
        self.assertEqual(snapshot(self.added), left)
        self.assertIn(f"start --release {self.old} ", text)


class SameName(Adding):
    def test_existing_folder_is_never_touched(self) -> None:
        """第4回修正B：同じ名前のフォルダーがあれば、空でも、途中でも、そろっていても、書く前に止まる"""
        cut = len(self.others) // 2
        cases: dict[str, tuple[dict[str, bytes], bool]] = {
            "空": ({}, False),
            "途中": ({name: (self.sent / name).read_bytes() for name in self.others[:cut]}, False),
            "照合表だけがない": ({name: (self.sent / name).read_bytes() for name in self.others}, False),
            "照合表だけがある": ({CHECKSUMS: (self.sent / CHECKSUMS).read_bytes()}, False),
            "中身が違う": ({name: (self.sent / name).read_bytes() for name in self.names} | {"restore.sh": b"x"}, False),
            "余分がある": ({name: (self.sent / name).read_bytes() for name in self.names} | {"メモ.txt": b"x"}, False),
            "同じものがそろっている": ({name: (self.sent / name).read_bytes() for name in self.names}, True),
        }
        for case, (files, complete) in cases.items():
            with self.subTest(case=case):
                self.added.mkdir()
                for name, data in files.items():
                    (self.added / name).write_bytes(data)
                text = self.refused("add", expected=("同じ名前の版", self.new, "上書きも、続きからの書き足しもしません"))
                self.assertNotIn(" を書く", text)
                if complete:
                    code, text = self.follow(text, "check")
                    self.assertEqual(code, 0, text)
                    self.assertIn("加え終わっています", text)
                else:
                    text = self.refused("check", expected=("同じ名前の版", "そろっていない"))
                    self.assert_way_back(text)
                    shutil.rmtree(self.temporary)
                shutil.rmtree(self.added)
        # フォルダーではないもの。Linuxでは、これがあると、版の一覧を読めない（Windowsでは読めるので、読めない場合も試す）
        self.added.write_bytes(b"")
        unreadable = source_unreadable(self.added / CHECKSUMS, NotADirectoryError(errno.ENOTDIR, "Not a directory"))
        for listing in (contextlib.nullcontext(), mock.patch.object(Kit, "releases", side_effect=unreadable)):
            with listing:
                self.refused("add", expected=("同じ名前の版", "照合表がない"))
                self.refused("check", expected=("同じ名前の版", "そろっていない"))
        self.assertEqual(self.added.read_bytes(), b"")

    def test_folder_appears_after_checking(self) -> None:
        """第4回修正B：点検した後に同じ名前のフォルダーが現れても、その中には書かない"""
        real = Machine.free_bytes

        def free_bytes(machine: Machine, path: Path) -> int:
            self.added.mkdir()  # 点検の最後に調べるところ
            return real(machine, path)

        with mock.patch.object(Machine, "free_bytes", free_bytes):
            code, text = self.run_release("add")
        self.assertEqual(code, 1, text)
        self.assert_explained(text, "点検した後に現れた", "永続領域には、何も書き込んでいません。")
        self.assertEqual(list(self.added.iterdir()), [])

    def test_file_appears_while_writing(self) -> None:
        """第4回修正B：書いている途中で同じ名前のファイルが現れたら、上書きせずに止まる"""
        for number in (1, len(self.others)):

            def act(path: Path, source: Path, write: Callable[[], str]) -> str:
                path.write_bytes(b"other")
                return write()

            with self.subTest(number=number):
                with self.writing(number, act):
                    code, text = self.run_release("add")
                self.assertEqual(code, 1, text)
                self.assert_explained(text, "書き込めません", "FileExistsError")
                self.assertEqual((self.added / [*self.others, CHECKSUMS][number]).read_bytes(), b"other")
                self.assert_chosen(self.old)
                shutil.rmtree(self.added)

    def test_number_must_be_the_largest(self) -> None:
        """第4回修正B：同じか大きい番号の版があれば、番号の付け方が食い違っているとして、書く前に止まる"""
        for name in ("0002-0.3.9", "0002-9.9.9", "0003-0.0.1"):
            with self.subTest(name=name):
                other = self.kit.releases_folder / name
                other.mkdir()
                for word in ("check", "add"):
                    self.refused(word, expected=(name, self.new, "それより大きく", "手元のPCの写し"))
                other.rmdir()


class Disagreement(Adding):
    """置いた先から読み直した内容の食い違いと、反映の遅れ。"""

    def assert_not_confirmed(self, text: str, *expected: str) -> None:
        self.assert_explained(text, f"{LIMIT}秒待ちました", *expected)
        self.assertEqual(self.clock.waited, list(operation._WAITS), "決めた回数だけ待っていません")
        self.clock.waited.clear()

    def test_every_file_is_read_again(self) -> None:
        """第4回修正B：どのファイルが、1バイト違っても、切れても、なくても、照合表を置かずに止まる"""
        changes: dict[str, Callable[[bytes], bytes | None]] = {
            "1バイト違う": lambda data: bytes([data[0] ^ 1]) + data[1:],
            "切れている": lambda data: data[:-1],
            "ない": lambda data: None,
        }
        for (number, name), (how, change) in itertools.product(enumerate(self.others), changes.items()):

            def act(path: Path, source: Path, write: Callable[[], str], change: Any = change) -> str:
                found, data = write(), change(source.read_bytes())
                path.unlink() if data is None else path.write_bytes(data)
                return found

            with self.subTest(name=name, how=how):
                with self.writing(number, act):
                    code, text = self.run_release("add")
                self.assertEqual(code, 1, text)
                self.assert_not_confirmed(text, "照合表は、置いていません", f"{name}：")
                self.assertFalse(self.table.exists())
                self.assert_existing_kept()
                self.assert_chosen(self.old)
                shutil.rmtree(self.added)

    def test_unknown_file_appears(self) -> None:
        """第4回修正B：送った版にないファイルが混ざっていれば、照合表を置かずに止まる"""

        def act(path: Path, source: Path, write: Callable[[], str]) -> str:
            path.with_name("知らない.bin").write_bytes(b"x")
            return write()

        with self.writing(1, act):
            code, text = self.run_release("add")
        self.assertEqual(code, 1, text)
        self.assert_not_confirmed(text, "知らない.bin：照合表にないものです")
        self.assertFalse(self.table.exists())
        self.assert_way_back(text)

    def late(self, number: int, seconds: float) -> Any:
        """`number` 番目のファイルが、決めた秒数だけ遅れて現れる。"""

        def act(path: Path, source: Path, write: Callable[[], str]) -> str:
            data = source.read_bytes()
            self.clock.at(self.clock.now + seconds, lambda: path.write_bytes(data))
            return hashlib.sha256(data).hexdigest()

        return self.writing(number, act)

    def test_late_files_within_the_limit(self) -> None:
        """第4回修正B：書いたものが遅れて現れても、決めた時間の中なら、待って確かめてから進む"""
        for number, seconds in itertools.product((0, len(self.others) - 1, len(self.others)), (1, 60, LIMIT)):
            with self.subTest(number=number, seconds=seconds):
                with self.late(number, seconds):
                    code, text = self.run_release("add")
                self.assertEqual(code, 0, text)
                self.assertIn("まだ確かめられません。", text)
                self.assertGreaterEqual(self.clock.now, seconds)
                self.assert_same_as_sent()
                self.assert_existing_kept()
                self.assert_chosen(self.new)
                shutil.rmtree(self.added)
                self.clock = Clock()

    def test_late_files_beyond_the_limit(self) -> None:
        """第4回修正B：決めた時間を過ぎても現れなければ、照合表を置かずに止まる。後から現れても、その版は使われない"""
        with self.late(2, LIMIT + 1):
            code, text = self.run_release("add")
        self.assertEqual(code, 1, text)
        self.assert_not_confirmed(text, f"{self.others[2]}：ありません")
        self.assertFalse(self.table.exists())
        self.clock.sleep(1)
        self.assertEqual(sorted(path.name for path in self.added.iterdir()), self.others)
        self.assert_chosen(self.old)
        self.assert_stuck(f"{CHECKSUMS}：ありません")
        self.assert_way_back(text)

    def test_late_table(self) -> None:
        """第4回修正B：照合表が現れなければ、前の版で使う方法と、後で確かめる方法を示して止まる。現れたら、確かめて使える"""
        with self.late(len(self.others), LIMIT + 1):
            code, text = self.run_release("add")
        self.assertEqual(code, 1, text)
        self.assert_not_confirmed(text, "照合表まで置きました", "後から選ばれることがあります", "数分待ってから")
        self.assert_existing_kept()
        self.assert_chosen(self.old)
        self.assert_way_back(text)
        code, waiting = self.follow(text, "check")
        self.assertEqual(code, 1, waiting)
        self.clock.sleep(1)
        code, done = self.follow(text, "check")
        self.assertEqual(code, 0, done)
        self.assertIn("加え終わっています", done)
        self.assert_chosen(self.new)

    def test_broken_table(self) -> None:
        """第4回修正B：照合表が途中で切れたまま残れば、止まる。その版は、どの復元処理も選ばない"""

        def act(path: Path, source: Path, write: Callable[[], str]) -> str:
            found = write()
            path.write_bytes(source.read_bytes()[:-2])
            return found

        with self.writing(len(self.others), act):
            code, text = self.run_release("add")
        self.assertEqual(code, 1, text)
        self.assert_not_confirmed(text, f"{CHECKSUMS}：中身のハッシュ値が違います")
        self.assert_chosen(self.old)
        self.assert_stuck()
        self.assert_way_back(text)

    def test_late_listing(self) -> None:
        """第4回修正B：読めても一覧に出てこない間は、そろったとみなさない。版の一覧に出るまで、加え終わったことにしない"""
        listdir, releases = os.listdir, Kit.releases
        seen = {"files": 0.0, "releases": 0.0}

        def list_files(folder: Any = ".") -> list[str]:
            found = listdir(folder)
            return found[:-1] if Path(folder) == self.added and self.clock.now < seen["files"] else found

        def list_releases(kit: Kit) -> list[Any]:
            late = self.clock.now < seen["releases"] and self.added.exists()
            return [release for release in releases(kit) if not (late and release.name == self.new)]

        with mock.patch.object(os, "listdir", list_files), mock.patch.object(Kit, "releases", list_releases):
            for files, listed, expected in (
                (60, 0, None), (0, 60, None), (LIMIT, LIMIT, None),
                (LIMIT + 1, 0, "読み取れますが、一覧に出ていません"), (0, LIMIT + 1, f"まだ選ばれません（いま選ばれる版：{self.old}）"),
            ):  # fmt: skip
                with self.subTest(files=files, listed=listed):
                    seen |= {"files": files, "releases": listed}
                    code, text = self.run_release("add")
                    if expected is None:
                        self.assertEqual(code, 0, text)
                        self.assertIn(f"{self.new} が使われます", text)
                    else:
                        self.assertEqual(code, 1, text)
                        self.assert_not_confirmed(text, expected)
                        self.assertEqual(self.table.exists(), files == 0)
                    self.assert_existing_kept()
                    shutil.rmtree(self.added)
                    self.clock = Clock()

    def test_existing_file_changes(self) -> None:
        """第4回修正B：加えている間に前からあるものが変われば、理由を調べるまで新しい版を使わないように伝えて止まる"""
        theme = self.kit.settings / "manager" / "appearance.json"
        for number, change, expected in (
            (0, lambda: theme.write_bytes(b"{}"), "settings/manager/appearance.json：中身のハッシュ値が違います"),
            (0, theme.unlink, "settings/manager/appearance.json：なくなっています"),
            (len(self.others), lambda: (self.kit.setup / "メモ.txt").write_bytes(b"x"), "メモ.txt：増えています"),
        ):

            def act(path: Path, source: Path, write: Callable[[], str], change: Any = change) -> str:
                change()
                return write()

            kept = {path: path.read_bytes() for path in self.kit.setup.rglob("*") if path.is_file()}
            with self.subTest(expected=expected):
                with self.writing(number, act):
                    code, text = self.run_release("add")
                self.assertEqual(code, 1, text)
                self.assert_explained(text, "書き始める前と違います", expected, "理由が分かるまで、新しい版は使わないで")
                self.assertEqual(self.table.exists(), number == len(self.others))
                self.assertEqual(self.clock.waited, list(operation._WAITS))
                self.assert_way_back(text)
                shutil.rmtree(self.added)
                shutil.rmtree(self.temporary)
                (self.kit.setup / "メモ.txt").unlink(missing_ok=True)
                for path, data in kept.items():
                    path.write_bytes(data)
                self.clock = Clock()

    def test_broken_release_is_not_offered(self) -> None:
        """第4回修正B：前からある版が壊れていれば、注意として示し、戻す先として案内しない。加えている間に壊れたときも同じ"""
        part = self.kit.releases_folder / self.old / "japanese.zip"
        good = part.read_bytes()
        with self.writing(0, lambda path, source, write: (part.write_bytes(b"x"), write())[1]):
            code, text = self.run_release("add")
        self.assertEqual(code, 1, text)
        self.assert_explained(text, f"releases/{self.old}/japanese.zip：中身のハッシュ値が違います")
        self.assertNotIn("start --release", text)
        shutil.rmtree(self.added)
        code, text = self.run_release("check")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, rf"注意 +前からある版 +{re.escape(self.old)}。1件が照合表と違い、戻す先にできない（japanese.zip など）")
        self.assertRegex(text, r"注意 +戻せる版 +ない")
        part.write_bytes(good)
        self.assertNotIn("戻せる版", self.run_release("check")[1])


class Refused(Adding):
    """書き始める前に止まるもの。"""

    def resign(self) -> None:
        """照合表を、いまの中身に合わせ直す。作り方を誤った一式の代わりにする。"""
        found = {name: hashlib.sha256((self.sent / name).read_bytes()).hexdigest() for name in self.others}
        (self.sent / CHECKSUMS).write_text(write_checksums(self.new, found), encoding="utf-8", newline="\n")

    def test_broken_kit(self) -> None:
        """第4回修正B：送った一式が欠けている、壊れている、余分がある、名前が違うときは、永続領域に近づく前に止まる"""
        table = self.sent / CHECKSUMS
        good = {path: path.read_bytes() for path in self.sent.iterdir()}
        manifest = json.loads(good[self.sent / MANIFEST])

        def rewrite(**changed: object) -> None:
            (self.sent / MANIFEST).write_text(json.dumps({**manifest, **changed}), encoding="utf-8")
            self.resign()

        def forget() -> None:
            rows = read_checksums(good[table].decode())
            table.write_text(write_checksums(self.new, {k: v for k, v in rows.items() if k != "manager.zip"}), newline="\n")

        first = self.sent / self.others[0]
        cases: tuple[tuple[str, Callable[[], object], tuple[str, ...]], ...] = (
            ("ない", first.unlink, ("一致しません", f"{self.others[0]}：ありません")),
            ("1バイト違う", lambda: first.write_bytes(b"x" + good[first][1:]), ("一致しません", "中身のハッシュ値が違います")),
            ("余分", lambda: (self.sent / "余分.txt").write_bytes(b""), ("一致しません", "余分.txt：照合表にないものです")),
            ("表がない", table.unlink, ("加える版のフォルダーではありません", "ないか、途中で切れている", "送り直して")),
            ("表が途中", lambda: table.write_bytes(good[table][:-1]), ("加える版のフォルダーではありません",)),
            ("表の記載漏れ", forget, ("一致しません", "manager.zip：照合表にないものです")),
            ("表の版の名前", lambda: table.write_bytes(good[table].replace(b"0002", b"0009", 1)), ("版の名前か、書き方が違います",)),
            ("一覧表の版の名前", lambda: rewrite(release=self.old), ("一覧表と一致しません", "release を読み取れません")),
            ("一覧表の部品", lambda: rewrite(parts=manifest["parts"][:1] + [{**manifest["parts"][1], "sha256": "0" * 64}]),
             ("一覧表と一致しません", "2つの一覧で違います")),
        )  # fmt: skip
        for case, spoil, expected in cases:
            with self.subTest(case=case):
                spoil()
                for word in ("check", "add"):
                    text = self.refused(word, expected=("加える版の点検", *expected))
                    self.assertNotIn("加える先の点検", text)
                shutil.rmtree(self.sent)
                self.sent.mkdir()
                for path, data in good.items():
                    path.write_bytes(data)
        self.assertEqual(self.run_release("check")[0], 0)

    def test_kit_changes_while_writing(self) -> None:
        """第4回修正B：点検した後に送った一式が変われば、照合表を置かずに止まる"""

        def act(path: Path, source: Path, write: Callable[[], str]) -> str:
            source.write_bytes(b"x" + source.read_bytes()[1:])
            return write()

        with self.writing(len(self.others) - 1, act):
            code, text = self.run_release("add")
        self.assertEqual(code, 1, text)
        self.assert_explained(text, f"{self.others[-1]} の中身が変わりました", "番号を1つ進めた版")
        self.assertFalse(self.table.exists())
        self.assert_chosen(self.old)

    def test_wrong_place(self) -> None:
        """第4回修正B：保存先の番号違い、マウントなし、空、別の場所では、フォルダーを作らずに止まる"""
        empty, other = self.folder / "空", self.folder / "別"
        empty.mkdir()
        (other / "models").mkdir(parents=True)
        for changed, expected in (
            ({"volume_id": "0a1b-2c3d-4e5f"}, "識別番号が、指定と違います"),
            ({"persistent": str(self.folder / "ない")}, "見つかりません"),
            ({"persistent": str(empty)}, "空のフォルダーです"),
            ({"persistent": str(other)}, "復元用の目印"),
        ):
            for word in ("check", "add"):
                with self.subTest(changed=changed, word=word):
                    text = self.refused(word, expected=(expected,), **changed)
                    # 保存先を確かめられないうちは、前の版で使うコマンドも示さない
                    self.assertNotIn("start --release", text)
        self.assertEqual((list(empty.iterdir()), [p.name for p in other.rglob("*")]), ([], ["models"]))
        if sys.platform != "linux" or not Machine().mounted(self.persistent):
            self.refused("add", expected=("ボリュームがマウントされていません",), rehearsal=False)

    def test_wrong_entry(self) -> None:
        """第4回修正B：永続領域にある入口や、版のフォルダーではない場所からは、加えられない"""
        shutil.copy(self.sent / "restore.sh", self.sent.parents[1])
        for entry in (self.kit.setup / "restore.sh", self.sent.parents[1] / "restore.sh"):
            self.refused("add", expected=("加える版のフォルダーではありません", "永続領域にある入口からは"), entry=entry)
        self.refused("add", expected=("永続領域の中にあります",), entry=self.kit.releases_folder / self.old / "restore.sh")
        # 場所をはっきり指定すれば、どこから実行しても同じ版を加える
        code, text = self.run_release("add", "--from", str(self.sent), entry=self.kit.setup / "restore.sh")
        self.assertEqual(code, 0, text)
        self.assert_same_as_sent()

    def test_not_enough_space(self) -> None:
        """第4回修正B：空きが足りなければ書く前に止まる。十分にあると確かめられたときだけ、点検を省いて加えられる"""
        with mock.patch.object(Machine, "free_bytes", lambda *_: 1):
            self.refused("check", expected=("永続領域の空きが足りません",))
            text = self.refused("add", expected=("永続領域の空きが足りません", "確かめられたときだけ"))
            code, text = self.follow(text, "add", with_word="--skip-space-check")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, r"注意 +永続領域の空き +0 MiB と表示される。指定により、そのまま続ける")
        self.assert_same_as_sent()

    def test_unreadable_existing_file(self) -> None:
        """第4回修正B：前からあるファイルを読めなければ、変わらないことを確かめられないので、加えない"""
        real = store.sha256

        def sha256(path: Path) -> str:
            if path.name == "appearance.json":
                raise CUT
            return real(path)

        with mock.patch.object(store, "sha256", sha256):
            self.refused("add", expected=("読み取れないものがあります", "settings/manager/appearance.json：読み取れません"))


class Guidance(unittest.TestCase):
    def test_every_problem_is_complete(self) -> None:
        """第4回修正B：どの失敗にも、工程、原因、次の操作が日本語で書いてあり、示すコマンドは、そのまま受け付けられる"""
        samples = {"path": Path("場所"), "error": CUT, "details": ["理由"]}
        base = ["--persistent", "/永続 領域", "--temporary", "/一時 領域", "--volume-id", "abcd"]
        session = operation.Session(operation._parse([*base, "--entry", "/送 った/0002-1/restore.sh"]))
        made = []
        for name, function in inspect.getmembers(release_problems, inspect.isfunction):
            wanted = inspect.signature(function)
            if wanted.return_annotation is not Problem or function.__module__ != release_problems.__name__:
                continue
            arguments = [samples.get(p.name, 100 if p.annotation is int else "見本") for p in wanted.parameters.values()]
            with self.subTest(problem=name):
                problem = function(*arguments)
                made.append(problem.code)
                self.assertTrue(problem.next, "次の操作がありません")
                for line in (problem.cause, *map(session._guide, problem.next)):
                    self.assertRegex(line, JAPANESE)
                    self.assertNotRegex(line, r"[{}]|。。|、。")
                    self.assertTrue(line.endswith("。"), line)
                    for words in map(shlex.split, SHOWN.findall(line)):
                        self.assertEqual(words[2], "release")
                        self.assertEqual(operation._parse([*words[3:], "--entry", words[1]]).source, session._source)
        self.assertEqual((len(made), len(set(made))), (13, 13))

    def test_options(self) -> None:
        """第4回修正B：使える項目だけを受け付け、間違いと使い方を日本語で示す"""
        base = ["--persistent", "a", "--temporary", "b", "--volume-id", "abcd"]
        for words, expected in (
            (["ad", *base], "操作に「ad」はありません。"),
            (["add", *base[:4]], "--volume-id がありません。"),
            (["add", *base[:5], "a b"], "識別番号の形ではありません。"),
            (["check", "--skip-space-check", *base], "--skip-space-check を付けられるのは、add のときです。"),
            (["add", "--force", *base], "--force は使えません。"),
        ):
            shown = io.StringIO()
            with self.subTest(words=words), contextlib.redirect_stderr(shown), self.assertRaises(SystemExit) as caught:
                operation.main(words)
            self.assertEqual(caught.exception.code, 2)
            self.assertIn(expected, shown.getvalue())
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), self.assertRaises(SystemExit):
            operation.main(["--help"])
        self.assertIn("使い方：", shown.getvalue())
        self.assertNotRegex(shown.getvalue(), r"usage|options:|positional|show this")


if __name__ == "__main__":
    unittest.main()
