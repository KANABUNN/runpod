"""一時領域。復元処理が書き込むのは、この中だけ。

Podを停止すると消える場所なので、ここのファイルはいつ失われてもよい。ファイルロックと
不可分な名前の変更は、ここでだけ使う。

    <一時領域>/
      area.json               この復元処理が使っている場所だという目印
      lock                    同時に2つ動かないようにするロック
      current.json            最後に正常に起動できた版と、その前の版
      versions/<版>/          版ごとの実行環境。installed.json を最後に置くので、あれば完成している
        inference/            推論サーバーの展開先。会話AIを初めて起動したときに、管理画面が作る
      jupyter/                JupyterLabの設定と作業状態
      notebooks/              JupyterLabで開く作業フォルダー
      run/                    起動中の処理の番号と合言葉
      logs/                   記録
      work/                   途中のファイル。毎回消す
"""

import json
import os
import shutil
import stat
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from . import problems
from .kit import DEMO, RELEASE_NAME

MARK = "area.json"
LOCK = "lock"
CURRENT = "current.json"
INSTALLED = "installed.json"
# 最後に正常に起動できた版と、その前の版を残す
KEEP = 2
# ほかの処理が開いているファイルを、消せるようになるまで待つ秒数
_RELEASE_SECONDS = 2
# 起動すると作られる控え。なくなっても作り直されるため、点検の対象にしない
_CACHE = "__pycache__"

# ファイルの場所と、大きさ（リンクなら、指している先）
Listing = dict[str, int | str]


def write_json(path: Path, value: Any) -> None:
    """書いている途中で止まっても、前の内容が残るように置き換える。"""
    draft = path.with_name(f"{path.name}.new")
    draft.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    draft.replace(path)


def read_json(path: Path) -> dict[str, Any] | None:
    """なければ、また壊れていれば None。"""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _delete_again(delete: Callable[[str], object], name: str, error: BaseException) -> None:
    """消せなかったものを、消し直す。

    Windowsでは、読み取り専用のものは消せない。終わったばかりの処理やウイルス対策ソフトが
    開いているものも、閉じられるまでの間は消せない。
    """
    if isinstance(error, FileNotFoundError):
        return
    if os.name != "nt":
        raise error
    os.chmod(name, stat.S_IWRITE | stat.S_IREAD)
    end = time.monotonic() + _RELEASE_SECONDS
    while True:
        try:
            delete(name)
            return
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.05)


def remove(path: Path) -> None:
    """ファイルかフォルダーを消す。リンクは、リンクそのものだけを消す。"""
    if path.is_symlink() or path.is_file():
        try:
            path.unlink()
        except OSError as error:
            _delete_again(os.unlink, str(path), error)
    elif path.is_junction():
        path.rmdir()
    elif path.exists():
        shutil.rmtree(path, onexc=_delete_again)


# --- 版の中のファイル ------------------------------------------------------


def _scan(folder: Path, prefix: str = "") -> Iterator[tuple[str, os.DirEntry[str]]]:
    with os.scandir(folder) as entries:
        for entry in entries:
            if entry.name == _CACHE:
                continue
            if entry.is_dir(follow_symlinks=False):
                yield from _scan(Path(entry.path), f"{prefix}{entry.name}/")
            else:
                yield prefix + entry.name, entry


def list_files(folder: Path) -> Listing:
    return {
        path: os.readlink(entry.path) if entry.is_symlink() else entry.stat(follow_symlinks=False).st_size
        for path, entry in _scan(folder)
        if path != INSTALLED
    }


@dataclass(frozen=True)
class Version:
    """完成している版。"""

    name: str
    folder: Path
    record: dict[str, Any]

    @property
    def content(self) -> str:
        return self.record["content"]

    @property
    def modes(self) -> list[str]:
        """この版の管理画面で選べる種類。書いていない版（0.3.1まで）には、デモしかない。"""
        found = self.record.get("modes")
        return found if isinstance(found, list) else [DEMO]

    def damage(self) -> list[str]:
        """完成したときからなくなった、または大きさの変わったファイル。後から増えたものは数えない。"""
        wanted: Listing = self.record["files"]
        try:
            found = list_files(self.folder)
        except OSError as error:
            return [problems.original(error)]
        return sorted(path for path, summary in wanted.items() if found.get(path) != summary)


# --- 一時領域 -----------------------------------------------------------


class Area:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.versions_folder = root / "versions"
        self.jupyter = root / "jupyter"
        self.notebooks = root / "notebooks"
        self.run = root / "run"
        self.logs = root / "logs"
        self.work = root / "work"

    @property
    def _folders(self) -> tuple[Path, ...]:
        return (self.versions_folder, self.jupyter, self.run, self.logs, self.work)

    def inspect(self) -> bool:
        """使ってよい場所かを、書き込まずに確かめる。すでに使っている場所なら True。"""
        try:
            names = set(os.listdir(self.root))
        except FileNotFoundError:
            if not self.root.parent.is_dir():
                raise problems.area_parent_missing(self.root) from None
            return False
        except NotADirectoryError:
            raise problems.area_not_ours(self.root, "フォルダーではなく、ファイルです") from None
        except OSError as error:
            raise problems.area_not_writable(self.root, error) from None
        if MARK in names:
            if any(folder.is_symlink() or folder.is_junction() for folder in self._folders):
                raise problems.area_not_ours(self.root, "中のフォルダーが、別の場所へのリンクになっています")
            return True
        if others := names - {LOCK}:
            raise problems.area_not_ours(self.root, f"目印がなく、ほかのファイルが{len(others)}件あります")
        return False

    @contextmanager
    def locked(self) -> Iterator[None]:
        """一時領域を用意し、使い終えるまで、ほかの復元処理を待たせずに断る。"""
        try:
            self.root.mkdir(exist_ok=True)
            file = (self.root / LOCK).open("a+b")
        except OSError as error:
            raise self.write_problem(problems.AREA, error) from None
        with file:
            if not try_lock(file):
                raise problems.busy(self.root / LOCK)
            # 点検してからロックするまでの間に、ほかの処理が使い始めていないかも確かめる
            self.inspect()
            try:
                for folder in self._folders:
                    folder.mkdir(exist_ok=True)
                self.run.chmod(0o700)
                if not (self.root / MARK).exists():
                    write_json(self.root / MARK, {"format": 1, "used_by": "runpod-manager restore"})
            except OSError as error:
                raise self.write_problem(problems.AREA, error) from None
            yield

    def write_problem(self, stage: str, error: OSError) -> problems.Problem:
        if problems.is_disk_full(error):
            return problems.disk_full(stage, self.root, error)
        return problems.area_not_writable(self.root, error, stage)

    # --- 版 -----------------------------------------------------------

    def version(self, name: str) -> Version | None:
        """完成の印がある版。途中のものは None。"""
        folder = self.versions_folder / name
        record = read_json(folder / INSTALLED)
        if record is None or not isinstance(record.get("files"), dict) or record.get("release") != name:
            return None
        return Version(name, folder, record)

    def versions(self) -> list[Version]:
        """完成している版を、新しい順に返す。"""
        try:
            names = sorted(os.listdir(self.versions_folder), reverse=True)
        except OSError:
            return []
        found = (self.version(name) for name in names if RELEASE_NAME.fullmatch(name))
        return [version for version in found if version]

    @property
    def current(self) -> dict[str, Any]:
        """最後に正常に起動できた版（release）、その前の版（previous）、復元元の場所（persistent）。"""
        return read_json(self.root / CURRENT) or {}

    def set_current(self, name: str, persistent: str | None) -> None:
        now = self.current
        previous = now.get("previous") if now.get("release") == name else now.get("release")
        write_json(self.root / CURRENT, {"release": name, "previous": previous, "persistent": persistent})

    def tidy(self) -> None:
        """途中のファイルと、使わなくなった版を消す。消せなくても、次の機会に消す。"""
        now = self.current
        complete = [version.name for version in self.versions()]
        # 最後に起動できた版、その前の版、残りは新しい順
        order = [name for name in (now.get("release"), now.get("previous")) if name in complete]
        order += [name for name in complete if name not in order]
        left = {self.versions_folder / name for name in order[:KEEP]}
        for path in [*self.versions_folder.iterdir(), *self.work.iterdir()]:
            if path not in left:
                try:
                    remove(path)
                except OSError:
                    pass


def try_lock(file: IO[bytes]) -> bool:
    """この処理が終わると、強制終了でもOSが自動で外すロック。"""
    try:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True
