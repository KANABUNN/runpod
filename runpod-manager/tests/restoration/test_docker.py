"""Podにいちばん近い形の通し試験。

Pythonが入っていないコンテナーに、一式のフォルダーを /workspace として接続し、/opt/ai へ復元する。
コンテナーを消して作り直すことで、Podを停止すると一時ディスクが空になる動きを再現する。
"""

import json
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from prepare.__main__ import prepare
from restore.area import remove
from restore.kit import CHECKSUMS, RESTORER, Kit
from runpod_manager import __version__
from tests.restoration.linux import IMAGE
from tests.restoration.support import DOWNLOADS, PROJECT, Result, add_old_release, fact, run
from tests.restoring import snapshot

LABEL = "Docker"
ENTRY = "/workspace/setup/restore.sh"
FALLBACK = "Python 3.12 以上が見つからないため、復元用の一式に入っているPythonを、作業用の場所（/tmp/"
# コンテナーの中で、復元したPythonを使って2つのサーバーに問い合わせる
ASK = """
import http.client, json, pathlib
def ask(port, path, **headers):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    connection.request("GET", path, headers=headers)
    return json.loads(connection.getresponse().read())
token = pathlib.Path("/opt/ai/run/jupyterlab-token").read_text()
state = ask(8790, "/api/state")
packs = ask(8890, "/lab/api/translations/", Authorization=f"token {token}")
print(json.dumps({"ai": [s["state"] for s in state["services"]], "languages": sorted(packs["data"])}))
"""


class InContainer(unittest.TestCase):
    """一式のフォルダーを用意し、コンテナーを1つずつ作っては消す。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(tempfile.mkdtemp(prefix="runpod-manager-restore-")).resolve()
        cls.addClassCleanup(remove, cls.root)
        cls.persistent = cls.root / "永続 領域"
        cls.persistent.mkdir()
        cls.volume_id, cls.release = prepare(cls.persistent, ["linux-x86_64"], downloads=DOWNLOADS, offline=True)
        (cls.persistent / "models" / "ダミー モデル.safetensors").write_bytes(b"model" * 1000)
        cls.container = ""
        cls.addClassCleanup(cls.discard)

    @classmethod
    def launch(cls, places: dict[str, Path], *command: str, writable: bool = False) -> None:
        """一時ディスクが空の、新しいコンテナー。ネットワークはつながない。`places` は、中での場所と、このPCでの場所。

        `writable` で書き込めるようになるのは、/workspace だけ。
        """
        cls.discard()
        name = f"runpod-manager-restore-{secrets.token_hex(4)}"
        mounts = []
        for to, source in places.items():
            end = "" if writable and to == "/workspace" else ",readonly"
            mounts += ["--mount", f"type=bind,source={source},target={to}{end}"]
        subprocess.run(
            ["docker", "run", "--detach", "--rm", "--pull", "never", "--network", "none", "--name", name,
             *mounts, "--entrypoint", command[0], IMAGE, *command[1:]],
            check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        )  # fmt: skip
        cls.container = name

    @classmethod
    def discard(cls) -> None:
        if cls.container:
            subprocess.run(["docker", "kill", cls.container], check=True, stdout=subprocess.DEVNULL)
            cls.container = ""

    def inside(self, *command: str) -> Result:
        return run(["docker", "exec", self.container, *command])

    def assert_works(self) -> None:
        python = f"/opt/ai/versions/{self.release}/python/bin/python3"
        answer = self.inside(python, "-I", "-c", ASK)
        self.assertEqual(answer.code, 0, answer.text)
        found = json.loads(answer.text)
        self.assertEqual(set(found["ai"]), {"stopped"})
        self.assertIn("ja_JP", found["languages"])


class WithoutPython(InContainer):
    """1から順に、続きとして行う。"""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.create()

    @classmethod
    def create(cls, *, writable: bool = False) -> None:
        cls.launch({"/workspace": cls.persistent}, "sleep", "900", writable=writable)

    def call(self, *words: str) -> Result:
        return self.inside(
            "sh", ENTRY, *words, "--persistent", "/workspace", "--temporary", "/opt/ai", "--volume-id", self.volume_id
        )

    def record(self) -> dict:
        shown = self.inside("sh", "-c", "cat \"$(ls /opt/ai/logs/restore-*.json | tail -n 1)\"")
        return json.loads(shown.text)

    def installed(self) -> dict:
        return json.loads(self.inside("cat", f"/opt/ai/versions/{self.release}/installed.json").text)

    def test_1_broken_python(self) -> None:
        """復元05：Pythonがなく、一式のPythonも壊れているときは、何も作らずに、原因と次の操作を示す"""
        self.assertNotEqual(self.inside("sh", "-c", "command -v python3").code, 0, "Pythonが入っているイメージです")
        archive = self.persistent / "setup" / "releases" / self.release / "python-linux-x86_64.tar.gz"
        data = archive.read_bytes()
        archive.write_bytes(data[:-1])
        try:
            done = self.call("start")
        finally:
            archive.write_bytes(data)
        self.assertEqual(done.code, 1, done.text)
        for part in ("中止しました。", "失敗した工程", "原因", "影響", "次の操作", "がないか、壊れています"):
            self.assertIn(part, done.text)
        self.assertNotEqual(self.inside("test", "-e", "/opt/ai").code, 0, "一時領域を作っています")
        self.assertEqual(self.inside("sh", "-c", "ls -A /tmp").text, "", "展開したPythonが残っています")

    def test_1_check(self) -> None:
        """復元04：Pythonがなければ、点検でも一式のPythonを作業用の場所に展開し、終わったら消す。ほかには書き込まない"""
        before = snapshot(self.persistent)
        done = self.call("check")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn(FALLBACK, done.text)
        self.assertRegex(done.text, r"未確認 +GPU .*nvidia-smi")
        self.assertEqual(self.inside("sh", "-c", "ls -A /tmp").text, "", "展開したPythonが残っています")
        self.assertNotEqual(self.inside("test", "-e", "/opt/ai").code, 0, "一時領域を作っています")
        self.assertEqual(snapshot(self.persistent), before)

    def test_2_first_start(self) -> None:
        """復元01：Pythonのないコンテナーで、読み取り専用の /workspace から /opt/ai へ復元して起動できる"""
        before = snapshot(self.persistent)
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn(FALLBACK, done.text)
        self.assertRegex(done.text, r"合格 +復元元の接続 +/workspace にマウントされている")
        self.assertRegex(done.text, r"未確認 +GPU")
        self.assertRegex(done.text, r"未確認 +フォントの検索")
        self.assert_works()
        record = self.record()
        fact(f"{LABEL}／初回の復元と起動", f"{record['seconds']:.1f}秒")
        fact(f"{LABEL}／復元に使うPythonの用意も含めた初回の全体", f"{done.seconds:.1f}秒")
        self.assertEqual(snapshot(self.persistent), before)
        self.assertEqual(self.inside("sh", "-c", "ls -A /tmp").text, "", "展開したPythonが残っています")

    def test_3_again(self) -> None:
        """復元03：そのまま再実行しても、導入し直さず、2つ目を起動しない"""
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(done.text.count("起動済み"), 2, done.text)
        fact(f"{LABEL}／そのままの再実行", f"{self.record()['seconds']:.1f}秒")
        status = self.call("status")
        self.assertEqual(status.text.count("起動中"), 2, status.text)
        self.assertNotIn(FALLBACK, status.text, "復元済みのPythonがあるのに、展開し直しています")
        # 版を作り直すことがある操作では、書く順にかかわらず、復元済みのPythonを使わない
        done = self.call("--release", self.release, "start")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn(FALLBACK, done.text)

    def test_4_recreated(self) -> None:
        """復元02：コンテナーを作り直しても、同じ一式から同じものを復元できる。設定の控えも戻る"""
        first = self.installed()["files"]
        self.create(writable=True)
        self.assertNotEqual(self.inside("test", "-e", "/opt/ai").code, 0)
        before = snapshot(self.persistent)
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertEqual(self.installed()["files"], first, "1回目と違うものができています")
        self.assertEqual(snapshot(self.persistent), before)
        self.assert_works()
        folder = "/opt/ai/jupyter/settings/@jupyterlab/apputils-extension"
        chosen = '{"theme": "JupyterLab Dark"}'
        self.inside("sh", "-c", f"mkdir -p {folder} && printf '%s' '{chosen}' > {folder}/themes.jupyterlab-settings")
        saved = self.call("save-settings")
        self.assertEqual(saved.code, 0, saved.text)
        self.assertRegex(saved.text, r"控え 0001 として永続領域に保存しました")
        self.create()
        done = self.call("start")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("控え 0001 から戻しました", done.text)
        self.assertEqual(self.inside("cat", f"{folder}/themes.jupyterlab-settings").text, chosen)
        after = snapshot(self.persistent)
        self.assertEqual({name: after[name] for name in before}, before)
        self.assertTrue(all(name.startswith("setup/settings/jupyterlab/0001/") for name in set(after) - set(before)))

    def test_5_stop(self) -> None:
        """復元07：終了すると、起動した処理が残らない。一式の照合は、標準の道具だけでもできる"""
        done = self.call("stop")
        self.assertEqual(done.code, 0, done.text)
        # 終了した処理は、親（この試験では sleep）が引き取るまで、一覧に Z として残る
        listed = self.inside("sh", "-c", "for f in /proc/[0-9]*/stat; do sed 's/.*) \\(.\\).*/\\1/' $f; readlink ${f%stat}exe; done").text
        self.assertNotIn("/opt/ai/", listed)
        checked = self.inside("sh", "-c", f"cd /workspace/setup/releases/{self.release} && sha256sum -c checksums.txt")
        self.assertEqual(checked.code, 0, checked.text)
        self.assertEqual(len(re.findall(r": OK$", checked.text, re.MULTILINE)), len(Kit(self.persistent).releases()[0].checksums))


class WithOldRelease(InContainer):
    """0.3.1 だけが入っているボリュームと、PCから送って展開した新しい版。試験は、受け継いだ側に書く。

    0.3.1 は、基準コミットのソースと準備の処理で作る。新しい版は、手順書と同じく、手元のPCの写しで準備し、
    その版のフォルダーだけを取り出す。ボリュームの入口（restore.sh）は、前の版のままになる。
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = Path(tempfile.mkdtemp(prefix="runpod-manager-restore-")).resolve()
        cls.addClassCleanup(remove, cls.root)
        cls.persistent = cls.root / "永続 領域"
        cls.persistent.mkdir()
        cls.container = ""
        cls.addClassCleanup(cls.discard)
        cls.old = add_old_release(cls.persistent, "linux-x86_64")
        cls.kit = Kit(cls.persistent)
        cls.pc = cls.root / "PCの 写し"
        shutil.copytree(cls.kit.setup, cls.pc / "setup")
        cls.volume_id, cls.release = prepare(cls.pc, ["linux-x86_64"], downloads=DOWNLOADS, offline=True)
        place = Path("setup", "releases", cls.release)
        cls.sent = cls.root / "展開した 一式"
        shutil.copytree(cls.pc / place, cls.sent / place)
        cls.added = cls.persistent / place
        cls.names = sorted(path.name for path in (cls.sent / place).iterdir())
        (cls.kit.models / "ダミー モデル.safetensors").write_bytes(b"model" * 1000)
        (cls.kit.settings / "manager" / "appearance.json").write_text('{"theme": "dark"}', encoding="utf-8")
        cls.before = snapshot(cls.persistent)

    @classmethod
    def create(cls, *, writable: bool = False) -> None:
        cls.launch({"/workspace": cls.persistent, "/root/kit": cls.sent}, "sleep", "900", writable=writable)

    @property
    def sent_entry(self) -> str:
        """送った一式の、版のフォルダーにある入口。"""
        return f"/root/kit/setup/releases/{self.release}/restore.sh"

    @property
    def places(self) -> tuple[str, ...]:
        return ("--persistent", "/workspace", "--temporary", "/opt/ai", "--volume-id", self.volume_id)

    def call(self, *words: str, entry: str = ENTRY) -> Result:
        return self.inside("sh", entry, *words, *self.places)

    def add(self, *words: str) -> Result:
        return self.call("release", *words, entry=self.sent_entry)

    def assert_existing_kept(self) -> dict[str, tuple[int, str]]:
        """前からあるファイルは、更新日時も中身も変わらない。新しい版のフォルダーのほかに、増えたものもない。"""
        now = snapshot(self.persistent)
        inside = f"setup/releases/{self.release}/"
        self.assertEqual({name: value for name, value in now.items() if not name.startswith(inside)}, self.before)
        return now

    def state(self) -> dict:
        """動いている管理画面の状態。どちらの版のPythonからでも尋ねられる。"""
        code = (
            "import http.client as h, json\n"
            "def ask(path):\n"
            "    c = h.HTTPConnection('127.0.0.1', 8790, timeout=30); c.request('GET', path)\n"
            "    return json.loads(c.getresponse().read())\n"
            "print(json.dumps({**ask('/api/state'), 'version': ask('/api/meta')['version'], 'app': ask('/api/ping')['app']}))"
        )
        answer = self.inside("sh", "-c", f'set -- /opt/ai/versions/*/python/bin/python3; "$1" -I -c "{code}"')
        self.assertEqual(answer.code, 0, answer.text)
        return json.loads(answer.text)

    def assert_old(self) -> None:
        state = self.state()
        self.assertEqual((state["version"], state["app"]), ("0.3.1", "runpod-manager-demo"))
        self.assertIn("demo", state)
        self.assertEqual(state["appearance"]["theme"], "dark")


class Update(WithOldRelease):
    """0.3.1 が入っているボリュームに新しい版を加えて、行き来する。1から順に、続きとして行う。"""

    def assert_new(self) -> None:
        state = self.state()
        self.assertEqual((state["version"], state["app"], state["mode"]), (__version__, "runpod-manager-gemma", "gemma"))
        self.assertNotIn("demo", state)
        labels = {service["id"]: service["label"] for service in state["services"]}
        self.assertEqual(labels.pop("chat"), "未導入")
        self.assertEqual(set(labels.values()), {"未接続"})
        self.assertEqual(state["appearance"]["theme"], "dark")

    def test_1_new_release_is_added(self) -> None:
        """第4回修正B：Pythonのないコンテナーでも、送った一式だけで点検して加えられる。共通の入口も手引きも、前の版のまま変わらない"""
        self.assertEqual((self.old, self.release), ("0001-0.3.1", f"0002-{__version__}"))
        self.create()
        checked = self.add()
        self.assertEqual(checked.code, 0, checked.text)
        for part in ("加えられます。何も書き込んでいません。", f"{self.old}。7件とも、中身まで照合表と一致"):
            self.assertIn(part, checked.text)
        self.assertRegex(checked.text, r"合格 +復元元の接続 +/workspace にマウントされている")
        self.create(writable=True)
        done = self.add("add")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("加え終わりました。8件とも、永続領域から読み直して、送った版と一致しました。", done.text)
        self.assertNotIn("まだ確かめられません", done.text)
        type(self).after = self.assert_existing_kept()
        self.assertEqual(set(self.after) - set(self.before), {f"setup/releases/{self.release}/{name}" for name in self.names})
        for name in ("restore.sh", "README.md"):  # 手元のPCの写しでは、準備の処理が新しくしている
            self.assertNotEqual((self.pc / "setup" / name).read_bytes(), (self.kit.setup / name).read_bytes())
        # 標準の道具だけでも、同じことを確かめられる
        listed = self.inside("sh", "-c", f"cd /workspace/setup/releases/{self.release} && sha256sum -c checksums.txt")
        self.assertEqual((listed.code, listed.text.count(": OK\n")), (0, 7), listed.text)
        again = self.add("add")
        self.assertEqual(again.code, 1, again.text)
        self.assertIn("同じ名前の版", again.text)
        self.assertEqual(self.add("check").code, 0)
        self.assertEqual(snapshot(self.persistent), self.after)
        # ここから先は、書き込めない接続で行う
        self.create()

    def test_2_old_then_new(self) -> None:
        """第4回T11：前の版で動いているところから、実モデル用の新しい版へ切り替わる。モデルがなければ「未導入」と表示する"""
        done = self.call("start", "--release", self.old)
        self.assertEqual(done.code, 0, done.text)
        self.assert_old()
        done = self.call("start", "--mode", "gemma")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("実モデル用。AIは起動していません（会話・画像認識：未導入）", done.text)
        self.assert_new()

    def test_3_back_and_forth(self) -> None:
        """第4回T11：前の版には、切り替え（switch）でも、版を指定した起動でも戻れる。前の版には実モデル用の画面がないと伝える"""
        done = self.call("switch", self.old)
        self.assertEqual(done.code, 0, done.text)
        fact(f"{LABEL}／前の版（0.3.1）への切り替え", f"{done.seconds:.1f}秒")
        self.assert_old()
        refused = self.call("switch", self.old, "--mode", "gemma")
        self.assertEqual(refused.code, 1, refused.text)
        for part in (self.old, "実モデル用", "--mode を付けずに", "のままです"):
            self.assertIn(part, refused.text)
        self.assert_old()
        done = self.call("switch", self.release, "--mode", "gemma")
        self.assertEqual(done.code, 0, done.text)
        self.assert_new()
        # 前の版に入っている、前の復元処理から戻しても、新しい管理画面を残さない
        done = self.call("start", "--release", self.old)
        self.assertEqual(done.code, 0, done.text)
        self.assert_old()
        listed = self.inside("sh", "-c", "for f in /proc/[0-9]*/exe; do readlink $f; done; true").text
        self.assertNotIn(self.release, listed)

    def test_4_model_command(self) -> None:
        """第4回T11：モデルの点検は、Pythonのないコンテナーでも前の入口から動く。つながらなければ、理由を示して何も変えない"""
        done = self.call("model", "--offline")
        self.assertEqual(done.code, 0, done.text)
        self.assertIn("gemma-4-31B-it-Q8_0.gguf　32,635,676,896 バイト", done.text)
        self.assertIn("準備は、まだ終わっていません", done.text)
        for words in (("model",), ("model", "fetch")):
            done = self.call(*words, entry=f"/workspace/setup/releases/{self.release}/restore.sh")
            self.assertEqual(done.code, 1, done.text)
            for part in ("中止しました。", "に接続できません", "次の操作", "まだ使えません"):
                self.assertIn(part, done.text)
        done = self.call("model", "--release", self.old)
        self.assertNotEqual(done.code, 0)

    def test_5_stop(self) -> None:
        """第4回T11：終了すると、どちらの版の処理も残らない。永続領域は、行き来の前後で変わらない"""
        done = self.call("stop")
        self.assertEqual(done.code, 0, done.text)
        listed = self.inside("sh", "-c", "for f in /proc/[0-9]*/exe; do readlink $f; done; true").text
        self.assertNotIn("/opt/ai/", listed)
        self.assertEqual(snapshot(self.persistent), self.after, "永続領域が変わっています")


class InterruptedUpdate(WithOldRelease):
    """新しい版を加えている途中でPodが止まったボリューム。1から順に、続きとして行う。"""

    def start(self, *words: str) -> Result:
        done = self.call("start", *words)
        self.assertEqual(done.code, 0, done.text)
        self.assertRegex(done.text, rf"合格 +使う版 +{re.escape(self.old)}（")
        self.assert_old()
        return done

    def test_1_killed_while_adding(self) -> None:
        """第4回修正B：新しい版を書いている途中で止まっても、作り直したPodで、いつもの起動が前の版で成功する"""
        self.create(writable=True)
        folder = f"/workspace/setup/releases/{self.release}"
        adding = " ".join(("sh", self.sent_entry, "release", "add", *self.places))
        # 大きいファイルを書き始めたら、コンテナーの中の処理をすべて強制終了する
        self.inside("sh", "-c", f"{adding} & until [ -e {folder}/python-linux-x86_64.tar.gz ]; do sleep 0.01; done; kill -9 -1")
        self.discard()
        left = {path.name for path in self.added.iterdir()}
        self.assertIn("python-linux-x86_64.tar.gz", left)
        self.assertFalse(left & {CHECKSUMS, RESTORER, "restore.sh"}, "書き終えた後に止めています")
        type(self).after = self.assert_existing_kept()
        self.create()
        self.assertIn(f"準備が途中で止まっているため、使わない：{self.release}", self.start().text)

    def test_2_shown_way_back(self) -> None:
        """第4回修正B：新しい版の restore.sh がなくても、案内されたコマンドをそのまま実行して、前の版で使える"""
        refused = self.add("add")
        self.assertEqual(refused.code, 1, refused.text)
        for part in ("同じ名前の版", "照合表がない", "番号を1つ進めた版", "永続領域には、何も書き込んでいません。"):
            self.assertIn(part, refused.text)
        checked = self.add("check")
        self.assertEqual(checked.code, 1, checked.text)
        for name in (CHECKSUMS, RESTORER, "restore.sh"):
            self.assertIn(f"{name}：ありません", checked.text)
        [command] = re.findall(r"前の版で使うときは、(sh .+) を実行してください。", checked.text)
        self.assertEqual(command, " ".join(("sh", ENTRY, "start", "--release", self.old, *self.places)))
        self.create()
        done = self.inside("sh", "-c", command)
        self.assertEqual(done.code, 0, done.text)
        self.assert_old()
        self.assertEqual(snapshot(self.persistent), self.after)

    def test_3_table_appears_first(self) -> None:
        """第4回修正B：別のPodから見て照合表が先に現れると、版を指定しない起動は止まるが、前の版を指定すれば起動できる"""
        # 現れる順番までは保証できないので、いちばん悪い並びを作る
        for path in self.added.iterdir():
            path.unlink()
        for name in (CHECKSUMS, RESTORER):
            shutil.copy(self.sent / "setup" / "releases" / self.release / name, self.added)
        self.create()
        done = self.call("start")
        self.assertEqual(done.code, 1, done.text)
        # Pythonのないコンテナーでは、新しい版に入っているはずのPythonを使おうとして止まる
        self.assertIn(f"/{self.release}/python-linux-x86_64.tar.gz がないか、壊れています。", done.text)
        self.assertNotEqual(self.inside("test", "-e", "/opt/ai").code, 0, "一時領域を作っています")
        self.start("--release", self.old)


class AtStartup(InContainer):
    """設定例の pod-start.sh を、コンテナーの起動コマンドにする。変えるのは、識別番号だけ。"""

    def boot(self, workspace: Path | None, volume_id: str) -> str:
        """コンテナーを起動し、起動時の処理が終わるまでに表示された文を返す。"""
        script = (PROJECT / "examples" / "pod-start.sh").read_text(encoding="utf-8")
        mine = self.root / "pod-start.sh"
        mine.write_text(re.sub(r"(?m)^VOLUME_ID=.*$", f"VOLUME_ID={volume_id}", script), encoding="utf-8", newline="\n")
        places = {"/pod-start.sh": mine} | ({"/workspace": workspace} if workspace else {})
        self.launch(places, "sh", "/pod-start.sh")
        end = time.monotonic() + 90
        while "料金がかかります。" not in (shown := run(["docker", "logs", self.container]).text):
            self.assertLess(time.monotonic(), end, shown)
            time.sleep(0.2)
        return shown

    def test_restored_at_startup(self) -> None:
        """復元01：コンテナーの起動コマンドから復元して起動できる。ボリュームがなくなっても、終了できる"""
        shown = self.boot(self.persistent, self.volume_id)
        self.assertIn("使えるようになりました", shown)
        self.assert_works()
        # 一式の案内（setup/README.md）に書いた、ボリュームを使わない終了の方法
        version = f"/opt/ai/versions/{self.release}"
        done = self.inside(f"{version}/python/bin/python3", "-I", f"{version}/restore.pyz", "stop", "--temporary", "/opt/ai")
        self.assertEqual((done.code, done.text), (0, "終了しました：管理画面、JupyterLab\n"))

    def test_wrong_places_at_startup(self) -> None:
        """復元04：起動コマンドから呼んだときも、ない・空・別の場所・識別番号の違いを区別し、何も作らない"""
        empty, other = self.root / "空", self.root / "別の 場所"
        empty.mkdir()
        other.mkdir()
        (other / "写真.png").write_bytes(b"x")
        for place, expected in (
            (None, "/workspace は、見つかりません。"),
            (empty, "/workspace は、空です。"),
            (other, "復元の入口（setup/restore.sh）がありません。"),
            (self.persistent, "識別番号が、指定と違います"),
        ):
            with self.subTest(expected=expected):
                shown = self.boot(place, "0a1b-2c3d-4e5f")
                for part in ("中止しました。", "失敗した工程  復元元の点検", "原因", "影響", "次の操作", expected):
                    self.assertIn(part, shown)
                self.assertNotIn("使えるようになりました", shown)
                self.assertNotEqual(self.inside("test", "-e", "/opt/ai").code, 0, "一時領域を作っています")
                self.assertEqual(self.inside("test", "-e", "/workspace").code == 0, place is not None)
        self.assertEqual(list(empty.iterdir()), [])
