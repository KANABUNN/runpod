"""復元の試験に使う部品。

本物と同じ手順で作る、数十KBの小さな一式を使う。Pythonとwheelの中身は偽物なので、導入
（pip）と日本語の確認だけを差し替える。本物の一式での試験は tests/restoration にある。
"""

import atexit
import contextlib
import functools
import gzip
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from prepare.bundle import Bundle
from prepare.place import Place
from prepare.sources import Sources
from restore import cli
from restore.area import Area, remove
from restore.build import Builder
from restore.kit import CHECKSUMS, MANIFEST, Kit, read_checksums, write_checksums
from restore.machine import Machine
from restore.report import OK, Finding
from restore.services import Choice, Services

TARGETS = ("linux-x86_64", "windows-amd64")
MIB = 1024 * 1024
# Windowsの「全員」を表す番号。環境変数の USERNAME は、実際に動かしているアカウントと違うことがあるため、使わない
EVERYONE = "*S-1-1-0"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def snapshot(folder: Path) -> dict[str, tuple[int, str]]:
    """フォルダーの中のすべてのファイルの、更新日時と中身。"""
    return {
        path.relative_to(folder).as_posix(): (path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def _can_read(path: Path) -> bool:
    try:
        os.listdir(path) if path.is_dir() else path.read_bytes()
    except PermissionError:
        return False
    return True


@contextlib.contextmanager
def unreadable(path: Path) -> Iterator[None]:
    """ファイルかフォルダーから、読み取りの権限を実際に外す。使うのは、試験が作ったものだけ。

    外したつもりで読めるままだと、試験の準備の失敗が、製品の誤りに見えてしまう。読めないことを確かめてから渡し、
    読めてしまう環境では、理由を示して対象外にする。
    """

    def icacls(*change: str) -> None:
        subprocess.run(["icacls", str(path), *change], check=True, capture_output=True)

    mode = path.stat().st_mode
    if os.name == "nt":
        icacls("/deny", f"{EVERYONE}:{'(OI)(CI)' if path.is_dir() else ''}(RD)")
    else:
        path.chmod(0)
    try:
        if _can_read(path):
            raise unittest.SkipTest("権限を外しても読めてしまう環境（管理者として動いているときなど）")
        yield
    finally:
        if os.name == "nt":
            icacls("/remove:d", EVERYONE)
        else:
            path.chmod(mode)


def make_tar(files: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    """本物の配布物と同じく、いつ作っても中身が同じになる書庫。"""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            archive.addfile(info, io.BytesIO(data))
        for name, place in (links or {}).items():
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, place
            archive.addfile(info)
    return gzip.compress(buffer.getvalue(), mtime=0)


def make_wheel(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in files.items():
            archive.writestr(zipfile.ZipInfo(name), data)
    return buffer.getvalue()


class SmallSources(Sources):
    """取得済みのファイルを自分で作る、小さな固定表。"""

    def __init__(self, downloads: Path, *, mark: str = "1", python: bytes | None = None) -> None:
        site = {"linux-x86_64": "python/lib/python3.13", "windows-amd64": "python/Lib"}
        runs = {"linux-x86_64": "python/bin/python3", "windows-amd64": "python/python.exe"}
        downloads.mkdir(parents=True, exist_ok=True)

        def item(name: str, data: bytes) -> dict[str, Any]:
            (downloads / name).write_bytes(data)
            url = f"https://files.pythonhosted.org/{name}"
            return {"file": name, "url": url, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}

        pythons = [
            {
                **item(
                    f"python-{target}-{mark}.tar.gz",
                    python or make_tar({
                        runs[target]: b"fake",
                        f"{site[target]}/site-packages/pip/__init__.py": b"",
                        "python/mark.txt": mark.encode(),
                    }),
                ),
                "targets": [target],
            }
            for target in TARGETS
        ]
        wheel = make_wheel({"small.py": b"value = 1\n", "small-1.0.dist-info/METADATA": b"Name: small\n"})
        super().__init__({
            "targets": {
                "linux-x86_64": {"label": "Linux（試験用）", "glibc": "2.28"},
                "windows-amd64": {"label": "Windows（試験用）"},
            },
            "python": {"name": "Python", "version": "3.13", "license": "PSF-2.0", "files": pythons},
            "font": {"name": "font", "version": "1", "license": "OFL-1.1", "files": [item("Font.otf", b"font")]},
            "packages": [{
                "name": "small", "version": "1.0", "license": "MIT", "targets": list(TARGETS),
                **item("small-1.0-py3-none-any.whl", wheel),
            }],
        })  # fmt: skip


def add_release(persistent: Path, downloads: Path, mark: str = "1", python: bytes | None = None) -> tuple[str, str]:
    """準備の処理で、新しい版を加える。識別番号と版の名前を返す。"""
    place = Place(persistent)
    volume_id = place.open(new=False)
    with tempfile.TemporaryDirectory(prefix="runpod-manager-unit-") as work:
        sources = SmallSources(downloads, mark=mark, python=python)
        release, _ = place.add(Bundle(sources, list(TARGETS), downloads, Path(work)))
    place.add_common(volume_id)
    return volume_id, release


@functools.cache
def _ready_made() -> tuple[Path, str, str]:
    """1度だけ作って、試験ごとに写して使う一式。"""
    folder = Path(tempfile.mkdtemp(prefix="runpod-manager-unit-"))
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    (folder / "persistent").mkdir()
    return folder, *add_release(folder / "persistent", folder / "downloads")


class Restoring(unittest.TestCase):
    """小さな一式と、空の一時領域を用意する。"""

    def setUp(self) -> None:
        folder = Path(tempfile.mkdtemp(prefix="runpod-manager-unit-"))
        self.addCleanup(remove, folder)
        # 日本語と空白を含む場所でも動くことを、すべての試験で確かめる
        self.folder = folder.resolve() / "試験 用"
        self.persistent = self.folder / "永続 領域"
        self.temporary = self.folder / "一時 領域"
        self.kit = Kit(self.persistent)
        self.area = Area(self.temporary)
        made, self.volume_id, self.release = _ready_made()
        shutil.copytree(made / "persistent", self.persistent)
        (self.kit.models / "ダミー モデル.safetensors").write_bytes(b"model" * 100)

    def add_release(self, mark: str = "1", python: bytes | None = None) -> str:
        """新しい版を加え、その名前を返す。`mark` を変えると、中身の違う版になる。"""
        with tempfile.TemporaryDirectory(prefix="runpod-manager-unit-") as downloads:
            _, self.release = add_release(self.persistent, Path(downloads), mark, python)
        return self.release

    @property
    def release_folder(self) -> Path:
        return self.kit.releases_folder / self.release

    def rewrite_list(self, change: Callable[[dict[str, Any]], None]) -> None:
        """一覧表を書き換え、そのハッシュ値も合わせ直す。作り方を誤った一式の代わりにする。"""
        manifest, checksums = self.release_folder / MANIFEST, self.release_folder / CHECKSUMS
        table = json.loads(manifest.read_bytes())
        change(table)
        manifest.write_text(json.dumps(table), encoding="utf-8")
        found = read_checksums(checksums.read_text(encoding="utf-8"))
        found[MANIFEST] = hashlib.sha256(manifest.read_bytes()).hexdigest()
        checksums.write_text(write_checksums(self.release, found), encoding="utf-8", newline="\n")

    # --- 実行 ---------------------------------------------------------

    def run_command(self, command: str, *more: str, rehearsal: bool = True, **changed: str | None) -> tuple[int, str]:
        """復元処理のコマンドを1つ実行し、終了コードと表示を返す。None にした項目は指定しない。"""
        options = {
            "persistent": str(self.persistent),
            "temporary": str(self.temporary),
            "volume-id": self.volume_id,
        } | {name.replace("_", "-"): value for name, value in changed.items()}
        given = [part for name, value in options.items() if value is not None for part in (f"--{name}", value)]
        arguments = [command, *more, *given]
        shown = io.StringIO()
        with contextlib.redirect_stdout(shown), contextlib.redirect_stderr(shown):
            code = cli.main([*arguments, *(["--rehearsal"] if rehearsal else [])])
        return code, shown.getvalue()

    def assert_untouched(self, before: dict[str, tuple[int, str]]) -> None:
        self.assertEqual(snapshot(self.persistent), before, "永続領域のファイルが変わっています")

    def assert_explained(self, text: str, *expected: str) -> None:
        """失敗した工程、原因、影響、次の操作が、そろって日本語で出ているか。"""
        for title in ("中止しました。", "失敗した工程", "原因", "影響", "次の操作"):
            self.assertIn(title, text)
        for part in expected:
            self.assertIn(part, text)
        self.assertNotIn("{me}", text)
        self.assertNotIn("{prepare}", text)
        self.assertNotIn("Traceback", text)


@contextlib.contextmanager
def without_real_software(**steps: Any) -> Iterator[list[str]]:
    """本物のPythonとJupyterLabが必要なところだけを、何もしない処理に差し替える。

    差し替えた処理が呼ばれた順を返す。`install` などに例外を渡すと、そこで失敗する。
    `chosen` にリストを渡すと、起動のしかた（管理画面の種類など）が入る。
    """
    called: list[str] = []
    chosen: list[Choice] = steps.pop("chosen", [])

    def replace(name: str, result: Any = None) -> Any:
        def run(*args: Any, **kwargs: Any) -> Any:
            called.append(name)
            if error := steps.get(name):
                raise error() if callable(error) else error
            return result

        return run

    def bring_up(self: Services, version: Any, ports: dict, choice: Choice, started: Any) -> None:
        replace("bring_up")()
        chosen.append(choice)
        for service, port in ports.items():
            started(service, port, "試験用", True)

    with (
        mock.patch.object(Builder, "_install", replace("install")),
        mock.patch("restore.japanese.examine", replace("examine", [Finding("試験用", OK, "差し替え")])),
        mock.patch.object(Services, "bring_up", bring_up),
        mock.patch.object(Machine, "port_is_free", lambda self, port: True),
        mock.patch.object(Machine, "glibc", (2, 39)),
    ):
        yield called
