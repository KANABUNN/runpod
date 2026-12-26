"""予行演習に使うフォルダーと、その中での操作。"""

import contextlib
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from prepare.__main__ import DOWNLOADS, prepare
from restore import store
from restore.area import Area, read_json, remove, write_json
from restore.cli import NEEDS_KIT
from restore.japanese import GUIDE
from restore.kit import RESTORER, Kit
from restore.machine import Machine
from restore.problems import Problem
from restore.runtime import Runtime
from runpod_manager.web.launcher import open_url

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_FOLDER = PROJECT / ".rehearsal"
STAGE = "予行演習の用意"
PORTS = {"manager_port": 8795, "jupyter_port": 8895}
_DUMMY_FOLDER = "ダミーモデル（試験用） 本物ではありません"


class Stage:
    def __init__(self, folder: Path = DEFAULT_FOLDER) -> None:
        self.folder = folder
        self.config = folder / "rehearsal.json"
        self.persistent = folder / "persistent"
        self.temporary = folder / "temporary"
        self.kit = Kit(self.persistent)
        self.area = Area(self.temporary)

    @property
    def called_as(self) -> str:
        """案内に表示する、この予行演習の呼び出し方。"""
        me = ".\\rehearsal.ps1" if os.name == "nt" else "python3 -m rehearsal"
        return me if self.folder == DEFAULT_FOLDER else f'{me} --folder "{self.folder}"'

    # --- 準備 ---------------------------------------------------------

    def prepare(self, *, offline: bool = False, linux: bool = False, downloads: Path = DOWNLOADS) -> str:
        """復元用の一式を用意する。すでに用意してあれば、足りないものだけを加える。"""
        here = Machine().target
        if here is None:
            raise Problem(
                "WRONG_TARGET", STAGE, "このPCの種類には、復元用の一式を用意できません。",
                ("64ビットのWindowsか、x86_64のLinuxで実行してください。",),
            )  # fmt: skip
        self.persistent.mkdir(parents=True, exist_ok=True)
        targets = sorted({here, "linux-x86_64"} if linux else {here})
        volume_id, release = prepare(self.persistent, targets, downloads=downloads, offline=offline)
        self._make_dummy_models()
        write_json(self.config, PORTS | (read_json(self.config) or {}) | {"volume_id": volume_id})
        return release

    def choose_ports(self, ports: dict[str, int]) -> None:
        """使うポートを決める。次からも同じ番号を使う。"""
        if ports:
            write_json(self.config, self._settings() | ports)

    def _make_dummy_models(self) -> None:
        """モデルに触れないことを確かめるための、名前と大きさだけのファイル。"""
        folder = self.kit.models / _DUMMY_FOLDER
        if folder.exists():
            return
        folder.mkdir()
        for number in range(1, 4):
            data = b"".join(hashlib.sha256(f"{number}-{n}".encode()).digest() for n in range(1024))
            store.write_file(folder / f"ダミー 重み{number}.safetensors", data)

    # --- 一式に入っている復元処理を呼ぶ -------------------------------------

    def _settings(self) -> dict[str, object]:
        found = read_json(self.config)
        if not found or "volume_id" not in found:
            raise Problem(
                "NOT_PREPARED", STAGE, f"{self.folder} に、予行演習の用意がありません。",
                ("先に {me} prepare を実行してください。",),
            )  # fmt: skip
        return PORTS | found

    def restorer(self, name: str, wanted: str | None = None) -> Path:
        """操作 `name` に使う復元処理。"""
        try:
            return self._restorer_in_kit(wanted)
        except Problem:
            # 永続領域が使えなくなっても、動いているものを調べたり終了したりできるようにする
            restored = [] if name in NEEDS_KIT else self.area.versions()
            for version in restored:
                if not version.damage():
                    return Runtime(version.folder).restorer
            raise

    def _restorer_in_kit(self, wanted: str | None) -> Path:
        """Podでは restore.sh が同じ順に選ぶ。壊れているものは使わない。"""
        # 復元処理も永続領域にあるため、復元元のどこに問題があるのかを、呼ぶ前に見分ける
        self.kit.look()
        releases = self.kit.releases()
        releases.sort(key=lambda release: release.name == wanted, reverse=True)
        for release in releases:
            path = release.folder / RESTORER
            try:
                if release.checksums and store.sha256(path) == release.checksums.get(RESTORER):
                    return path
            except OSError:
                continue
        self.kit.check_identity(str(self._settings()["volume_id"]))
        raise Problem(
            "NO_RELEASE", STAGE, f"{self.kit.releases_folder} に、準備が完了していて壊れていない版がありません。",
            ("{me} prepare を実行してください。",),
        )  # fmt: skip

    def command(self, name: str, *more: str) -> list[str]:
        settings = self._settings()
        wanted = more[more.index("--release") + 1] if "--release" in more else None
        return [
            sys.executable, "-I", str(self.restorer(name, wanted)), name, *more, "--rehearsal",
            "--persistent", str(self.persistent), "--temporary", str(self.temporary),
            "--volume-id", str(settings["volume_id"]), "--manager-port", str(settings["manager_port"]),
            "--jupyter-port", str(settings["jupyter_port"]), "--called-as", self.called_as,
        ]  # fmt: skip

    def run(self, name: str, *more: str) -> int:
        """復元処理を呼び、終わるまで待つ。Ctrl+C は復元処理にも届くので、片付けと案内は任せる。"""
        process = subprocess.Popen(self.command(name, *more))
        while True:
            with contextlib.suppress(KeyboardInterrupt):
                return process.wait()

    # --- 予行演習だけの操作 -------------------------------------------------

    def open(self) -> int:
        """JupyterLabのアドレスは合言葉を含むため、画面には表示せずに開く。"""
        found = subprocess.run(self.command("url"), capture_output=True, text=True)
        if found.returncode:
            print(f"起動していません。先に {self.called_as} start を実行してください。")
            return 1
        open_url(f"http://127.0.0.1:{self._settings()['manager_port']}/")
        open_url(found.stdout.strip())
        print("管理画面とJupyterLabを、Chromeで開きました。")
        return 0

    def user_files(self) -> list[str]:
        """一時領域の作業フォルダーにある、利用者のファイル。起動時に作られる案内は数えない。"""
        folder = self.area.notebooks
        found = (path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())
        return sorted(name for name in found if name != GUIDE and ".ipynb_checkpoints/" not in name)

    def reset(self, *, ask: bool = True) -> int:
        """一時領域を空にする。永続領域には触れない。"""
        if not self.area.inspect():
            print("一時領域は、もともと空です。")
            return 0
        if ask and (files := self.user_files()):
            print(f"作業フォルダーに、{len(files)}件のファイルがあります。空にすると元に戻せません。")
            print("".join(f"  {name}\n" for name in files[:10]), end="")
            try:
                answer = input("消してもよければ y を入力してください： ")
            except EOFError:
                answer = ""  # 答えを入力できない場所から呼ばれた
                print()
            if answer.strip().lower() != "y":
                print("何も消していません。")
                return 1
        if code := self.run("stop"):
            return code
        try:
            for path in self.temporary.iterdir():
                remove(path)
        except OSError as error:
            raise self.area.write_problem(STAGE, error) from None
        print("一時領域を空にしました。永続領域（一式、設定、モデル）はそのままです。")
        return 0
