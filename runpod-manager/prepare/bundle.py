"""1つの版にまとめる。

取得済みのファイルと、このフォルダーにあるソースから、復元に必要なものだけを部品に分けて作る。
"""

import hashlib
import json
import tarfile
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from pathlib import Path
from typing import Any

import model_lock
import model_setup
import restore
import runpod_manager
from restore.kit import RESTORER, File
from restore.problems import Problem
from restore.store import sha256
from runpod_manager.modes import Mode

from .sources import Component, Item, Sources

STAGE = "一式の作成"
PROJECT = Path(__file__).resolve().parents[1]
VERSION = runpod_manager.__version__
# 管理画面に必要なファイルの種類。ほかの種類が混ざっていれば、入れずに止まる
_MANAGER_KINDS = {
    ".py", ".html", ".css", ".js", ".svg", ".png", ".wav", ".json", ".musicxml",
}  # fmt: skip
_BLOCK = 4096
# 起動後にPythonが作る控え、作業用のファイル、記録のためのゆとり
_MARGIN = 200 * 1024 * 1024


def _row(path: str, data: bytes) -> File:
    return File(path, len(data), hashlib.sha256(data).hexdigest())


def _make_zip(path: Path, files: Mapping[str, bytes], *, compress: bool = True) -> list[File]:
    """中身が同じなら、いつ、どのPCで作っても同じになるように、日時と権限をそろえる。"""
    with zipfile.ZipFile(path, "w") as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name)  # 日時は1980年1月1日に固定される
            info.compress_type = zipfile.ZIP_DEFLATED if compress else zipfile.ZIP_STORED
            info.create_system = 3
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[name])
    return [_row(name, files[name]) for name in sorted(files)]


def _sources_in(folder: Path, kinds: set[str]) -> dict[str, bytes]:
    """フォルダーの中のファイル。名前は、1つ上のフォルダーから数える。"""
    found = {}
    for path in sorted(folder.rglob("*")):
        if path.is_dir() or "__pycache__" in path.parts:
            continue
        name = path.relative_to(folder.parent).as_posix()
        if path.suffix not in kinds or path.name.startswith("."):
            raise Problem(
                "UNKNOWN_FILE",
                STAGE,
                f"{name} は、一式に入れてよい種類のファイルではありません。",
                ("不要なファイルなら、別の場所へ移してから、もう一度実行してください。",),
            )
        found[name] = path.read_bytes()
    return found


def _lock_files() -> dict[str, bytes]:
    """実モデルの固定表。取得する側と起動する側の両方に、同じものを入れる。"""
    return _sources_in(Path(model_lock.__file__).parent, {".py", ".json"})


def manager_files() -> dict[str, bytes]:
    return _sources_in(Path(runpod_manager.__file__).parent, _MANAGER_KINDS) | _lock_files()


def restorer_files() -> dict[str, bytes]:
    folder = Path(restore.__file__).parent
    files = {f"restore/{path.name}": path.read_bytes() for path in sorted(folder.glob("*.py"))}
    files |= _sources_in(Path(model_setup.__file__).parent, {".py"}) | _lock_files()
    return {**files, "__main__.py": files["restore/__main__.py"]}


def entry_script() -> bytes:
    """Linuxで動かすため、改行は必ずLFにする。"""
    return (Path(restore.__file__).parent / "restore.sh").read_bytes().replace(b"\r\n", b"\n")


def _on_disk(size: int) -> int:
    return -(-size // _BLOCK) * _BLOCK


class Bundle:
    """作った部品と、一覧表に書く内容。"""

    def __init__(self, sources: Sources, targets: list[str], downloads: Path, work: Path) -> None:
        self._sources = sources
        self._targets = targets
        self._downloads = downloads
        self._work = work
        self.files: dict[str, Path] = {}
        self._parts: list[dict[str, Any]] = []
        self._installed: dict[str, list[tuple[str, int]]] = {target: [] for target in targets}
        self._make()

    def _add(self, id: str, file: str, path: Path, files: Iterable[File] = (), target: str | None = None) -> None:
        self.files[file] = path
        self._parts.append({
            "id": id, "file": file, "target": target, "size": path.stat().st_size, "sha256": sha256(path),
            "files": [asdict(row) for row in files],
        })  # fmt: skip

    def _zip(self, id: str, files: Mapping[str, bytes], folder: str) -> None:
        path = self._work / f"{id}.zip"
        self._add(id, path.name, path, rows := _make_zip(path, files))
        for installed in self._installed.values():
            installed += [(f"{folder}/{row.path}", row.size) for row in rows]

    def _make(self) -> None:
        restorer = self._work / RESTORER
        self._add("restorer", RESTORER, restorer, _make_zip(restorer, restorer_files()))
        self._zip("manager", manager_files(), "manager")
        fonts = {f"fonts/{item.file}": self._read(item) for item in self._sources.fonts}
        self._zip("japanese", fonts, "japanese")
        for target in self._targets:
            self._add_target(target)

    def _read(self, item: Item) -> bytes:
        return (self._downloads / item.file).read_bytes()

    def _add_target(self, target: str) -> None:
        installed = self._installed[target]
        python = self._downloads / self._sources.python(target).file
        self._add("python", f"python-{target}.tar.gz", python, target=target)
        with tarfile.open(python) as archive:
            names = [(member.name, member.size) for member in archive if member.isreg()]
        installed += names
        # 導入先の場所は、Pythonに最初から入っているpipの場所と同じ
        [pip] = [name for name, _ in names if name.endswith("/site-packages/pip/__init__.py")]
        site = pip.removesuffix("pip/__init__.py")
        wheels = {item.file: self._read(item) for item in self._sources.packages(target)}
        for name in wheels:
            with zipfile.ZipFile(self._downloads / name) as wheel:
                for entry in wheel.infolist():
                    _, separator, data = entry.filename.partition(".data/data/")
                    installed.append((f"python/{data}" if separator else site + entry.filename, entry.file_size))
        path = self._work / f"packages-{target}.zip"
        self._add("packages", path.name, path, _make_zip(path, wheels, compress=False), target=target)

    # --- 一覧表 --------------------------------------------------------

    @property
    def content(self) -> str:
        """中身が同じかを見分ける値。版の名前や作った日時、圧縮のしかたには左右されない。"""
        rows = [hashlib.sha256(entry_script()).hexdigest()]
        for part in self._parts:
            inside = [f"{row['path']} {row['sha256']}" for row in part["files"]] or [part["sha256"]]
            rows += [f"{part['id']} {part['target']} {line}" for line in inside]
        return hashlib.sha256("\n".join(sorted(rows)).encode()).hexdigest()

    def _target(self, id: str) -> dict[str, Any]:
        """必要な容量の見込みは、取り込んだ配布物、取り出したwheel、導入後のファイル、ゆとりの合計。"""
        target, installed = self._sources.targets[id], self._installed[id]
        copies = sum(part["size"] for part in self._parts if part["target"] in (None, id))
        [packages] = [part for part in self._parts if part["id"] == "packages" and part["target"] == id]
        needed = copies + packages["size"] + sum(_on_disk(size) for _, size in installed) + _MARGIN
        return {
            "label": target.label,
            "glibc": target.glibc,
            "needed_bytes": needed,
            "installed_files": len(installed),
            "installed_bytes": sum(size for _, size in installed),
            "longest_path": max(len(name) for name, _ in installed),
        }

    def manifest(self, release: str, created_at: str) -> bytes:
        ours = Component("Runpod 統合管理画面と復元処理", VERSION, "このプロジェクト", tuple(self._targets))
        table = {
            "format": restore.FORMAT,
            "release": release,
            "content": self.content,
            "created_at": created_at,
            # 管理画面を起動するときに選べる種類（--mode）
            "modes": [mode.value for mode in Mode],
            "targets": {id: self._target(id) for id in self._targets},
            "components": [asdict(component) for component in (ours, *self._sources.components(self._targets))],
            "parts": self._parts,
        }
        return (json.dumps(table, ensure_ascii=False, indent=1) + "\n").encode()
