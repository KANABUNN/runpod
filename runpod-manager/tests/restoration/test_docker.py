"""Podにいちばん近い形の通し試験。

Pythonが入っていないコンテナーに、一式のフォルダーを /workspace として接続し、/opt/ai へ復元する。
コンテナーを消して作り直すことで、Podを停止すると一時ディスクが空になる動きを再現する。
"""

import json
import re
import secrets
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from prepare.__main__ import prepare
from restore.area import remove
from restore.kit import Kit
from tests.restoration.linux import IMAGE
from tests.restoration.support import DOWNLOADS, PROJECT, Result, fact, run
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
        """一時ディスクが空の、新しいコンテナー。ネットワークはつながない。`places` は、中での場所と、このPCでの場所。"""
        cls.discard()
        name = f"runpod-manager-restore-{secrets.token_hex(4)}"
        end = "" if writable else ",readonly"
        mounts = [part for to, source in places.items() for part in ("--mount", f"type=bind,source={source},target={to}{end}")]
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
