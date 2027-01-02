"""Linuxでの通し試験。

`Screens` のほかは、専用の名前空間の中で動かす。ネットワークがなく、復元元と一時領域に
本物のマウントを使えるので、Podと同じ入口（restore.sh）を、予行演習の指定なしで呼べる。
"""

import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import quote

from rehearsal import chat
from restore import processes
from restore.area import Area, remove
from restore.japanese import GUIDE
from restore.kit import CHECKSUMS, RESTORER, VOLUME, Kit, read_checksums
from restore.machine import Machine
from restore.runtime import INFERENCE
from restore.services import ask
from tests.e2e.cdp import Chrome
from tests.restoration.lab_screen import LabScreen
from tests.restoration.linux import on_linux
from tests.restoration.support import (
    DOWNLOADS, MENUS, NOTE_CODE, NOTE_OUTPUT, TEXT, ChatManager, Result, fact, folder_size, killed_at, newest_record, run,
    shot,
)  # fmt: skip
from tests.restoring import MIB, free_port, snapshot

LABEL = "WSL"
PLACE = re.compile(r"/tmp/runpod-manager-restore-[0-9A-Za-z_-]+")


def mount(folder: Path, *options: str) -> None:
    """専用の名前空間の中だけの、メモリー上のディスク。"""
    subprocess.run(["mount", "-t", "tmpfs", "-o", ",".join(options), "tmpfs", str(folder)], check=True)


def remount(folder: Path, mode: str) -> None:
    """`mode` は ro か rw。"""
    subprocess.run(["mount", "-o", f"remount,bind,{mode},noexec,nosuid", str(folder)], check=True)


def unmount(folder: Path) -> None:
    subprocess.run(["umount", str(folder)], check=True)


@unittest.skipUnless(sys.platform == "linux", "専用の名前空間の中で動かす試験")
class InNamespace(unittest.TestCase):
    """`workspace` は本物のマウント。実行ファイルを直接動かせない設定にしておく。"""

    @classmethod
    def setUpClass(cls) -> None:
        # 専用の名前空間の外で動かすと、PCのマウントを変えてしまう
        if os.getpid() != 1 or [name for _, name in socket.if_nameindex()] != ["lo"]:
            raise unittest.SkipTest("専用の名前空間の外では実行しない")
        subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
        cls.root = Path(tempfile.mkdtemp(prefix="runpod-manager-restore-"))
        cls.addClassCleanup(remove, cls.root)
        cls.workspace = cls.root / "workspace"
        cls.workspace.mkdir()
        mount(cls.workspace, "size=600m", "noexec", "nosuid")
        cls.addClassCleanup(unmount, cls.workspace)
        cls.temporary = cls.root / "opt ai"
        cls.area = Area(cls.temporary)
        cls.kit = Kit(cls.workspace)
        # 準備も、Linuxの上で、接続せずにできることを確かめる
        done = run([
            sys.executable, "-B", "-m", "prepare", "--to", str(cls.workspace), "--downloads", str(DOWNLOADS), "--offline",
        ])  # fmt: skip
        if done.code:
            raise AssertionError(done.text)
        cls.volume_id = re.search(r"識別番号 +(\S+)", done.text).group(1)
        [release] = cls.kit.releases()
        cls.release = release.name
        (cls.kit.models / "ダミー モデル.safetensors").write_bytes(b"model" * 1000)
        cls.addClassCleanup(cls.stop)

    @classmethod
    def command(cls, name: str, *more: str, **changed: str) -> list[str]:
        options = {
            "persistent": str(cls.workspace), "temporary": str(cls.temporary), "volume-id": cls.volume_id,
        } | {key.replace("_", "-"): value for key, value in changed.items()}  # fmt: skip
        given = [part for key, value in options.items() for part in (f"--{key}", value)]
        return ["sh", str(cls.kit.setup / "restore.sh"), name, *more, *given]

    @classmethod
    def call(cls, name: str, *more: str, **changed: str) -> Result:
        return run(cls.command(name, *more, **changed))

    @classmethod
    def stop(cls) -> None:
        if cls.area.root.exists() and cls.area.inspect():
            done = cls.call("stop")
            if done.code:
                raise AssertionError(done.text)
        if left := processes.running_in(cls.root):
            raise AssertionError(f"終了しない処理：{left}")

    def assert_explained(self, done: Result, *expected: str) -> None:
        self.assertEqual(done.code, 1, done.text)
        for part in ("中止しました。", "失敗した工程", "原因", "影響", "次の操作", *expected):
            self.assertIn(part, done.text)
        self.assertNotIn("Traceback", done.text)

    def ports(self) -> dict[str, int]:
        return {
            path.stem: json.loads(path.read_text(encoding="utf-8"))["port"] for path in self.area.run.glob("*.json")
        }

    def ask_lab(self, method: str, path: str, body: object = None) -> object:
        connection = http.client.HTTPConnection("127.0.0.1", self.ports()["jupyterlab"], timeout=30)
        try:
            token = (self.area.run / "jupyterlab-token").read_text(encoding="ascii")
            headers = {"Authorization": f"token {token}", "Content-Type": "application/json"}
            connection.request(method, path, None if body is None else json.dumps(body), headers)
            response = connection.getresponse()
            data = response.read()
            self.assertLess(response.status, 400, data[:300])
            return json.loads(data) if data else None
        finally:
            connection.close()


class Isolated(InNamespace):
    """1から順に、続きとして行う。"""

    def test_1_first_start(self) -> None:
        """復元01：ネットワークのないLinuxで、書き込めないボリュームから、日本語の管理画面とJupyterLabを復元できる"""
        before = snapshot(self.workspace)
        remount(self.workspace, "ro")
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertRegex(done.text, r"合格 +復元元の接続 .*（tmpfs）")
        self.assertRegex(done.text, r"未確認 +GPU")
        self.assertRegex(done.text, r"合格 +フォントの検索 +日本語には Source Han Sans JP が選ばれる")
        self.assertRegex(done.text, r"合格 +メニューの訳文 +ファイル、編集、表示")
        record = newest_record(self.area.logs)
        fact(f"{LABEL}／初回の復元と起動", f"{record['seconds']:.1f}秒")
        for step in record["steps"]:
            fact(f"{LABEL}／初回の内訳／{step['name']}", f"{step['seconds']:.1f}秒")
        count, size = folder_size(self.temporary)
        fact(f"{LABEL}／復元後の一時領域", f"{size / MIB:,.0f} MiB（{count:,}ファイル）")
        needed = self.kit.manifest(self.kit.releases()[0]).targets["linux-x86_64"].needed_bytes
        fact(f"{LABEL}／必要な空き容量の見込み", f"{needed / MIB:,.0f} MiB")
        self.assertLess(size, needed)
        page = ask(self.ports()["manager"], "GET", "/")[1].decode()
        self.assertIn('<html lang="ja"', page)
        state = json.loads(ask(self.ports()["manager"], "GET", "/api/state")[1])
        self.assertEqual({service["state"] for service in state["services"]}, {"stopped"})
        self.assertEqual(snapshot(self.workspace), before)

    def test_2_only_this_machine(self) -> None:
        """復元07：どちらも127.0.0.1だけで待ち受ける。設定や記録は、一時領域の外に作らない"""
        listening = []
        for table in ("/proc/net/tcp", "/proc/net/tcp6"):
            for line in Path(table).read_text().splitlines()[1:]:
                fields = line.split()
                if fields[3] == "0A":
                    listening.append(fields[1].split(":")[0])
        self.assertGreaterEqual(len(listening), 2)
        self.assertEqual(set(listening), {"0100007F"})
        # 名前空間の中では管理者として動くため、利用者のフォルダーは HOME で分かる
        home = Path(os.environ["HOME"])
        self.assertFalse([name for name in (".jupyter", ".ipython", ".local/share/jupyter") if (home / name).exists()])

    def test_3_japanese_files(self) -> None:
        """復元06：日本語名と空白を含むファイルを、JupyterLabから保存して読み直せる"""
        name = "日本語 メモ（試験）.txt"
        path = f"/api/contents/{quote(name)}"
        self.ask_lab("PUT", path, {"type": "file", "format": "text", "content": TEXT})
        self.assertEqual((self.area.notebooks / name).read_text(encoding="utf-8"), TEXT)
        self.assertEqual(self.ask_lab("GET", path)["content"], TEXT)
        self.assertIn(name, [entry["name"] for entry in self.ask_lab("GET", "/api/contents/")["content"]])

    def test_4_again(self) -> None:
        """復元03：そのまま再実行しても、導入し直さず、2つ目を起動しない"""
        before = {pid: processes.started(pid) for pid in processes.running_in(self.area.versions_folder)}
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(done.text.count("起動済み"), 2, done.text)
        self.assertEqual({pid: processes.started(pid) for pid in processes.running_in(self.area.versions_folder)}, before)
        fact(f"{LABEL}／そのままの再実行", f"{newest_record(self.area.logs)['seconds']:.1f}秒")

    def test_5_recreated(self) -> None:
        """復元02：一時領域がなくなっても、同じ一式から同じものを復元できる。設定とモデルは変わらない"""
        remount(self.workspace, "rw")
        connection = http.client.HTTPConnection("127.0.0.1", self.ports()["manager"], timeout=10)
        connection.request("POST", "/api/appearance", '{"theme": "dark"}', {"Content-Type": "application/json"})
        self.assertEqual(connection.getresponse().status, 200)
        connection.close()
        before = snapshot(self.workspace)
        self.assertEqual(json.loads((self.kit.settings / "manager/appearance.json").read_text()), {"theme": "dark"})
        first = self.area.version(self.release).record["files"]
        self.stop()
        remove(self.temporary)
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        fact(f"{LABEL}／一時領域を空にしてからの復元と起動", f"{newest_record(self.area.logs)['seconds']:.1f}秒")
        self.assertEqual(self.area.version(self.release).record["files"], first, "1回目と違うものができています")
        state = json.loads(ask(self.ports()["manager"], "GET", "/api/state")[1])
        self.assertEqual(state["appearance"]["theme"], "dark")
        self.assertEqual(snapshot(self.workspace), before)

    def test_6_stop(self) -> None:
        """復元07：終了すると、起動した処理も合言葉も残らない"""
        done = self.call("stop")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(processes.running_in(self.root), [])
        self.assertEqual(list(self.area.run.iterdir()), [])


class Faults(InNamespace):
    def keep_volume(self) -> None:
        """この試験が終わるまで、永続領域が変わらないことも確かめる。"""
        before = snapshot(self.workspace)
        self.addCleanup(lambda: self.assertEqual(snapshot(self.workspace), before, "永続領域が変わっています"))

    def refused(self, *expected: str, command: list[str] | None = None, **changed: str) -> None:
        before = snapshot(self.workspace)
        self.assert_explained(run(command) if command else self.call("start", **changed), *expected)
        self.assertEqual(snapshot(self.workspace), before)
        self.assertFalse(self.temporary.exists(), "一時領域を作っています")

    def test_1_wrong_places(self) -> None:
        """復元04：接続されていない・空・読み取り不能・別のボリュームを区別し、書き込みを始めない"""
        missing, plain, empty = self.root / "ない", self.root / "未接続", self.root / "空の ボリューム"
        self.refused("見つかりません", persistent=str(missing))
        self.assertFalse(missing.exists())
        # 接続に失敗すると、マウント先には普通のフォルダーが残る。中に似たものがあっても使わない
        plain.mkdir()
        (plain / "setup").mkdir()
        self.refused("マウントされていません", persistent=str(plain))
        empty.mkdir()
        mount(empty, "size=1m")
        try:
            self.refused("空のフォルダー", persistent=str(empty))
        finally:
            unmount(empty)
        self.refused("識別番号が、指定と違います", volume_id="aaaa-bbbb-cccc")
        # 名前空間の管理者は権限の設定に関係なく読めるため、その能力を外して実行する
        mode = self.kit.setup.stat().st_mode
        limited = ["setpriv", "--bounding-set=-all", "--inh-caps=-all", *self.command("check")[2:]]
        restorer = self.root / "restore.pyz"
        restorer.write_bytes((self.kit.releases_folder / self.release / "restore.pyz").read_bytes())
        limited[3:3] = [sys.executable, "-I", str(restorer)]
        self.assertEqual(run(limited).code, 0, "能力を外しただけで失敗しています")
        self.kit.setup.chmod(0)
        try:
            done = run(limited)
        finally:
            self.kit.setup.chmod(mode)
        self.assert_explained(done, "ありますが、読み取れません", "Permission denied")
        self.refused_nothing_left()

    def refused_nothing_left(self) -> None:
        self.assertFalse(self.temporary.exists(), "一時領域を作っています")

    def test_2_small_disk(self) -> None:
        """復元05：本当に空きの少ないディスクでは、復元を始める前に、必要な量と空きを示して止まる"""
        self.keep_volume()
        self.temporary.mkdir()
        mount(self.temporary, "size=300m")
        try:
            self.assert_explained(self.call("start"), "空きが足りません", "空きは 300 MiB")
            self.assertEqual(list(self.temporary.iterdir()), [])
        finally:
            unmount(self.temporary)
            self.temporary.rmdir()

    def test_3_disk_becomes_full(self) -> None:
        """復元05：展開と導入の途中でディスクがいっぱいになっても、半端な版を起動せず、空きを作れば復元できる"""
        self.keep_volume()
        self.temporary.mkdir()
        mount(self.temporary, "size=700m")
        try:
            for stage, room in (("展開", 60), ("JupyterLabと日本語パックの導入", 60)):
                with self.subTest(stage=stage):
                    done = self.fill_during(stage, room)
                    self.assert_explained(done, "空きがなくなりました", stage)
                    self.assertEqual(self.area.versions(), [])
                    self.assertEqual(list(self.area.versions_folder.iterdir()), [], "途中のものが残っています")
            done = self.call("start")
            self.assertEqual(done.code, 0, done.text)
        finally:
            self.stop()
            unmount(self.temporary)
            self.temporary.rmdir()

    def fill_during(self, stage: str, room: int) -> Result:
        """`stage` が始まったら、空きが `room` MiB になるまで、別のファイルでディスクを埋める。

        埋めている間に次の工程へ進まないように、復元処理は止めておく。
        """
        filler = self.temporary / "logs" / "ほかのソフトのファイル"
        started = time.perf_counter()
        process = subprocess.Popen(
            self.command("start"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True,
        )  # fmt: skip
        shown = []
        for line in iter(lambda: process.stdout.read(1), ""):
            shown.append(line)
            if not filler.exists() and f"  {stage}" in "".join(shown).split("復元\n")[-1]:
                os.killpg(process.pid, signal.SIGSTOP)
                free = os.statvfs(self.temporary)
                left = free.f_bavail * free.f_frsize - room * MIB
                with filler.open("wb") as file:
                    os.posix_fallocate(file.fileno(), 0, max(left, 1))
                os.killpg(process.pid, signal.SIGCONT)
        process.wait()
        process.stdout.close()
        filler.unlink()
        return Result(process.returncode, "".join(shown), time.perf_counter() - started)

    def test_4_read_only_area(self) -> None:
        """復元05：一時領域に書き込めなければ、場所と原因を示して止まる"""
        self.keep_volume()
        self.temporary.mkdir()
        mount(self.temporary, "size=700m", "ro")
        try:
            self.assert_explained(self.call("start"), "書き込めません", "Read-only file system")
        finally:
            unmount(self.temporary)
            self.temporary.rmdir()

    def test_5_damage(self) -> None:
        """復元05：配布物が途中で切れていたり、1文字だけ違ったりすれば、使わずに止まる。元に戻せば復元できる"""
        packages = self.kit.releases_folder / self.release / "packages-linux-x86_64.zip"
        data = packages.read_bytes()
        packages.write_bytes(data[:-1000])
        self.refused("packages-linux-x86_64.zip", "一覧表と一致しません")
        middle = len(data) // 2
        packages.write_bytes(data[:middle] + bytes([data[middle] ^ 1]) + data[middle + 1 :])
        # 大きさが同じなので、点検は通る。取り込みながらの照合で見つける
        before = snapshot(self.workspace)
        self.assert_explained(self.call("start"), "packages-linux-x86_64.zip", "ハッシュ値が違います")
        self.assertEqual(snapshot(self.workspace), before)
        self.assertEqual(self.area.versions(), [])
        packages.write_bytes(data)
        self.assertEqual(self.call("check").code, 0)


class Interrupted(InNamespace):
    def test_killed_and_retried(self) -> None:
        """復元05：展開中の強制終了と、導入中のCtrl+Cの後、半端な版を起動せず、次の実行で復元できる"""
        before = snapshot(self.workspace)
        killed_at(self.command("start"), "展開", 0.3, group=signal.SIGKILL)
        self.check_nothing_is_used()
        shown = killed_at(self.command("start"), "JupyterLabと日本語パックの導入", 1.0, group=signal.SIGINT)
        self.assertIn("中断しました。途中のものは使われません。", shown)
        self.assertNotIn("Traceback", shown)
        self.check_nothing_is_used()
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(snapshot(self.workspace), before)
        self.assertEqual(list(self.area.work.iterdir()), [])

    def check_nothing_is_used(self) -> None:
        self.assertEqual(self.area.versions(), [])
        status = self.call("status")
        self.assertEqual(status.text.count("停止中"), 2, status.text)
        self.assert_explained(self.call("switch", self.release), "すぐに使える版")


class NewRelease(InNamespace):
    """送った新しい版を、本物のマウントに加える。1から順に、続きとして行う。"""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.old = cls.release
        # 手元のPCの写し。識別番号と、前からある版の名前があれば、次の番号の版を準備できる
        pc = cls.root / "PCの 写し"
        (pc / "setup" / "releases" / cls.old).mkdir(parents=True)
        shutil.copy(cls.kit.setup / VOLUME, pc / "setup")
        done = run([
            sys.executable, "-B", "-m", "prepare", "--to", str(pc), "--downloads", str(DOWNLOADS), "--offline",
        ])  # fmt: skip
        if done.code:
            raise AssertionError(done.text)
        cls.new = re.search(r"版 (\S+) を準備しました", done.text).group(1)
        cls.sent = pc / "setup" / "releases" / cls.new
        cls.added = cls.kit.releases_folder / cls.new
        cls.before = snapshot(cls.workspace)

    def release_command(self, *words: str) -> list[str]:
        return ["sh", str(self.sent / "restore.sh"), *self.command("release", *words)[2:]]

    def assert_used(self, name: str) -> None:
        """前からある入口で、版を指定せずに起動したときに使われる版。前からあるものは、変わっていない。"""
        done = self.call("check")
        self.assertEqual(done.code, 0, done.text)
        self.assertRegex(done.text, rf"合格 +使う版 +{re.escape(name)}（")
        now = snapshot(self.workspace)
        inside = self.added.relative_to(self.workspace).as_posix()
        self.assertEqual({key: value for key, value in now.items() if not key.startswith(f"{inside}/")}, self.before)

    def test_1_only_reads(self) -> None:
        """第4回修正B：点検は、書き込めない接続でも最後まで進む。加える操作は、フォルダーを作れないことを示して止まる"""
        remount(self.workspace, "ro")
        try:
            done = run(self.release_command("check"))
            self.assertEqual(done.code, 0, done.text)
            self.assertRegex(done.text, r"合格 +復元元の接続 .*（tmpfs）")
            self.assertIn("加えられます。何も書き込んでいません。", done.text)
            done = run(self.release_command("add"))
            self.assert_explained(done, "を作れません", "Read-only file system", "永続領域には、何も書き込んでいません。")
        finally:
            remount(self.workspace, "rw")
        self.assertFalse(self.added.exists())
        self.assertFalse(self.temporary.exists(), "一時領域を作っています")

    def test_2_killed_at_every_file(self) -> None:
        """第4回修正B：どのファイルを書いているときに強制終了しても、照合表がそろうまでは、前の版が使われる"""
        names = sorted(path.name for path in self.sent.iterdir() if path.name != CHECKSUMS)
        steps = [*(f"{name} を書く" for name in names), f"{len(names)}件を、永続領域から読み直す", f"{CHECKSUMS} を書く"]
        for step in steps:
            with self.subTest(step=step):
                killed_at(self.release_command("add"), step, 0, group=signal.SIGKILL)
                table = self.added / CHECKSUMS
                complete = table.exists() and read_checksums(table.read_text(encoding="utf-8")) is not None
                self.assertLessEqual(complete, step == steps[-1], "照合表が、先に置かれています")
                self.assert_used(self.new if complete else self.old)
                self.assertEqual(run(self.release_command("check")).code, 0 if complete else 1)
                shutil.rmtree(self.added)

    def test_3_disk_becomes_full(self) -> None:
        """第4回修正B：本当に空きがなければ書く前に止まる。点検を省いて途中でいっぱいになっても、前の版はそのまま使える"""
        filler = self.workspace / "ほかのファイル"
        space = os.statvfs(self.workspace)
        with filler.open("wb") as file:
            os.posix_fallocate(file.fileno(), 0, space.f_bavail * space.f_frsize - 40 * MIB)
        try:
            self.assert_explained(run(self.release_command("add")), "永続領域の空きが足りません", "空きは 40 MiB")
            self.assertFalse(self.added.exists())
            done = run(self.release_command("add", "--skip-space-check"))
            self.assert_explained(done, "空きがなくなり", "No space left on device", "照合表を置いていないので、使われません。")
            self.assertFalse((self.added / CHECKSUMS).exists())
        finally:
            filler.unlink()
        self.assert_used(self.old)
        shutil.rmtree(self.added)

    def test_4_table_appears_first(self) -> None:
        """第4回修正B：照合表と復元処理だけが先に現れると、版を指定しない点検は止まるが、前の版を指定すれば復元できる"""
        self.added.mkdir()
        for name in (CHECKSUMS, RESTORER):
            shutil.copy(self.sent / name, self.added)
        self.assert_explained(self.call("check"), f"版 {self.new} の配布物 manifest.json がありません。", "終わるのを待って")
        done = self.call("check", "--release", self.old)
        self.assertEqual(done.code, 0, done.text)
        self.assertRegex(done.text, rf"合格 +使う版 +{re.escape(self.old)}（")
        self.assert_explained(run(self.release_command("check")), "そろっていない", "manifest.json：ありません")
        shutil.rmtree(self.added)

    def test_5_added(self) -> None:
        """第4回修正B：最後まで加えると、前からある入口でも、版を指定しなければ新しい版が、指定すれば前の版が使われる"""
        done = run(self.release_command("add"))
        self.assertEqual(done.code, 0, done.text)
        self.assertIn(f"版を指定せずに起動すると、{self.new} が使われます。", done.text)
        self.assertIn(f"sh {self.kit.setup / 'restore.sh'} start --release {self.old} --persistent", done.text)
        self.assert_used(self.new)
        done = self.call("check", "--release", self.old)
        self.assertEqual(done.code, 0, done.text)
        listed = subprocess.run(["sha256sum", "-c", CHECKSUMS], cwd=self.added, capture_output=True, text=True)
        self.assertEqual((listed.returncode, listed.stdout.count(": OK\n")), (0, 7), listed.stdout)
        self.assertEqual(run(self.release_command("check")).code, 0)
        self.assert_explained(run(self.release_command("add")), "同じ名前の版", "照合表がある")


class ChatMode(InNamespace):
    """実モデル用の画面。1から順に、続きとして行う。推論サーバーとモデルは、模擬試験用の代わり。"""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.chat_port = free_port()
        cls.simulated = chat.build(cls.root / "模擬 推論", port=cls.chat_port, models=cls.kit.models)
        cls.before = snapshot(cls.workspace)
        # 会話AIを起動するときも、永続領域には書き込まない。書けない接続のまま、最後まで試す
        remount(cls.workspace, "ro")

    def start_screen(self) -> ChatManager:
        done = self.call("start", "--mode", "gemma", "--rehearsal", simulate_chat=str(self.simulated))
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("実モデル用・模擬試験。AIは起動していません（会話・画像認識：停止中）", done.text)
        self.assertTrue(Machine().port_is_free(self.chat_port))
        return ChatManager(self.ports()["manager"])

    def inference(self) -> list[int]:
        """一時領域の展開先から動いている、推論サーバーの処理。"""
        place = str(self.area.versions_folder / self.release / INFERENCE)
        found = []
        for folder in Path("/proc").glob("[0-9]*"):
            try:
                words = (folder / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if any(word.decode(errors="replace").startswith(place) for word in words[:3]):
                found.append(int(folder.name))
        return found

    def running(self) -> dict[str, object]:
        return {path.stem: json.loads(path.read_text(encoding="utf-8"))["pid"] for path in self.area.run.glob("*.json")}

    def test_1_talk_and_end(self) -> None:
        """第4回T11：復元したものだけで会話AIが動き、返答する。AIを終了すると推論サーバーとポートだけがなくなり、JupyterLabは続く"""
        manager = self.start_screen()
        self.assertEqual(self.inference(), [])
        before = self.running()
        manager.start()
        self.assertEqual(len(self.inference()), 1)
        self.assertFalse(Machine().port_is_free(self.chat_port))
        keys = list((self.area.versions_folder / self.release / INFERENCE).glob("run-*/key"))
        self.assertEqual(keys, [], "一時鍵のファイルが残っています")
        self.assertIn("日本語で返事をしてください", manager.say("日本語で返事をしてください"))
        manager.end()
        self.assertEqual(self.inference(), [])
        self.assertTrue(Machine().port_is_free(self.chat_port))
        self.assertEqual(self.running(), before)
        self.assertEqual(self.ask_lab("GET", "/api/kernels"), [])

    def test_2_stop_everything(self) -> None:
        """第4回T11：会話AIを動かしたまま restore.sh stop を実行しても、推論サーバー、ポート、合言葉のどれも残らない"""
        ports = [*self.ports().values(), self.chat_port]
        ChatManager(self.ports()["manager"]).start()
        self.assertEqual(len(self.inference()), 1)
        done = self.call("stop")
        self.assertEqual(done.code, 0, done.text)
        self.assertLess(done.seconds, 30, "終了の依頼ではなく、時間切れで終わらせています")
        fact(f"{LABEL}／会話AI（模擬）を動かしたままの全サービスの終了", f"{done.seconds:.1f}秒")
        self.assertEqual((self.inference(), processes.running_in(self.root)), ([], []))
        self.assertEqual(list(self.area.run.iterdir()), [])
        for port in ports:
            self.assertTrue(Machine().port_is_free(port), port)

    def test_3_killed_manager(self) -> None:
        """第4回T11：管理画面だけが強制終了されても、restore.sh stop で、残った推論サーバーを終わらせられる"""
        self.start_screen().start()
        os.kill(self.running()["manager"], signal.SIGKILL)
        time.sleep(0.5)
        self.assertEqual(len(self.inference()), 1, "試験の前提（推論サーバーだけが残る）になっていません")
        done = self.call("stop")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual((self.inference(), processes.running_in(self.root)), ([], []))
        self.assertTrue(Machine().port_is_free(self.chat_port))

    def test_4_back_to_the_demo(self) -> None:
        """第4回T11：何も付けずに起動するとデモに戻る。永続領域は、最初から最後まで変わらない"""
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("デモ・実機未接続。AIは起動していません", done.text)
        self.assertEqual(snapshot(self.workspace), self.before)


class Screens(unittest.TestCase):
    """Linuxで動く管理画面とJupyterLabを、WindowsのChromeで開いて操作する。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = run(on_linux("mktemp", "-d", "/tmp/runpod-manager-restore-XXXXXXXX")).text.strip()
        if not PLACE.fullmatch(cls.folder):
            raise AssertionError(f"作業用のフォルダーを作れません：{cls.folder}")
        cls.addClassCleanup(cls.clean)
        cls.ports = {"manager_port": free_port(), "jupyter_port": free_port()}
        subprocess.run(
            on_linux("tee", f"{cls.folder}/rehearsal.json"), input=json.dumps(cls.ports).encode(), check=True,
            stdout=subprocess.DEVNULL,
        )  # fmt: skip
        done = cls.rehearse("prepare", "--offline")
        if done.code:
            raise AssertionError(done.text)
        cls.chrome = Chrome()
        cls.addClassCleanup(cls.chrome.close)

    @classmethod
    def rehearse(cls, name: str, *more: str) -> Result:
        return run(on_linux("python3", "-B", "-X", "utf8", "-m", "rehearsal", name, *more, "--folder", cls.folder))

    @classmethod
    def clean(cls) -> None:
        stopped = cls.rehearse("stop")
        assert PLACE.fullmatch(cls.folder)
        removed = run(on_linux("rm", "-rf", "--", cls.folder))
        if stopped.code or removed.code:
            raise AssertionError(f"後片付けが終わっていません：{stopped.text}{removed.text}")

    def wait_until_reachable(self, port: int) -> None:
        """WSLの中で待ち受けが始まってから、Windowsから届くようになるまでに、1秒ほどかかる。"""
        end = time.monotonic() + 15
        while True:
            try:
                return socket.create_connection(("127.0.0.1", port), timeout=5).close()
            except OSError:
                self.assertLess(time.monotonic(), end, f"WSLのポート {port} に、Windowsから届きません")
                time.sleep(0.2)

    def test_japanese_screens(self) -> None:
        """復元06：Linuxに復元した管理画面とJupyterLabが日本語で開き、日本語名のファイルを保存して開き直せる"""
        done = self.rehearse("start")
        self.assertEqual(done.code, 0, done.text)
        for port in self.ports.values():
            self.wait_until_reachable(port)
        page = self.chrome.new_page()
        page.goto(f"http://127.0.0.1:{self.ports['manager_port']}/")
        page.wait("document.querySelector('#main h1')")
        self.assertIn("デモ・実機未接続", page.evaluate("document.body.innerText"))
        found = run(on_linux("cat", f"{self.folder}/temporary/run/jupyterlab-token")).text
        lab = LabScreen(self.chrome.new_page(), f"http://127.0.0.1:{self.ports['jupyter_port']}/lab?token={found}")
        lab.open()
        self.assertEqual(lab.menus, MENUS)
        name, note = "日本語 メモ（試験）.txt", "日本語 ノート 1.ipynb"
        lab.new_from_launcher("テキストファイル")
        lab.write_text(TEXT)
        lab.save_as(name)
        saved = run(on_linux("cat", f"{self.folder}/temporary/notebooks/{name}")).text
        self.assertEqual(saved, TEXT)
        lab.close_tab()
        lab.open_file(name)
        lab.wait_for_text(TEXT)
        lab.new_from_launcher("Python 3 (ipykernel)")
        self.assertEqual(lab.run_cell(NOTE_CODE), NOTE_OUTPUT)
        lab.save_as(note)
        shot(lab.page, "57-restored-jupyterlab-linux.png")
        lab.close_tab()
        lab.open_file(note)
        self.assertEqual(lab.outputs(), NOTE_OUTPUT)

    def test_reset_asks_first(self) -> None:
        """復元02：Linuxでも、置いたままの案内は数えず、書き換えた案内は確かめる。取り消せば、サービスは動いたまま"""
        self.assertEqual(self.rehearse("start").code, 0)
        notebooks = f"{self.folder}/temporary/notebooks"
        for command, expected in (
            (("touch", f"{notebooks}/復元 日本語メモ.txt"), False),
            (("tee", "-a", f"{notebooks}/{GUIDE}"), True),
        ):
            self.assertEqual(run(on_linux(*command), given="追記\n").code, 0)
            done = self.rehearse("reset")
            self.assertEqual(done.code, 1, done.text)
            self.assertIn("復元 日本語メモ.txt", done.text)
            self.assertEqual(f"  {GUIDE}（" in done.text, expected, done.text)
            self.assertIn("何も消していません", done.text)
        status = self.rehearse("status").text
        self.assertEqual(status.count("起動中"), 2, status)
        self.assertNotIn("応答がありません", status)
