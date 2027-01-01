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
from restore.japanese import GUIDE, guide_is_untouched
from restore.kit import RESTORER, Kit
from restore.machine import Machine
from restore.problems import Problem, original
from restore.runtime import Runtime
from runpod_manager.web.launcher import open_url

from .chat import build

PROJECT = Path(__file__).resolve().parents[1]
DEFAULT_FOLDER = PROJECT / ".rehearsal"
STAGE = "予行演習の用意"
PORTS = {"manager_port": 8795, "jupyter_port": 8895}
_DUMMY_FOLDER = "ダミーモデル（試験用） 本物ではありません"
# JupyterLabが自動で作る控えのフォルダー
_CHECKPOINTS = ".ipynb_checkpoints"
# 消す前の確認で、名前を示すファイルの数
_SHOWN = 10
# 空にするのをやめたときの、影響を受けた範囲
_UNTOUCHED = "何も消していません。作業フォルダーのファイルも、管理画面とJupyterLabも、前のままです。"
_ONLY_STOPPED = "何も消していません。管理画面とJupyterLabは、終了した状態です。"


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

    def simulated_chat(self) -> Path:
        """会話の模擬試験の用意。代わりのモデルは、本物と同じく、永続領域の models の中に置く。"""
        # 予行演習の用意がなければ、置き場所を作らずに止まる
        self.kit.check_identity(str(self._settings()["volume_id"]))
        place = self.folder / "simulated-chat"
        # 動いている間に作り直すと、届いた内容の控えが消える
        return place if (place / "rehearsal.json").exists() else build(place, models=self.kit.models)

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

    def user_files(self, effect: str = _UNTOUCHED) -> list[str]:
        """作業フォルダーにある、利用者のファイル。内容の変わった案内があれば、最初に並べる。

        配布したままの案内と、JupyterLabが自動で作る控えは数えない。読み取れないものがあれば、
        消してよいかを決められないので、数えずに進まず、理由と `effect` を伝えて止まる。
        """
        folder = self.area.notebooks
        found: list[str] = []
        try:
            try:
                folder.lstat()
            except FileNotFoundError:
                return []  # 作業フォルダーを作る前に止まっていた
            for place, folders, files in folder.walk(on_error=_give_up):
                folders[:] = [name for name in folders if name != _CHECKPOINTS]
                found += [(place / name).relative_to(folder).as_posix() for name in files]
            if GUIDE in found and guide_is_untouched(self.area):
                found.remove(GUIDE)
        except OSError as error:
            raise _cannot_tell(error, folder, effect) from None
        return sorted(found, key=lambda name: (name != GUIDE, name))

    def _agreed(self, files: list[str]) -> bool:
        """消えるファイルを示して、消してよいかを尋ねる。"""
        print(f"作業フォルダーに、{len(files)}件のファイルがあります。空にすると元に戻せません。")
        for name in files[:_SHOWN]:
            print(f"  {name}{'（配布した案内と、内容が違います）' if name == GUIDE else ''}")
        if len(files) > _SHOWN:
            print(f"  ほか{len(files) - _SHOWN}件")
        print(f"残すものがあれば、n と入力して取り消し、先に別の場所へ保存してください（{self.area.notebooks}）。")
        try:
            answer = input("消してもよければ y を入力してください： ")
        except EOFError:
            print()
            return False  # 答えを入力できない場所から呼ばれた
        return answer.strip().lower() == "y"

    def reset(self, *, ask: bool = True) -> int:
        """一時領域を空にする。永続領域には触れない。"""
        if not self.area.inspect():
            print("一時領域は、もともと空です。")
            return 0
        files = self.user_files() if ask else []
        if files and not self._agreed(files):
            print("何も消していません。管理画面とJupyterLabも、前のままです。")
            return 1
        if code := self.run("stop"):
            return code
        # JupyterLabからは、もう書き込まれない。ここまでの間に変わったものがあれば、見せていないので消さない
        if ask and (added := [name for name in self.user_files(_ONLY_STOPPED) if name not in files]):
            raise _changed_meanwhile(added, self.area.notebooks)
        try:
            for path in self.temporary.iterdir():
                remove(path)
        except OSError as error:
            raise self.area.write_problem(STAGE, error) from None
        print("一時領域を空にしました。永続領域（一式、設定、モデル）はそのままです。")
        return 0


def _give_up(error: OSError) -> None:
    raise error


def _cannot_tell(error: OSError, folder: Path, effect: str) -> Problem:
    return Problem(
        "WORK_UNREADABLE",
        "作業フォルダーの確認",
        f"{error.filename or folder} を読み取れないため、消してよいかを確かめられません。",
        (
            "ほかのソフトで開いているときは、閉じてから、もう一度 {me} reset を実行してください。",
            "変わらないときは、このファイルやフォルダーを読む権限があるかを確かめてください。",
            "残すものがないと分かっているときは、{me} reset --yes で、確認せずに空にできます。",
        ),
        raw=original(error),
        effect=effect,
    )


def _changed_meanwhile(added: list[str], folder: Path) -> Problem:
    names = "、".join(added[:_SHOWN]) + (f"、ほか{len(added) - _SHOWN}件" if len(added) > _SHOWN else "")
    return Problem(
        "WORK_CHANGED",
        "作業フォルダーの確認",
        f"確かめている間に、作業フォルダーのファイルが変わりました（{names}）。",
        (
            f"残すものがあれば、先に別の場所へ保存してください（{folder}）。",
            "もう一度 {me} reset を実行してください。いまあるファイルを示して、確かめ直します。",
        ),
        effect=_ONLY_STOPPED,
    )
