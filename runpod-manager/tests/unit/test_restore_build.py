"""一時領域と版の組み立て。どこで止まっても、半端な版を起動せず、やり直せる。"""

import errno
import os
import shutil
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from restore import problems, processes
from restore.area import INSTALLED, Area, read_json, remove, write_json
from restore.build import Builder
from restore.kit import PARTS
from restore.machine import Machine
from restore.problems import Problem
from tests.restoring import MIB, Restoring, make_tar, snapshot, without_real_software

FULL = OSError(errno.ENOSPC, "No space left on device")


class Place(Restoring):
    def refused(self, *expected: str, more: tuple[str, ...] = (), **changed: str) -> str:
        before = snapshot(self.folder)
        with without_real_software() as called:
            code, text = self.run_command("start", *more, **changed)
        self.assertEqual(code, 1, text)
        self.assert_explained(text, *expected)
        self.assertEqual(called, [])
        self.assertEqual(snapshot(self.folder), before)
        return text

    def test_typing_error_does_not_make_folders(self) -> None:
        """復元04：一時領域の1つ上のフォルダーがなければ、書き間違いとみなして作らない"""
        self.refused("1つ上のフォルダー", temporary=str(self.folder / "ない" / "場所"))
        self.assertFalse((self.folder / "ない").exists())

    def test_other_folders_are_left_alone(self) -> None:
        """復元04：ほかのファイルがあるフォルダーを、一時領域として使わない"""
        place = self.folder / "写真"
        place.mkdir()
        (place / "大切な写真.png").write_bytes(b"x")
        self.refused("この復元処理が使っているフォルダーではありません", "1件", temporary=str(place))
        file = self.folder / "ファイル"
        file.write_bytes(b"x")
        self.refused("フォルダーではなく、ファイルです", temporary=str(file))

    def test_overlap(self) -> None:
        """復元04：復元元と重なる場所を、一時領域として使わない"""
        for place in (self.persistent, self.persistent / "setup", self.persistent / "新しい", self.folder):
            with self.subTest(place=place):
                self.refused("重なっています", temporary=str(place))

    def test_linked_folders(self) -> None:
        """一時領域の中のフォルダーが外へのリンクなら、使わない"""
        other = self.folder / "外"
        other.mkdir()
        self.temporary.mkdir()
        write_json(self.temporary / "area.json", {"format": 1})
        link = self.temporary / "versions"
        try:
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(other)], check=True, capture_output=True)
            else:
                link.symlink_to(other)
        except (OSError, subprocess.CalledProcessError) as error:
            self.skipTest(f"リンクを作れない環境：{error}")
        self.refused("別の場所へのリンク")
        remove(link)
        self.assertTrue(other.is_dir(), "リンクの先まで消しています")

    def test_files_in_use_are_waited_for(self) -> None:
        """終わったばかりの処理が開いているファイルは、閉じられるのを待って消す。消せないままなら、理由を返す"""
        folder = self.folder / "消すもの"
        held = folder / "中" / "記録.log"
        for target in (folder, held):
            held.parent.mkdir(parents=True)
            file = held.open("wb")
            closing = threading.Timer(0.3, file.close)
            closing.start()
            remove(target)
            closing.join()
            self.assertFalse(target.exists())
            remove(folder)
        held.parent.mkdir(parents=True)
        with held.open("wb"):
            if os.name != "nt":
                if os.geteuid() == 0:
                    return  # 管理者は、権限に関係なく消せる
                held.parent.chmod(0)  # Linuxでは、開いているファイルは消せるので、読めないフォルダーで確かめる
                self.addCleanup(held.parent.chmod, 0o700)
            with mock.patch("restore.area._RELEASE_SECONDS", 0.1), self.assertRaises(PermissionError):
                remove(folder)

    def test_not_enough_space(self) -> None:
        """復元05：空き容量が足りなければ、必要な量と空きを示し、書き込む前に止まる"""
        text = self.refused("空きが足りません", "空きは 50 MiB", more=("--simulate-free-mib", "50"))
        self.assertIn("容量の点検", text)
        with without_real_software():
            code, text = self.run_command("start", "--simulate-free-mib", "9999")
        self.assertEqual(code, 0, text)
        self.assertRegex(text, r"模擬 +空き容量 +9,999 MiB")
        # 復元済みなら、空きが少なくても起動できる
        with without_real_software():
            code, text = self.run_command("start", "--simulate-free-mib", "0")
        self.assertEqual(code, 0, text)

    def test_deep_folder(self) -> None:
        """復元04：長いパスを使えないWindowsで深すぎる場所なら、書き込む前に止まる"""
        with mock.patch("restore.machine.Machine.path_limit", 60):
            self.refused("場所が深すぎます", "60 文字")

    def test_two_at_once(self) -> None:
        """復元03：同時に2つ動かさない。強制終了したあとのロックは残らない"""
        with without_real_software():
            self.assertEqual(self.run_command("start")[0], 0)
        code = (
            "import sys, time; from pathlib import Path; from restore.area import Area\n"
            "with Area(Path(sys.argv[1])).locked(): print('ready', flush=True); time.sleep(60)"
        )
        other = subprocess.Popen(
            [sys.executable, "-X", "utf8", "-c", code, str(self.temporary)], stdout=subprocess.PIPE, text=True
        )
        self.addCleanup(other.stdout.close)
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.assertEqual(other.stdout.readline(), "ready\n")
        with without_real_software():
            code, text = self.run_command("start")
        self.assertEqual(code, 1)
        self.assert_explained(text, "別の復元処理が、同じ一時領域で動いています")
        other.kill()
        other.wait()
        with without_real_software():
            code, text = self.run_command("start")
        self.assertEqual(code, 0, text)


class Building(Restoring):
    def start(self, *more: str, **steps: object) -> tuple[int, str, list[str]]:
        with without_real_software(**steps) as called:
            code, text = self.run_command("start", *more)
        return code, text, called

    def test_from_empty_and_again(self) -> None:
        """復元01・復元03：空の状態から作り、2回目は作り直さない。永続領域は変わらない"""
        before = snapshot(self.persistent)
        code, text, called = self.start()
        self.assertEqual((code, called), (0, ["install", "examine", "bring_up"]), text)
        [version] = self.area.versions()
        self.assertEqual(version.name, self.release)
        self.assertEqual(version.damage(), [])
        for part in ("manager/runpod_manager/__init__.py", "japanese/fonts/Font.otf", "restore.pyz", "python/mark.txt"):
            self.assertTrue((version.folder / part).is_file(), part)
        self.assertEqual(list(self.area.work.iterdir()), [])
        built = snapshot(version.folder)
        code, text, called = self.start()
        self.assertEqual((code, called), (0, ["bring_up"]), text)
        self.assertIn("取り込みと導入はしない", text)
        self.assertEqual(snapshot(version.folder), built)
        self.assert_untouched(before)

    def test_check_writes_nothing(self) -> None:
        """復元04：点検だけなら、一時領域も含めて何も書き込まない"""
        before = snapshot(self.folder)
        with without_real_software():
            code, text = self.run_command("check")
        self.assertEqual(code, 0, text)
        self.assertIn("中身まで一覧表と一致", text)
        self.assertEqual(snapshot(self.folder), before)
        self.assertFalse(self.temporary.exists())

    def test_every_step_can_fail_and_be_retried(self) -> None:
        """復元05：どの工程で失敗しても、半端な版を残さず、次の実行でやり直せる"""
        steps = {
            "install": (problems.install_failed("pipの出力"), "導入"),
            "examine": (problems.japanese_failed(["フォントがない"]), "日本語表示の確認"),
            "bring_up": (problems.start_failed("管理画面", "終了コード 1", "記録"), "起動"),
        }
        for step, (error, stage) in steps.items():
            with self.subTest(step=step):
                remove(self.temporary)
                code, text, called = self.start(**{step: error})
                self.assertEqual((code, called[-1]), (1, step))
                self.assert_explained(text, stage, "何も書き込んでいません", "起動していません")
                built = step == "bring_up"
                self.assertEqual(bool(self.area.versions()), built)
                self.assertEqual(any(self.area.versions_folder.iterdir()), built)
                [record] = self.area.logs.glob("restore-*.json")
                saved = read_json(record)
                self.assertEqual((saved["result"], saved["problem"]["stage"]), ("失敗", error.stage))
                self.assertTrue(saved["problem"]["next"])
                code, text, called = self.start()
                self.assertEqual(code, 0, text)

    def test_disk_full_at_any_write(self) -> None:
        """復元05：書き込みの途中で空きがなくなっても、原因が分かり、空ければやり直せる"""
        for function, stage in (
            ("_copy", "配布物の取り込み"), ("_unzip", "展開"), ("_install", "導入"), ("_seal", "完成の記録"),
        ):  # fmt: skip
            with self.subTest(function=function):
                remove(self.temporary)
                with without_real_software(), mock.patch.object(Builder, function, side_effect=FULL):
                    code, text = self.run_command("start")
                self.assertEqual(code, 1)
                self.assert_explained(text, stage, "一時領域の空きがなくなりました", "空きの多い場所", "No space left")
                self.assertEqual(list(self.area.versions_folder.iterdir()), [])
                self.assertEqual(self.start()[0], 0)

    def test_disk_full_in_pip(self) -> None:
        """復元05：JupyterLabの導入中の容量不足も、容量の問題だと分かる"""
        for raw, expected in (
            ("ERROR: Could not install packages due to an OSError: [Errno 28] No space left on device", "DISK_FULL"),
            ("ERROR: [WinError 112] ディスクに十分な空き領域がありません。", "DISK_FULL"),
            ("ERROR: No matching distribution found for x==1.0", "INSTALL_FAILED"),
        ):
            result = subprocess.CompletedProcess([], 1, raw)
            real = Builder._install
            with self.subTest(raw=raw), without_real_software(), mock.patch.object(Builder, "_install", real):
                with mock.patch("restore.build.subprocess.run", return_value=result):
                    code, text = self.run_command("start")
                self.assertEqual(code, 1)
                self.assertIn(raw, text)
                self.assertEqual("空きがなくなりました" in text, expected == "DISK_FULL")

    def test_install_never_goes_outside(self) -> None:
        """復元01：導入では外部へ取りに行かず、一覧表のハッシュ値と一致するwheelだけを使う"""
        used = {}

        def pip(command: list[str], **options: Any) -> subprocess.CompletedProcess:
            used.update(command=command, env=options["env"], cwd=options["cwd"])
            used["lines"] = Path(command[-1]).read_text(encoding="utf-8").splitlines()
            return subprocess.CompletedProcess(command, 0, "")

        real = Builder._install
        given = mock.patch.dict(os.environ, PIP_INDEX_URL="https://x.test")
        with without_real_software(), mock.patch.object(Builder, "_install", real):
            with mock.patch("restore.build.subprocess.run", pip), given:
                self.assertEqual(self.run_command("start")[0], 0)
        self.assertLessEqual(
            {"-I", "--no-index", "--isolated", "--require-hashes", "--no-deps", "--no-cache-dir"}, set(used["command"])
        )
        manifest = self.kit.manifest(self.kit.releases()[0])
        [wheel] = [file for part in manifest.parts_for(Machine().target) if part.id == "packages" for file in part.files]
        self.assertEqual(used["lines"], [f"small==1.0 --hash=sha256:{wheel.sha256}"])
        self.assertEqual(used["env"]["PIP_CONFIG_FILE"], os.devnull)
        self.assertNotIn("PIP_INDEX_URL", used["env"])
        for name in ("TMPDIR", "TEMP", "TMP"):
            self.assertTrue(Path(used["env"][name]).is_relative_to(self.temporary), name)

    def test_same_name_with_other_content(self) -> None:
        """復元05：同じ名前で中身の違う一式に入れ替わっていれば、前に復元したものを使わずに作り直す"""
        self.start()
        shutil.rmtree(self.release_folder)
        name = self.release
        self.assertEqual(self.add_release("2"), name)
        code, text, called = self.start()
        self.assertEqual((code, called), (0, ["install", "examine", "bring_up"]), text)
        self.assertIn("同じ名前で中身の違う版", text)
        self.assertEqual((self.area.versions_folder / name / "python/mark.txt").read_text(encoding="utf-8"), "2")

    def test_interrupted(self) -> None:
        """復元05：途中で中断しても、印のない版は使わず、次の実行で片付けてやり直す"""
        for step in ("install", "examine"):
            with self.subTest(step=step):
                remove(self.temporary)
                code, text, _ = self.start(**{step: KeyboardInterrupt()})
                self.assertEqual(code, 130)
                self.assertIn("中断しました", text)
                left = self.area.versions_folder / self.release
                self.assertTrue(left.is_dir(), "中断の時点のものが残っていない（試験の前提が崩れている）")
                self.assertFalse((left / INSTALLED).exists())
                self.assertEqual(self.area.versions(), [])
                (left / "半端.txt").write_text("x", encoding="utf-8")
                code, text, called = self.start()
                self.assertEqual((code, called), (0, ["install", "examine", "bring_up"]), text)
                self.assertFalse((left / "半端.txt").exists())

    def test_failed_update_keeps_the_previous_version(self) -> None:
        """復元05：新しい版の復元に失敗しても、前の版は残り、すぐに切り替えられる"""
        old = self.release
        self.assertEqual(self.start()[0], 0)
        kept = snapshot(self.area.versions_folder / old)
        self.add_release("2")
        code, text, _ = self.start(install=problems.install_failed("x"))
        self.assertEqual(code, 1)
        self.assert_explained(text, f"switch {old}")
        self.assertEqual([v.name for v in self.area.versions()], [old])
        self.assertEqual(snapshot(self.area.versions_folder / old), kept)
        self.assertEqual(self.area.current["release"], old)
        with without_real_software() as called:
            code, text = self.run_command("switch", old)
        self.assertEqual((code, called), (0, ["bring_up"]), text)

    def test_update_and_going_back(self) -> None:
        """復元05：新しい版と前の版を行き来でき、それより古い版は片付ける"""
        names = [self.release]
        self.start()
        for mark in ("2", "3"):
            names.append(self.add_release(mark))
            self.assertEqual(self.start()[0], 0)
        self.assertEqual([v.name for v in self.area.versions()], [names[2], names[1]])
        self.assertEqual(self.area.current["previous"], names[1])
        with without_real_software():
            self.assertEqual(self.run_command("switch", names[1])[0], 0)
            code, text = self.run_command("switch", names[0])
        self.assertEqual(code, 1)
        self.assert_explained(text, "すぐに使える版", names[2], "start --release")
        self.assertEqual(self.area.current["release"], names[1])

    def test_damaged_version_is_rebuilt(self) -> None:
        """復元05：完成した版のファイルが欠けたり切れたりしていれば、作り直す"""
        self.start()
        folder = self.area.versions_folder / self.release
        page = folder / "manager/runpod_manager/static/index.html"
        for damage in (page.unlink, lambda: page.write_bytes(b"")):
            damage()
            with without_real_software():
                code, text = self.run_command("switch", self.release)
            self.assertEqual(code, 1, "壊れた版に切り替えています")
            code, text, called = self.start()
            self.assertEqual((code, called), (0, ["install", "examine", "bring_up"]), text)
            self.assertIn("作り直す", text)
            self.assertGreater(page.stat().st_size, 0)
        (folder / "manager/runpod_manager/__pycache__").mkdir()
        (folder / "manager/runpod_manager/__pycache__/x.pyc").write_bytes(b"x")
        self.assertEqual(self.area.version(self.release).damage(), [])

    def test_escaping_archives_are_refused(self) -> None:
        """展開先の外へ出るファイルやリンクが入っていれば、展開せずに止まる"""
        good = {"python/python.exe": b"x", "python/bin/python3": b"x", "python/Lib/site-packages/pip/__init__.py": b""}
        for number, (files, links) in enumerate((
            ({**good, "../外.txt": b"x"}, {}),
            ({**good, "python/../../外.txt": b"x"}, {}),
            (good, {"python/外": "/etc"}),
            (good, {"python/外": "../../../.."}),
        )):  # fmt: skip
            with self.subTest(files=list(files)[-1], links=links):
                self.add_release(f"危険{number}", make_tar(files, links))
                code, text, called = self.start()
                self.assertEqual((code, called), (1, []), text)
                self.assert_explained(text, "展開できません")
                self.assertEqual([p for p in self.temporary.rglob("外*")], [])
                self.assertEqual(list(self.area.versions_folder.iterdir()), [])

    def test_leftover_work_is_stopped_first(self) -> None:
        """復元05：強制終了のあとに動き続けている導入の処理を、終わらせてからやり直す"""
        order = []
        with (
            mock.patch.object(processes, "running_in", lambda folder: [4321] if folder.exists() else []),
            mock.patch.object(processes, "started", lambda pid: "時刻"),
            mock.patch.object(processes, "terminate", lambda pid, start: order.append((pid, start))),
        ):
            (self.area.versions_folder / self.release).mkdir(parents=True)
            write_json(self.temporary / "area.json", {})
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(order[0], (4321, "時刻"))

    def test_user_folders_are_kept(self) -> None:
        """復元03：再実行しても、作業フォルダーと設定を初期化しない"""
        self.start()
        note = self.area.notebooks / "私の ノート.ipynb"
        note.write_text("{}", encoding="utf-8")
        setting = self.area.jupyter / "settings" / "a.jupyterlab-settings"
        setting.parent.mkdir(exist_ok=True)
        setting.write_text("{}", encoding="utf-8")
        theme = self.kit.settings / "manager" / "appearance.json"
        theme.write_text('{"theme": "dark"}', encoding="utf-8")
        for guide in self.area.notebooks.glob("*.md"):
            guide.unlink()
        self.start()
        self.assertEqual([p.name for p in self.area.notebooks.iterdir()], [note.name])
        self.assertTrue(setting.exists())
        self.assertIn("dark", theme.read_text(encoding="utf-8"))


class Pieces(unittest.TestCase):
    def test_parts_are_all_required(self) -> None:
        """1つの環境に必要な部品がそろっているか"""
        self.assertEqual(set(PARTS), {"restorer", "manager", "japanese", "python", "packages"})

    def test_disk_full_is_recognized(self) -> None:
        """容量不足を、ほかの書き込み失敗と取り違えない"""
        self.assertTrue(problems.is_disk_full(FULL))
        self.assertFalse(problems.is_disk_full(PermissionError(errno.EACCES, "denied")))
        area = Area(Path("x"))
        self.assertEqual(area.write_problem("展開", FULL).code, "DISK_FULL")
        other = area.write_problem("展開", PermissionError(errno.EACCES, "denied"))
        self.assertEqual((other.code, other.stage), ("AREA_NOT_WRITABLE", "展開"))
        self.assertEqual(problems.size(MIB * 1234), "1,234 MiB")
        self.assertIsInstance(other, Problem)

    def test_threads_do_not_leak(self) -> None:
        """試験が終わったあとに、動き続けるものを残さない"""
        self.assertEqual([t for t in threading.enumerate() if not t.daemon and t is not threading.main_thread()], [])
